"""Read-only, organization-scoped pilot check. Never resolve a credential or its references."""
import base64
from datetime import datetime, timezone

from cryptography import x509
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes
from cryptography.x509.oid import NameOID
from flask import current_app
from sqlalchemy import select

from app.cnpj import is_valid_cnpj
from app.extensions import db
from app.models.client import Client
from app.models.import_process import NfeDraft, NfeXmlVersion
from app.models.nfe_issuance import FiscalCertificate, NfeIssuance
from app.services import sign_test
from app.services.icp_storage import managed_verifier
from app.services.nfe_xml_signer import NfeXmlSigner


def _registrations(org):
    """One production registration per active customer, preferring the active one."""
    fc = FiscalCertificate
    current = (select(fc.id)
               .where(fc.organization_id == org, fc.client_id == Client.id, fc.environment == "production")
               .order_by(fc.is_active.desc(), fc.updated_at.desc(), fc.id.desc())
               .correlate(Client).limit(1).scalar_subquery())
    # Only a signature linked to this registration, customer and organization can serve
    # as evidence. A reissued certificate with the same holder is not interchangeable.
    signed = (select(NfeXmlVersion.xml_content).select_from(NfeIssuance)
              .join(NfeDraft, NfeDraft.id == NfeIssuance.nfe_draft_id)
              .join(NfeXmlVersion, NfeXmlVersion.nfe_draft_id == NfeDraft.id)
              .where(NfeIssuance.organization_id == org, NfeDraft.organization_id == org,
                     NfeIssuance.importer_id == Client.id, NfeDraft.importer_id == Client.id,
                     NfeIssuance.environment == "production", NfeDraft.environment == "production",
                     NfeIssuance.certificate_id == fc.id, fc.is_active.is_(True),
                     fc.certificate_fingerprint_sha256.isnot(None), NfeXmlVersion.xml_type == "signed")
              .order_by(NfeXmlVersion.generated_at.desc(), NfeXmlVersion.version_number.desc())
              .correlate(Client, fc).limit(1).scalar_subquery())
    return (db.session.query(Client.razao_social, Client.cnpj, fc.certificate_cnpj, fc.issuer_cnpj,
                             fc.is_active, fc.status, fc.valid_until, fc.certificate_fingerprint_sha256,
                             signed.label("signed_xml"))
            .select_from(Client).join(fc, fc.id == current)
            .filter(Client.organization_id == org, Client.ativo.is_(True), fc.organization_id == org)
            .order_by(Client.razao_social, Client.id).yield_per(8))


def _public_certificate(row):
    if not row.signed_xml or not row.certificate_fingerprint_sha256:
        return None
    root = NfeXmlSigner()._parse(row.signed_xml)
    ds = "{" + NfeXmlSigner.DS_NS + "}"
    path = "/".join(ds + name for name in ("Signature", "KeyInfo", "X509Data", "X509Certificate"))
    nodes = root.findall(path)
    if len(nodes) != 1 or not nodes[0].text or len(nodes[0].text) > 65536:
        return None
    cert = x509.load_der_x509_certificate(base64.b64decode("".join(nodes[0].text.split()), validate=True))
    if cert.fingerprint(hashes.SHA256()).hex() != row.certificate_fingerprint_sha256.lower():
        return None
    return cert


def _check(row, issuer, now):
    result = {"name": row.razao_social, "cnpj": row.cnpj, "issuer": None,
              "until": row.valid_until.isoformat() + "Z" if row.valid_until else None}

    def outcome(status):
        return {**result, "status": status}

    if row.status == "expired":
        return outcome("expired")
    if not row.is_active or row.status != "active":
        return outcome("inactive")
    try:
        cert = _public_certificate(row)
        if cert is not None:
            if cert.issuer == cert.subject:
                return outcome("invalid")
            names = cert.issuer.get_attributes_for_oid(NameOID.COMMON_NAME)
            result["issuer"] = str(names[0].value)[:160] if names else None
            result["until"] = cert.not_valid_after_utc.isoformat()
        if row.valid_until and row.valid_until <= now.replace(tzinfo=None):
            return outcome("expired")
        if row.cnpj != row.issuer_cnpj or (row.certificate_cnpj and row.certificate_cnpj != row.cnpj):
            return outcome("different_holder")
        if cert is None:
            return outcome("unknown")
        if cert.not_valid_after_utc <= now:
            return outcome("expired")
        if issuer is None:
            return outcome("unavailable")
        if cert.issuer != issuer:
            return outcome("other_issuer")
        if row.cnpj == sign_test.KEY[6:20] or not is_valid_cnpj(row.cnpj):
            return outcome("invalid")
        # Same policy, exact establishment, pinned issuer, chain and CRLs as /complete.
        sign_test.validate_pilot(cert, row.cnpj)
        return outcome("eligible")
    except (ValueError, TypeError, UnsupportedAlgorithm, x509.DuplicateExtension, x509.UnsupportedGeneralNameType):
        return outcome("invalid")


def inventory(organization_id):
    now = datetime.now(timezone.utc)
    issuer = None
    if sign_test.icp_available():
        try:
            issuer = managed_verifier(current_app).issuer.subject
        except Exception as exc:
            current_app.logger.warning("ICP indisponível na consulta: %s", type(exc).__name__)
    items = [_check(row, issuer, now) for row in _registrations(organization_id)]
    items.sort(key=lambda item: item["status"] != "eligible")
    return {"items": items, "icp_ready": issuer is not None, "checked_at": now.isoformat()}
