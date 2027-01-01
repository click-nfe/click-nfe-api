"""Browser-equivalent signature and separate mTLS sender, without external requests."""
import base64
from datetime import datetime, timedelta, timezone

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID, ObjectIdentifier
from lxml import etree

from app.extensions import db
from app.models.import_process import NfeDraft, NfeXmlVersion
from app.models.nfe_issuance import FiscalCertificate, NfeIssuance, NfeSignLink
from app.services.fiscal_certificate import CertificateMaterial
from app.services.nfe_sefaz import SefazTransportError
from app.services.nfe_xml_signer import NfeXmlSigner
from tests.integration.test_import_nfe_api_flow import api, prepare_unsigned_nfe


def make_pki(directory):
    now = datetime.now(timezone.utc)

    def issue(name, issuer=None, *, ca=False, tls=False):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'Teste ' + name)])
        builder = (x509.CertificateBuilder().subject_name(subject)
                   .issuer_name(issuer[1].subject if issuer else subject)
                   .serial_number(x509.random_serial_number()).public_key(key.public_key())
                   .not_valid_before(now-timedelta(days=1)).not_valid_after(now+timedelta(days=3))
                   .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
                   .add_extension(x509.KeyUsage(True, False, False, False, False, ca, ca, None, None), critical=True))
        if not ca:
            builder = builder.add_extension(x509.SubjectAlternativeName([
                x509.OtherName(ObjectIdentifier("2.16.76.1.3.3"), b"\x0c\x0e" + name.encode())
            ]), critical=False)
        if tls:
            builder = builder.add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), False)
        return key, builder.sign(issuer[0] if issuer else key, hashes.SHA256())

    root = issue("raiz", ca=True)
    ca = issue("intermediaria", root, ca=True)
    pem = serialization.Encoding.PEM
    (directory/"roots.pem").write_bytes(root[1].public_bytes(pem))
    (directory/"intermediates.pem").write_bytes(ca[1].public_bytes(pem))
    (directory/"crls.pem").write_bytes(b"".join(
        x509.CertificateRevocationListBuilder().issuer_name(cert.subject)
        .last_update(now-timedelta(minutes=3)).next_update(now+timedelta(hours=3))
        .sign(key, hashes.SHA256()).public_bytes(pem)
        for key, cert in [ca, root]
    ))

    def material(cnpj, tls=False):
        key, cert = issue(cnpj, ca, tls=tls)
        raw = pkcs12.serialize_key_and_certificates(
            b"teste", key, cert, None, serialization.BestAvailableEncryption(b"senha"))
        return CertificateMaterial(raw, b"senha")
    return material


@pytest.fixture
def setup_link(api, tmp_path):
    client, headers, _ = api
    draft, _, body, version, _, _ = prepare_unsigned_nfe(api, "PR", "3")
    url = f"/nfe-drafts/{draft}/sign-link"
    create = lambda: client.post(url, headers=headers, json={"action": "create", "xml_id": version})
    assert create().status_code == 409
    material = make_pki(tmp_path)
    client.application.config.update(NFE_SIGN_LINK_ENABLED=True, NFE_SIGN_LINK_TRUST_DIR=str(tmp_path))
    return url, create, material, body


def credentials(create):
    response = create()
    assert response.status_code == 200, response.get_json()
    return {k: response.json[k] for k in ("token", "code")}


def test_renew_revoke_expire_and_invalidate_after_edit(api, setup_link):
    client, headers, _ = api
    url, create, _, _ = setup_link
    review = lambda data: client.post("/sign-links/review", json=data)
    old = credentials(create)
    new = credentials(create)
    assert review(old).status_code == 403
    assert review(new).status_code == 200
    status = client.get(url, headers=headers).json
    assert "token" not in str(status) and new["code"] not in str(status)
    assert client.post(url, headers=headers, json={"action": "revoke", "id": status["pending"]["id"]}).status_code == 200
    assert review(new).status_code == 403
    new = credentials(create)
    for _ in range(5):
        assert review({**new, "code": f"{int(new['code']) ^ 1:08d}"}).status_code == 403
    assert review(new).status_code == 403
    new = credentials(create)
    NfeSignLink.query.filter_by(revoked_at=None).one().expires_at = datetime.utcnow() - timedelta(minutes=1)
    db.session.commit()
    assert review(new).status_code == 403
    new = credentials(create)
    assert client.patch(url.removesuffix("/sign-link"), headers=headers,
                        json={"document": {"print_type": "1"}}).status_code == 200
    assert review(new).status_code == 403


def test_preserve_invited_process_and_revoke_on_archive(api, setup_link):
    client, headers, importer = api
    url, create, _, _ = setup_link
    draft = NfeDraft.query.one()
    process = f"/import-processes/{draft.import_process_id}"
    key, number = draft.access_key, draft.number
    access = credentials(create)
    link_id = NfeSignLink.query.one().xml_id
    response = client.delete(process, headers=headers)
    assert response.status_code == 409 and "arquive" in response.json["message"]
    assert client.post("/sign-links/review", json=access).status_code == 200
    archived = client.post(url.removesuffix("sign-link") + "remove", headers=headers,
                           json={"reason": "Operação interrompida antes de assinar."})
    assert archived.status_code == 200 and archived.json["deletion_mode"] == "archived"
    assert client.post("/sign-links/review", json=access).status_code == 403
    assert client.delete(process, headers=headers).status_code == 409
    db.session.expire_all()
    assert NfeSignLink.query.one().revoked_at is not None
    assert db.session.get(NfeXmlVersion, link_id).access_key == key
    assert NfeDraft.query.one().number == number

    clean = client.post("/import-processes", headers=headers, json={
        "importer_id": importer, "reference_code": "SEM-CONVITE", "source": "manual",
    })
    assert clean.status_code == 201
    assert client.delete(f"/import-processes/{clean.json['id']}", headers=headers).status_code == 204


def test_client_signature_then_separate_transmitter(api, setup_link, tmp_path):
    client, headers, _ = api
    url, create, material, body = setup_link
    access = credentials(create)
    preview = client.post("/sign-links/preview", json=access)
    assert preview.data.startswith(b"%PDF") and "no-store" in preview.cache_control.to_header()
    signer = NfeXmlSigner()
    review = client.post("/sign-links/review", json=access).json
    assert review["canonical"].encode() == signer._canonicalize(signer._inf_nfe(signer._parse(body["xml_content"])))
    signer_key = material("00000000000191")
    signed = signer.sign(body["xml_content"], material=signer_key, expected_cnpj="00000000000191")
    root = etree.fromstring(signed.signed_xml.encode())
    cert = root.findtext(f".//{{{signer.DS_NS}}}X509Certificate")
    signature = root.findtext(f".//{{{signer.DS_NS}}}SignatureValue")
    complete = lambda **extra: client.post("/sign-links/complete", json={
        **access, "signature": signature, "cert": cert, **extra,
    })
    assert complete(password="not accepted").status_code == 400
    assert complete(signature=base64.b64encode(b"invalid").decode()).status_code == 400
    crls = tmp_path / "crls.pem"
    original = crls.read_bytes()
    crls.write_bytes(b"")
    assert complete().status_code == 400  # Missing revocation evidence fails closed.
    crls.write_bytes(original)
    assert not NfeIssuance.query.count()
    result = complete()
    assert result.status_code == 200, result.json
    assert complete().status_code == 403
    assert not FiscalCertificate.query.count()
    assert NfeIssuance.query.one().certificate_id is None
    assert NfeSignLink.query.one().signed_at is not None
    process_id = NfeIssuance.query.one().import_process_id
    assert client.delete(f"/import-processes/{process_id}", headers=headers).status_code == 409
    assert client.post(url.removesuffix("sign-link")+"remove", headers=headers,
                       json={"reason": "Não deve arquivar nota assinada."}).status_code == 400
    assert create().status_code == 409

    class Gateway:
        calls = 0

        def endpoint(self, *_):
            return "https://example.invalid"

        def authorize(self, xml, tls):
            self.calls += 1
            assert xml == signed.signed_xml and tls == sender
            raise SefazTransportError("Timeout simulado")

        def query_protocol(self, key, state, tls):
            self.calls += 1
            assert tls == sender
            raise SefazTransportError("Sem retorno simulado")

    fake = Gateway()
    cfg = client.application.config
    cfg.update(NFE_SEFAZ_CLIENT=fake, NFE_SEFAZ_TRANSMISSION_ENABLED=True, NFE_SEFAZ_PRODUCTION_UFS="PR")
    sefaz = url.removesuffix("sign-link")+"sefaz"
    send = lambda: client.post(sefaz+"/transmit", headers=headers)
    assert client.get(sefaz, headers=headers).json["enabled"] is False
    assert send().status_code == 400 and not fake.calls
    sender = material("11222333000181", tls=True)
    (tmp_path/"sender").write_bytes(sender.pkcs12_bytes)
    (tmp_path/"pass").write_bytes(sender.password)
    cfg.update(NFE_SIGN_LINK_SENDER_CNPJ="11222333000181", NFE_SIGN_LINK_SENDER_PFX=str(tmp_path/"sender"),
               NFE_SIGN_LINK_SENDER_PASSWORD=str(tmp_path/"pass"))
    assert send().status_code == 400 and not fake.calls
    cfg.update(NFE_SIGN_LINK_TRANSMIT=True)
    cfg.update(NFE_SIGN_LINK_SENDER_CNPJ="00000000000191")
    assert send().status_code == 400 and not fake.calls
    cfg.update(NFE_SIGN_LINK_SENDER_CNPJ="11222333000181")
    assert send().status_code == 503 and fake.calls == 1
    assert send().status_code == 400 and fake.calls == 1
    cfg.update(NFE_SIGN_LINK_TRANSMIT=False, NFE_SIGN_LINK_ENABLED=False)
    assert client.post(sefaz+"/reconcile", headers=headers).status_code == 503 and fake.calls == 2


def test_transmitter_status_without_issuer_certificate(api, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from app import sefaz_cli
    client, _, _ = api
    sender = make_pki(tmp_path)("11222333000181", tls=True)
    (tmp_path/"sender").write_bytes(sender.pkcs12_bytes)
    (tmp_path/"pass").write_bytes(sender.password)
    client.application.config.update(NFE_SIGN_LINK_TRUST_DIR=str(tmp_path),
                                     NFE_SIGN_LINK_SENDER_CNPJ="11222333000181",
                                     NFE_SIGN_LINK_SENDER_PFX=str(tmp_path/"sender"),
                                     NFE_SIGN_LINK_SENDER_PASSWORD=str(tmp_path/"pass"))
    calls = []

    def probe(config, state, environment):
        assert state == "41" and environment == "homologacao"

        def status(uf, auth):
            calls.append((uf, auth == sender))
            return SimpleNamespace(code="107", message="Operação")
        return SimpleNamespace(service_status=status)

    monkeypatch.setattr(sefaz_cli, "status_client", probe)
    result = client.application.test_cli_runner().invoke(args=["sefaz", "status-transmissor", "--uf", "PR"])
    assert result.exit_code == 0, result.exception
    assert calls == [("41", True)] and "107" in result.output
