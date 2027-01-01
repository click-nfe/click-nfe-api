"""The training session never creates a customer, draft, A1, issuance or sign link."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import rsa

from app.extensions import db
from app.models import User, NfeDraft, NfeSignLink, NfeIssuance, FiscalCertificate
from app.models.sign_test import SignTest
from app.services import sign_test as lab
from app.services.nfe_xml_signer import NfeXmlSigner
from tests.integration.test_import_nfe_api_flow import api


MANAGE = "/sign-test/manage"


def start(api, monkeypatch):
    c, h, _ = api
    c.application.config.update(NFE_SIGN_LINK_TEST_ORG="org-teste", NFE_SIGN_LINK_TRUST_BUCKET="test")
    monkeypatch.setattr(lab, "trust_ready", lambda: True)
    result = c.post(MANAGE, headers=h, json={"action": "create", "id": None})
    assert result.status_code == 200
    return {key: result.json[key] for key in ("token", "code")}


def proof(c, access, subject=lab.SUBJECT):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
            .serial_number(x509.random_serial_number()).public_key(key.public_key())
            .not_valid_before(now-timedelta(minutes=1)).not_valid_after(now+timedelta(minutes=30))
            .sign(key, hashes.SHA256()))
    signer = NfeXmlSigner()
    root = signer._parse(c.post("/sign-test/xml", json=access).data.decode())
    signer.sign_element(root, signer._inf_nfe(root), "NFe"+lab.KEY,
                        SimpleNamespace(certificate=cert, private_key=key))
    return {"cert": root.findtext(".//{*}X509Certificate"), "signature": root.findtext(".//{*}SignatureValue")}


def test_one_use_rehearsal_separate_from_fiscal_flow(api, monkeypatch):
    c, h, _ = api
    assert c.get(MANAGE, headers=h).json == {"enabled": False}
    assert c.post(MANAGE, headers=h, json={"action": "create", "id": None}).status_code == 403
    access = start(api, monkeypatch)
    assert c.post("/sign-links/review", json=access).status_code == 403
    assert c.post("/sign-test/review", json={**access, "password": "no"}).status_code == 400
    preview = c.post("/sign-test/preview", json=access)
    assert preview.data.startswith(b"%PDF") and preview.cache_control.no_store
    status = c.get(MANAGE, headers=h).json
    assert access["token"] not in str(status) and "code" not in status
    original_id = status["invite"]["id"]
    old = proof(c, access)
    create = lambda: c.post(MANAGE, headers=h, json={"action": "create", "id": original_id})
    new = create().json
    assert create().status_code == 409
    assert c.post("/sign-test/review", json=access).status_code == 403
    access = {key: new[key] for key in ("token", "code")}
    submit = lambda data: c.post("/sign-test/complete", json={**access, **data})
    assert submit(old).status_code == 400  # A valid signature on another challenge is not accepted.
    assert submit(proof(c, access, x509.Name([]))).status_code == 400
    signed = proof(c, access)
    monkeypatch.setattr(lab, "trust_ready", lambda: False)
    assert submit(signed).status_code == 400
    monkeypatch.setattr(lab, "trust_ready", lambda: True)
    assert submit(signed).json == {"signed": True}
    assert submit(signed).status_code == 403
    assert c.get(MANAGE, headers=h).json["invite"]["status"] == "signed"
    assert c.post(MANAGE, headers=h, json={"action": "revoke", "id": new["invite"]["id"]}).status_code == 409
    download = c.post(MANAGE, headers=h, json={"action": "download", "id": new["invite"]["id"]})
    assert b"<tpAmb>2</tpAmb>" in download.data and b"ENSAIO CLICK" in download.data
    NfeXmlSigner().verify(download.data.decode(), expected_cnpj=lab.KEY[6:20])
    assert all(not model.query.count() for model in (NfeDraft, NfeSignLink, NfeIssuance, FiscalCertificate))
    assert c.post(MANAGE, headers=h, json={"action": "clear", "id": new["invite"]["id"]}).status_code == 200
    assert not SignTest.query.count()


def test_admin_scope_revocation_and_limits(api, monkeypatch):
    c, h, _ = api
    access = start(api, monkeypatch)
    review = lambda data: c.post("/sign-test/review", json=data)
    assert review(access).status_code == 200
    for cfg, value in [("NFE_SIGN_LINK_TEST_ORG", "other"), ("NFE_SIGN_LINK_ENABLED", True),
                       ("NFE_SIGN_LINK_TRANSMIT", True)]:
        with monkeypatch.context() as patch:
            patch.setitem(c.application.config, cfg, value)
            assert review(access).status_code == 403
            assert not c.get(MANAGE, headers=h).json["enabled"]
    user = User.query.one()
    user.access_tags = []
    db.session.commit()
    assert review(access).status_code == 403
    assert c.get(MANAGE, headers=h).status_code == 403
    user.access_tags = ["admin"]
    db.session.commit()
    wrong = {**access, "code": f"{int(access['code']) ^ 1:08d}"}
    for _ in range(5):
        assert review(wrong).status_code == 403
    assert review(access).status_code == 403
    assert c.get(MANAGE, headers=h).json["invite"]["status"] == "blocked"
    old_id = str(SignTest.query.one().invite_id)
    assert c.post(MANAGE, headers=h, json={"action": "clear", "id": old_id}).status_code == 200
    access = start(api, monkeypatch)
    current = str(SignTest.query.one().invite_id)
    assert c.post(MANAGE, headers=h, json={"action": "revoke", "id": current}).status_code == 200
    assert review(access).status_code == 403
    access = start(api, monkeypatch)
    row = SignTest.query.one()
    row.expires_at = datetime.utcnow() - timedelta(seconds=1)
    db.session.commit()
    assert review(access).status_code == 403
    monkeypatch.setattr(lab, "trust_ready", lambda: False)
    assert c.post(MANAGE, headers=h, json={"action": "create", "id": str(row.invite_id)}).status_code == 409
