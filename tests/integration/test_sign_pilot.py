"""Real validation path with a private test hierarchy, synthetic e-CNPJ and in-memory GCS."""
import base64
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import rsa

from app.cnpj import calculate_cnpj_check_digits
from app.extensions import db
from app.models import Client, FiscalCertificate, NfeDraft, NfeIssuance, NfeSignLink, Organization
from app.models.sign_test import SignTest
from app.services import icp_storage, sign_test as lab
from app.services.nfe_xml_signer import NfeXmlSigner
from tests.integration.test_import_nfe_api_flow import api
from tests.integration.test_sign_test import MANAGE, proof
from tests.unit.test_icp_lcr import chain, pki


CNPJ = "00000000000191"
A1 = "2.16.76.1.2.1.10"


def issue_leaf(pki, cnpj=CNPJ, *, policy=A1, expired=False):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    cert = (x509.CertificateBuilder().subject_name(pki.cert.subject)
            .issuer_name(pki.bundle.authorities[-1].subject)
            .serial_number(x509.random_serial_number()).public_key(key.public_key())
            .not_valid_before(pki.instant-timedelta(days=2))
            .not_valid_after(pki.instant+timedelta(days=-1 if expired else 1))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), True)
            .add_extension(x509.KeyUsage(True, False, False, False, False, False, False, None, None), True)
            .add_extension(x509.SubjectAlternativeName([
                x509.OtherName(x509.ObjectIdentifier("2.16.76.1.3.3"), b"\x0c\x0e" + cnpj.encode())
            ]), False)
            .add_extension(x509.CertificatePolicies([
                x509.PolicyInformation(x509.ObjectIdentifier(policy), None)
            ]), False)
            .sign(pki.issuer_key, hashes.SHA256()))
    return SimpleNamespace(certificate=cert, private_key=key)


def setup_pilot(c, chain, pki):
    c.application.config.update(NFE_SIGN_LINK_TEST_ORG="org-teste", NFE_SIGN_LINK_TRUST_BUCKET="test",
                                NFE_SEFAZ_TRANSMISSION_ENABLED=True)
    icp_storage.publish(chain, pki.bundle)


def create(c, h, cnpj=CNPJ, previous=None):
    return c.post(MANAGE, headers=h, json={"action": "create_a1", "cnpj": cnpj, "id": previous})


def access(result):
    assert result.status_code == 200, result.json
    return {k: result.json[k] for k in ("token", "code")}


def sign(c, credentials, material):
    signer = NfeXmlSigner()
    root = signer._parse(c.post("/sign-test/xml", json=credentials).data.decode())
    info = signer._inf_nfe(root)
    signer.sign_element(root, info, info.get("Id"), material)
    return {"cert": root.findtext(".//{*}X509Certificate"), "signature": root.findtext(".//{*}SignatureValue")}


def test_pilot_uses_frozen_sample_and_discards_signed_document(api, pki, chain):
    c, h, _ = api
    setup_pilot(c, chain, pki)
    first = create(c, h)
    old = access(first)
    holder = issue_leaf(pki)
    old_proof = sign(c, old, holder)
    new = create(c, h, previous=first.json["invite"]["id"])
    credentials = access(new)
    assert c.post("/sign-links/review", json=credentials).status_code == 403
    review = c.post("/sign-test/review", json=credentials).json
    assert review["mode"] == "a1" and review["key"][6:20] == CNPJ
    for field in ("<tpAmb>2</tpAmb>", "<serie>77</serie>", "<nNF>1</nNF>", "<vNF>100.00</vNF>",
                  "ENSAIO CLICK SEM VALOR FISCAL - A1 - " + new.json["invite"]["id"]):
        assert field in review["canonical"]
    assert c.post("/sign-test/preview", json=credentials).data.startswith(b"%PDF")
    submit = lambda data: c.post("/sign-test/complete", json={**credentials, **data})
    signed = sign(c, credentials, holder)
    for invalid in (old_proof, {**signed, "password": "no"}, {**signed, "pfx": "no"},
                    {**signed, "xml": review["canonical"]}, {**signed, "signature": base64.b64encode(b"no").decode()}):
        assert submit(invalid).status_code == 400
    assert submit(signed).json == {"signed": True}
    assert submit(signed).status_code == 403
    row = SignTest.query.one()
    assert row.signed_at and row.signed_xml is None and row.pilot_cnpj == CNPJ
    assert signed["cert"] not in str(vars(row)) and signed["signature"] not in str(vars(row))
    status = c.get(MANAGE, headers=h).json["invite"]
    assert status["status"] == "signed" and status["pilot_cnpj"] == CNPJ
    manage = lambda action: c.post(MANAGE, headers=h, json={"id": status["id"], "action": action})
    assert manage("download").status_code == 409
    assert manage("clear").status_code == 200
    assert all(not m.query.count() for m in (SignTest, NfeDraft, NfeSignLink, NfeIssuance, FiscalCertificate))


def test_requires_exact_active_customer_in_own_org(api, pki, chain):
    c, h, _ = api
    setup_pilot(c, chain, pki)
    org = Organization(nome="Outra", slug="outra")
    db.session.add(Client(organization=org, razao_social="Outro cliente", cnpj="11222333000181", ativo=True))
    db.session.commit()
    for bad in ("11222333000181", "", None, "00000000000000", lab.KEY[6:20]):
        assert create(c, h, bad).status_code == 409
    credentials = access(create(c, h))
    customer = Client.query.filter_by(cnpj=CNPJ).one()
    customer.ativo = False
    db.session.commit()
    assert c.post("/sign-test/review", json=credentials).status_code == 403
    assert create(c, h, previous=str(SignTest.query.one().invite_id)).status_code == 409


def test_rejects_wrong_profile_branch_revoked_or_unavailable(api, pki, chain):
    c, h, _ = api
    setup_pilot(c, chain, pki)
    credentials = access(create(c, h))
    submit = lambda data: c.post("/sign-test/complete", json={**credentials, **data})
    branch = "000000000002" + calculate_cnpj_check_digits("000000000002")
    for invalid in (issue_leaf(pki, branch), issue_leaf(pki, expired=True),
                    issue_leaf(pki, policy="2.16.76.1.2.3.4")):
        assert submit(sign(c, credentials, invalid)).status_code == 400
    # A demo invitation rejects company certificates; a pilot rejects temporary ones.
    temp = c.post(MANAGE, headers=h, json={"action": "create", "id": str(SignTest.query.one().invite_id)})
    demo = access(temp)
    assert c.post("/sign-test/complete", json={**demo, **sign(c, demo, issue_leaf(pki, lab.KEY[6:20]))}).status_code == 400
    fake = proof(c, demo)
    credentials = access(create(c, h, previous=temp.json["invite"]["id"]))
    assert submit(fake).status_code == 400
    leaf = issue_leaf(pki)
    signed = sign(c, credentials, leaf)
    revoked = pki.crl(2, 11, revoked=leaf.certificate)
    icp_storage.publish(chain, replace(pki.bundle, crls=(*pki.bundle.crls[:2], revoked)))
    c.application.extensions.pop("click_icp", None)
    assert submit(signed).status_code == 400
    c.application.extensions.pop("click_icp", None)
    chain.content = b""
    assert submit(signed).status_code == 400
    assert SignTest.query.one().signed_at is None
