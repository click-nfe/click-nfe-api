"""Disposable sample only. No uploaded XML, fiscal draft, PKCS#12 or password."""
import base64
from datetime import datetime, timedelta, timezone
import hmac
from pathlib import Path
import re
import secrets
from types import SimpleNamespace
from uuid import uuid4

from cryptography import x509
from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from flask import current_app
from lxml import etree

from app.auth import has_admin_tag, resolve_identity
from app.cnpj import is_valid_cnpj
from app.extensions import db
from app.models.client import Client
from app.models.sign_test import SignTest
from app.services import nfe_sign_links as links
from app.services.fiscal_certificate import A1CertificateInspector, FiscalCertificateError
from app.services.nfe_access_key_service import NfeAccessKeyService
from app.services.nfe_link_certificates import trust_ready, validate_leaf
from app.services.nfe_xsd_validator import NfeXsdValidator

KEY = "41270112345678000195550770000000011123456788"
SUBJECT = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "CLICK TESTE SEM VALOR FISCAL:12345678000195")])
TEMPLATE = (Path(__file__).resolve().parents[1] / "resources" / "sign_test.xml").read_bytes()
# PC AC SERPRO RFB A1, DPC 7.1.2. Keep paired with the managed issuing CA.
SERPRO_RFB_A1 = x509.ObjectIdentifier("2.16.76.1.2.1.10")


def configured():
    cfg = current_app.config
    return bool(cfg.get("NFE_SIGN_LINK_TEST_ORG") and not cfg.get("NFE_SIGN_LINK_ENABLED")
                and not cfg.get("NFE_SIGN_LINK_TRANSMIT"))


def allowed(user):
    return bool(configured() and user and user.ativo and has_admin_tag(user) and user.organization
                and user.organization.ativo and user.organization.slug == current_app.config["NFE_SIGN_LINK_TEST_ORG"])


def icp_available():
    # The demo key is not part of this chain; real pilots must also pass validate_leaf.
    return bool(current_app.config.get("NFE_SIGN_LINK_TRUST_BUCKET") and trust_ready())


def active_pilot(organization_id, cnpj):
    return (isinstance(cnpj, str) and bool(re.fullmatch("[0-9]{14}", cnpj))
            and is_valid_cnpj(cnpj) and cnpj != KEY[6:20]
            and Client.query.filter_by(organization_id=organization_id, cnpj=cnpj, ativo=True)
            .with_entities(Client.id).first() is not None)


def document(row):
    root = etree.fromstring(TEMPLATE, parser=etree.XMLParser(remove_blank_text=True, resolve_entities=False, no_network=True))
    info = root.find("{*}infNFe")
    if (info is None or info.get("Id") != "NFe" + KEY or info.findtext("{*}ide/{*}tpAmb") != "2"
            or info.findtext("{*}emit/{*}CNPJ") != KEY[6:20] or TEMPLATE.count(b"__INVITE__") != 1):
        raise ValueError("Amostra indisponível.")
    key, challenge = KEY, str(row.invite_id)
    if row.pilot_cnpj is not None:
        # Pure calculation on the fixed template. Never touch a numbering sequence.
        base = KEY[:6] + row.pilot_cnpj + KEY[20:-1]
        key = base + NfeAccessKeyService().calculate_check_digit(base)
        info.set("Id", "NFe" + key)
        info.find("{*}ide/{*}cDV").text = key[-1]
        info.find("{*}emit/{*}CNPJ").text = row.pilot_cnpj
        challenge = "A1 - " + challenge
    text = etree.tostring(root, encoding="unicode").replace("__INVITE__", challenge)
    return SimpleNamespace(xml_content=text, access_key=key)


def state(row):
    if not row:
        return None
    status = ("signed" if row.signed_at else "blocked" if row.failures >= 5 else
              "expired" if row.expires_at <= datetime.utcnow() else "pending")
    return {"id": str(row.invite_id), "status": status, "expires_at": row.expires_at.isoformat()+"Z",
            "pilot_cnpj": row.pilot_cnpj,
            "signed_at": row.signed_at.isoformat()+"Z" if row.signed_at else None}


def issue(user, row, *, pilot_cnpj=None):
    if pilot_cnpj is not None and not active_pilot(user.organization_id, pilot_cnpj):
        raise ValueError("Informe o CNPJ exato de um cliente ativo desta organização.")
    if not icp_available():
        raise ValueError("As listas da ICP-Brasil estão indisponíveis. Confira o atualizador.")
    if row is None:
        row = SignTest(created_by=user.id, organization_id=user.organization_id)
        db.session.add(row)
    token = secrets.token_urlsafe(32)
    code = f"{secrets.randbelow(10**8):08d}"
    row.invite_id = uuid4()
    row.pilot_cnpj = pilot_cnpj
    row.token_hash = links.digest("test:" + token)
    row.code_mac = links.code_mac("test:" + token, code)
    row.expires_at = datetime.utcnow() + timedelta(minutes=30)
    row.failures = 0
    row.signed_at = row.signed_xml = None
    xml = document(row)
    row.xml_hash = links.digest(xml.xml_content)
    validator = NfeXsdValidator(current_app.config.get("NFE_XSD_PATH"))
    if not validator.validate(xml.xml_content, allow_unsigned=True).is_valid:
        raise ValueError("A amostra não passou pela validação do XML.")
    return {"invite": state(row), "token": token, "code": code}


def authorize(data):
    token, code = data.get("token"), data.get("code")
    if (not configured() or not isinstance(token, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{43}", token)
            or not isinstance(code, str) or not re.fullmatch("[0-9]{8}", code)):
        raise links.InvalidInvitation()
    row = SignTest.query.filter_by(token_hash=links.digest("test:" + token)).with_for_update().first()
    if not row or state(row)["status"] != "pending":
        raise links.InvalidInvitation()
    user = resolve_identity(row.created_by)
    if not allowed(user) or user.organization_id != row.organization_id:
        raise links.InvalidInvitation()
    if not hmac.compare_digest(row.code_mac, links.code_mac("test:" + token, code)):
        row.failures += 1
        db.session.commit()
        raise links.InvalidInvitation()
    if row.pilot_cnpj is not None and not active_pilot(row.organization_id, row.pilot_cnpj):
        raise links.InvalidInvitation()
    xml = document(row)
    if row.xml_hash != links.digest(xml.xml_content):
        raise links.InvalidInvitation()
    return row, xml


def validate_pilot(cert, cnpj):
    try:
        policies = cert.extensions.get_extension_for_class(x509.CertificatePolicies).value
        if not any(p.policy_identifier == SERPRO_RFB_A1 for p in policies):
            raise ValueError()
        if any(ext.value.ca for ext in cert.extensions if isinstance(ext.value, x509.BasicConstraints)):
            raise ValueError()
    except (ValueError, x509.ExtensionNotFound) as exc:
        raise FiscalCertificateError("Este ensaio exige um e-CNPJ A1 da AC SERPRO RFB v5.") from exc
    # Production may accept a branch. This rehearsal is bound to one exact establishment.
    if A1CertificateInspector().extract_cnpj(cert) != cnpj:
        raise FiscalCertificateError("O CNPJ do A1 é diferente do CNPJ deste convite.")
    validate_leaf(cert, cnpj)


def complete(row, xml, data):
    if not all(isinstance(data.get(k), str) for k in ("cert", "signature")):
        raise ValueError("Assinatura de teste incompleta.")
    pilot = row.pilot_cnpj is not None
    if not icp_available():
        raise ValueError("Listas da ICP-Brasil indisponíveis. Tente novamente mais tarde.")
    try:
        cert = x509.load_der_x509_certificate(base64.b64decode(data["cert"], validate=True))
        value = base64.b64decode(data["signature"], validate=True)
        now = datetime.now(timezone.utc)
        key = cert.public_key()
        if pilot:
            validate_pilot(cert, row.pilot_cnpj)
        elif (cert.subject != SUBJECT or cert.issuer != SUBJECT or len(cert.extensions)
                or not isinstance(key, rsa.RSAPublicKey) or key.key_size != 2048 or len(value) != 256
                or not cert.not_valid_before_utc <= now < cert.not_valid_after_utc
                or cert.not_valid_after_utc - cert.not_valid_before_utc > timedelta(hours=1)):
            raise ValueError()
        else:
            cert.verify_directly_issued_by(cert)
    except FiscalCertificateError:
        raise
    except (ValueError, TypeError, InvalidSignature, UnsupportedAlgorithm,
            x509.UnsupportedGeneralNameType, x509.DuplicateExtension) as exc:
        if pilot:
            raise ValueError("Confira o certificado público e a assinatura do piloto.") from exc
        raise ValueError("Use apenas o certificado temporário da demonstração.") from exc
    validator = NfeXsdValidator(current_app.config.get("NFE_XSD_PATH"))
    signed = links.assemble_verified_xml(xml, cert, value, validator)
    if row.expires_at <= datetime.utcnow():
        raise links.InvalidInvitation()
    row.signed_xml = None if pilot else signed
    row.signed_at = datetime.utcnow()
