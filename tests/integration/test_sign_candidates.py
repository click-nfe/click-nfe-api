"""Select a client for an A1 exercise using public evidence and the live validation policy."""
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

from cryptography.hazmat.primitives import hashes
from sqlalchemy import event

from app.extensions import db
from app.models import Client, FiscalCertificate, NfeDraft, NfeIssuance, Organization, User
from app.models.import_process import NfeXmlVersion
from app.models.sign_test import SignTest
from app.services import icp_storage
from app.services.nfe_xml_signer import NfeXmlSigner
from tests.integration.test_import_nfe_api_flow import api, prepare_unsigned_nfe
from tests.integration.test_sign_pilot import issue_leaf, setup_pilot
from tests.unit.test_icp_lcr import chain, pki

URL = "/sign-test/candidates"


def register(client, cert, *, active=True, environment="production"):
    now = datetime.utcnow()
    row = FiscalCertificate(
        organization_id=client.organization_id, client_id=client.id, environment=environment,
        provider="gcp_secret_manager", status="active" if active else "disabled", is_active=active,
        certificate_ref=f"not-accessible-{client.id}-{active}-{environment}", password_ref="not-accessible",
        issuer_cnpj=client.cnpj, certificate_cnpj=client.cnpj, created_at=now, updated_at=now,
        certificate_fingerprint_sha256=cert.fingerprint(hashes.SHA256()).hex(),
        valid_until=cert.not_valid_after_utc.replace(tzinfo=None))
    db.session.add(row)
    db.session.flush()
    return row


def history(api, material):
    draft_id, process_id, body, *_ = prepare_unsigned_nfe(api, "PR", "3")
    draft = db.session.get(NfeDraft, UUID(draft_id))
    row = register(draft.importer, material.certificate)
    signer = NfeXmlSigner()
    root = signer._parse(body["xml_content"])
    info = signer._inf_nfe(root)
    signer.sign_element(root, info, info.get("Id"), material)
    from lxml import etree
    now = datetime.utcnow()
    version = NfeXmlVersion(nfe_draft_id=draft.id, xml_type="signed", generated_at=now,
                            xml_content=etree.tostring(root, encoding="unicode"), version_number=1)
    issuance = NfeIssuance(organization_id=draft.organization_id, importer_id=draft.importer_id,
                           import_process_id=UUID(process_id), nfe_draft_id=draft.id, certificate_id=row.id,
                           environment="production", model="55", series="001", number=1, status="signed",
                           idempotency_key="test", request_hash="test", created_at=now, updated_at=now)
    db.session.add_all([version, issuance])
    db.session.commit()
    return row, version, issuance


def test_inventory_is_admin_scoped_read_only_and_revocation_aware(api, pki, chain):
    c, h, _ = api
    assert c.get(URL, headers=h).status_code == 403
    setup_pilot(c, chain, pki)
    material = issue_leaf(pki)
    row, version, issuance = history(api, material)
    other = Organization(nome="Outra", slug="outra")
    customer = Client(organization=other, cnpj=row.issuer_cnpj, razao_social="Fora", ativo=True)
    db.session.add(customer)
    db.session.flush()
    register(customer, material.certificate)
    register(row.client, issue_leaf(pki).certificate, active=False)
    db.session.commit()
    statements = []
    def capture(conn, cursor, statement, *args):
        statements.append(statement.lower())
    event.listen(db.engine, "before_cursor_execute", capture)
    try:
        result = c.get(URL, headers=h)
    finally:
        event.remove(db.engine, "before_cursor_execute", capture)
    assert result.status_code == 200 and result.cache_control.no_store
    assert all(s.lstrip().startswith("select") and "certificate_ref" not in s and "password_ref" not in s
               for s in statements)
    item, = result.json["items"]
    assert item["status"] == "eligible" and item["issuer"] == "Emissora"
    assert set(item) == {"name", "cnpj", "status", "issuer", "until"}
    assert not SignTest.query.count()
    def status():
        return c.get(URL, headers=h).json["items"][0]["status"]

    c.application.extensions.pop("click_icp", None)
    revoked = pki.crl(2, 11, revoked=material.certificate)
    icp_storage.publish(chain, replace(pki.bundle, crls=(*pki.bundle.crls[:2], revoked)))
    assert status() == "invalid"
    c.application.extensions.pop("click_icp", None)
    chain.content = b""
    assert status() == "unavailable"
    row.certificate_fingerprint_sha256 = "0" * 64
    db.session.commit()
    assert status() == "unknown"
    row.certificate_fingerprint_sha256 = material.certificate.fingerprint(hashes.SHA256()).hex()
    issuance.organization_id = other.id
    db.session.commit()
    assert status() == "unknown"
    User.query.one().access_tags = []
    db.session.commit()
    assert c.get(URL, headers=h).status_code == 403


def test_inventory_does_not_guess_from_name_or_issuer_cnpj(api, pki, chain):
    c, h, _ = api
    setup_pilot(c, chain, pki)
    client = Client.query.one()
    cert = issue_leaf(pki).certificate
    register(client, cert, environment="homologation")
    db.session.commit()
    assert c.get(URL, headers=h).json["items"] == []
    row = register(client, cert)
    row.subject_name = "CN=AC SERPRO RFB v5"
    db.session.commit()
    item, = c.get(URL, headers=h).json["items"]
    assert item["issuer"] is None and item["status"] == "unknown"
    row.certificate_cnpj = "00000000000272"
    db.session.commit()
    assert c.get(URL, headers=h).json["items"][0]["status"] == "different_holder"
    c.application.config.update(NFE_SIGN_LINK_TRANSMIT=True)
    assert c.get(URL, headers=h).status_code == 403


def test_other_issuer_expiry_and_invalid_xml_do_not_recommend_a_client(api, pki, chain):
    c, h, _ = api
    setup_pilot(c, chain, pki)
    alternate = SimpleNamespace(**vars(pki))
    alternate.bundle = replace(pki.bundle, authorities=pki.bundle.authorities[:2])
    row, version, _ = history(api, issue_leaf(alternate))
    item, = c.get(URL, headers=h).json["items"]
    assert item["status"] == "other_issuer" and item["issuer"] == "Intermediaria"
    row.valid_until = datetime.utcnow() - timedelta(days=1)
    db.session.commit()
    assert c.get(URL, headers=h).json["items"][0]["status"] == "expired"
    row.valid_until = datetime.utcnow() + timedelta(days=1)
    version.xml_content = "<NFe>"
    db.session.commit()
    assert c.get(URL, headers=h).json["items"][0]["status"] == "invalid"
    row.is_active = False
    db.session.commit()
    assert c.get(URL, headers=h).json["items"][0]["status"] == "inactive"
