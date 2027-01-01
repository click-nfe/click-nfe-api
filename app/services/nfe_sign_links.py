"""Short-lived, draft-scoped signing. The only document accepted is our own XML."""
import base64
from datetime import datetime, timedelta
import hashlib
import hmac
import re
import secrets

from cryptography import x509
from cryptography.exceptions import UnsupportedAlgorithm
from flask import current_app
from lxml import etree

from app.auth import has_admin_tag, resolve_identity
from app.extensions import db
from app.models.import_process import NfeXmlVersion
from app.models.nfe_issuance import NfeIssuance, NfeSignLink
from app.services.import_process import ImportNfeService
from app.services.nfe_link_certificates import validate_leaf, trust_ready
from app.services.nfe_sefaz import signed_identity, check_technical_contact
from app.services.nfe_xml_signer import NfeXmlSigner
from app.services.nfe_xsd_validator import NfeXsdValidator

INVALID = "Link ou código inválido, expirado ou já utilizado. Confira com o remetente."


class InvalidInvitation(ValueError):
    pass


def enabled():
    return current_app.config.get("NFE_SIGN_LINK_ENABLED") is True and trust_ready()


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def code_mac(token, code):
    secret = current_app.secret_key
    return hmac.new(secret.encode() if isinstance(secret, str) else secret,
                    f"sign-link:{token}:{code}".encode(), hashlib.sha256).hexdigest()


def current_xml(service, draft, xml_id):
    latest = NfeXmlVersion.query.filter_by(nfe_draft_id=draft.id, xml_type="unsigned").order_by(
        NfeXmlVersion.version_number.desc()).first()
    doc = draft.planned_document
    if (not latest or str(latest.id) != str(xml_id) or latest.xsd_valid is not True
            or draft.status != "xml_generated" or not draft.number or not draft.access_key
            or latest.access_key != draft.access_key or draft.updated_at > latest.generated_at
            or draft.model != "55" or draft.environment not in ("production", "homologation")
            or (doc and (doc.document_plan.status != "planned"
                         or doc.document_plan.import_process_id != draft.import_process_id
                         or service._latest_active_document_draft(doc) != draft))
            or NfeIssuance.query.filter_by(nfe_draft_id=draft.id).first()
            or NfeXmlVersion.query.filter_by(nfe_draft_id=draft.id, xml_type="signed").first()):
        raise ValueError("A nota mudou ou já foi assinada. Confira a versão e o XSD na etapa 7.")
    key, state, _ = signed_identity(latest.xml_content,
                                    expected_environment="1" if draft.environment == "production" else "2")
    if (key != draft.access_key or key[20:22] != "55" or int(key[22:25]) != int(draft.series)
            or int(key[25:34]) != draft.number or key[6:20] != draft.fiscal_payload["issuer"]["cnpj"]):
        raise ValueError("Confira o emitente e a numeração na etapa 7.")
    check_technical_contact(latest.xml_content, state, key)
    return latest


def pending(draft):
    return NfeSignLink.query.filter_by(draft_id=draft.id, organization_id=draft.organization_id,
                                       signed_at=None, revoked_at=None)


def issue(service, draft, xml_id):
    if not enabled():
        raise ValueError("Assinatura por link indisponível.")
    xml = current_xml(service, draft, xml_id)
    service.ensure_authorization_ready(draft)
    now = datetime.utcnow()
    pending(draft).update({"revoked_at": now}, synchronize_session=False)
    token = secrets.token_urlsafe(32)
    code = f"{secrets.randbelow(10**8):08d}"
    link = NfeSignLink(organization_id=draft.organization_id, importer_id=draft.importer_id,
                       draft_id=draft.id, xml_id=xml.id, created_by=service.user_id,
                       access_key=draft.access_key, xml_hash=digest(xml.xml_content),
                       token_hash=digest(token), code_mac=code_mac(token, code),
                       created_at=now, expires_at=now + timedelta(minutes=30))
    db.session.add(link)
    db.session.flush()
    return {**describe(link), "token": token, "code": code}


def describe(link):
    return {"id": str(link.id), "xml_id": str(link.xml_id), "expires_at": link.expires_at.isoformat()+"Z"}


def authorize(payload):
    token, code = payload.get("token"), payload.get("code")
    if (not enabled() or not isinstance(token, str) or not re.fullmatch(r"[\w-]{43}", token, re.ASCII)
            or not isinstance(code, str) or not re.fullmatch(r"[0-9]{8}", code)):
        raise InvalidInvitation(INVALID)
    row = NfeSignLink.query.filter_by(token_hash=digest(token)).first()
    if not row:
        raise InvalidInvitation(INVALID)
    actor = resolve_identity(str(row.created_by))
    if (not actor or not actor.ativo or actor.organization_id != row.organization_id
            or not actor.organization or not actor.organization.ativo or not has_admin_tag(actor)):
        raise InvalidInvitation(INVALID)
    service = ImportNfeService(actor, xsd_validator=NfeXsdValidator(current_app.config.get("NFE_XSD_PATH")))
    # Lock in the same order as issuing/revoking, editing, signing and renumbering.
    try:
        draft = service._lock_numbered_draft(row.draft_id)
    except ValueError:
        raise InvalidInvitation(INVALID) from None
    row = NfeSignLink.query.filter_by(id=row.id).populate_existing().with_for_update().one()
    if (row.revoked_at or row.signed_at or row.expires_at <= datetime.utcnow()
            or row.importer_id != draft.importer_id or row.access_key != draft.access_key):
        raise InvalidInvitation(INVALID)
    if not hmac.compare_digest(row.code_mac, code_mac(token, code)):
        row.failures += 1
        if row.failures >= 5:
            row.revoked_at = datetime.utcnow()
        db.session.commit()
        raise InvalidInvitation(INVALID)
    try:
        xml = current_xml(service, draft, row.xml_id)
        if digest(xml.xml_content) != row.xml_hash:
            raise InvalidInvitation(INVALID)
    except ValueError:
        raise InvalidInvitation(INVALID) from None
    return service, draft, xml, row


def signing_input(xml):
    signer = NfeXmlSigner()
    root = signer._parse(xml.xml_content)
    info = signer._inf_nfe(root)
    signer._validate_issuer(info, xml.access_key[6:20])
    if len(root) != 1 or len(root.findall(f"{{{signer.NFE_NS}}}infNFe")) != 1:
        raise ValueError("Estrutura XML inválida para assinatura.")
    return root, signer._canonicalize(info)


def complete(service, draft, xml, row, payload):
    if not all(isinstance(payload.get(k), str) for k in ("cert", "signature")):
        raise ValueError("Assinatura incompleta.")
    try:
        der = base64.b64decode(payload["cert"], validate=True)
        value = base64.b64decode(payload["signature"], validate=True)
        cert = x509.load_der_x509_certificate(der)
        fingerprint = validate_leaf(cert, row.access_key[6:20])
    except (ValueError, UnsupportedAlgorithm, x509.DuplicateExtension) as exc:
        raise ValueError("Confira o e-CNPJ do emitente, a vigência e a cadeia ICP-Brasil.") from exc
    service.ensure_authorization_ready(draft)
    signed = assemble_verified_xml(xml, cert, value, service.xsd_validator)
    if row.expires_at <= datetime.utcnow():
        raise InvalidInvitation(INVALID)
    service.record_link_signature(draft, xml, row, signed, fingerprint)


def assemble_verified_xml(xml, cert, value, validator):
    """Verify the proof on the server's document. Certificate policy belongs to the caller."""
    root, canonical = signing_input(xml)
    signer = NfeXmlSigner()
    signature = signer._signature_element(
        root, identifier="NFe"+xml.access_key,
        digest_value=base64.b64encode(hashlib.sha1(canonical).digest()).decode(), certificate=cert,
    )
    signature.find(f"{{{signer.DS_NS}}}SignatureValue").text = base64.b64encode(value).decode()
    signed = etree.tostring(root, encoding="UTF-8", xml_declaration=True).decode()
    signer.verify(signed, expected_cnpj=xml.access_key[6:20])
    if not validator.validate(signed, allow_unsigned=False).is_valid:
        raise ValueError("O XML assinado não foi aprovado no XSD.")
    return signed
