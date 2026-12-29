import base64
import hashlib
from datetime import datetime
from types import SimpleNamespace
from uuid import uuid4
from xml.etree import ElementTree as ET

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from flask import Flask
from lxml import etree

from app.extensions import db
from app.models.import_process import NfeXmlType, NfeXmlVersion
from app.models.nfe_issuance import NfeCorrection, NfeIssuance
from app.services import nfe_cce as cce
from app.services.nfe_cce_pdf import render_correction
from app.services.nfe_sefaz_issuance import SefazIssuanceService
from tests.helpers import StaticCertificateVault, certificate_material

KEY = "33261200000000000191550010000144221763362375"
TEXT = "Incluir a transportadora Teste & Filhos, Rua José, nº 95."
PAYLOAD = dict(sequence=1, access_key=KEY, correction=TEXT, confirmed=True)
PROT = "133260000000001"


def receipt(code="135", key=KEY):
    return (f'<retEvento xmlns="{cce.NS}" versao="1.00"><infEvento>'
            f'<tpAmb>1</tpAmb><verAplic>Teste</verAplic><cOrgao>33</cOrgao>'
            f'<cStat>{code}</cStat><xMotivo>Resposta de teste</xMotivo><chNFe>{key}</chNFe>'
            '<tpEvento>110110</tpEvento><xEvento>Carta de Correcao</xEvento><nSeqEvento>1</nSeqEvento>'
            f'<dhRegEvento>2026-12-29T14:45:00-03:00</dhRegEvento><nProt>{PROT}</nProt>'
            '</infEvento></retEvento>')


def reply(batch, code="135", key=KEY):
    return (f'<retEnvEvento xmlns="{cce.NS}"><idLote>{batch.findtext(cce.N + "idLote")}</idLote>'
            f'<tpAmb>1</tpAmb><cOrgao>33</cOrgao><cStat>128</cStat>{receipt(code, key)}</retEnvEvento>').encode()


def query(events="", code="100"):
    return (f'<retConsSitNFe xmlns="{cce.NS}"><tpAmb>1</tpAmb><cStat>{code}</cStat>'
            f'<chNFe>{KEY}</chNFe>{events}</retConsSitNFe>').encode()


@pytest.fixture
def fixture():
    app = Flask(__name__)
    app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite://"
    db.init_app(app)
    with app.app_context():
        db.create_all()
        draft = SimpleNamespace(id=uuid4(), importer_id=uuid4(), organization_id=uuid4())
        cert = SimpleNamespace(organization_id=draft.organization_id, client_id=draft.importer_id,
                               id=uuid4(), provider="test", certificate_ref="key", password_ref="pass")
        material = certificate_material(KEY[6:20])
        drafts = SimpleNamespace(user_id=uuid4(), certificate_vault=StaticCertificateVault(material),
                                 certificate_registry=SimpleNamespace(active_for=lambda **kw: cert))
        base = cce.SefazClient({"33": {"authorization": "https://example.invalid/auth",
                                       "protocol": "https://example.invalid/protocol"}})
        service = SefazIssuanceService(drafts, base, enabled=True, production_ufs="RJ")
        issue = NfeIssuance(
            organization_id=draft.organization_id, nfe_draft_id=draft.id, importer_id=draft.importer_id,
            import_process_id=uuid4(), environment="production", status="authorized", model="55",
            series="1", number=14422, access_key=KEY, protocol_number="133260000000000",
            request_hash="x", idempotency_key="x", created_at=datetime.utcnow(), updated_at=datetime.utcnow(),
        )
        db.session.add_all([issue, NfeXmlVersion(
            nfe_draft_id=draft.id, version_number=1, xml_type=NfeXmlType.AUTHORIZED.value,
            access_key=KEY, protocol_number=issue.protocol_number, xml_content="original", generated_at=datetime.utcnow(),
        )])
        db.session.commit()
        yield draft, service, material, issue


def test_signed_wire_xml_and_immutable_invoice(fixture, monkeypatch):
    draft, service, material, issue = fixture
    calls = []

    def post(url, **kwargs):
        calls.append(url)
        if url.endswith("/protocol"):
            return SimpleNamespace(status_code=200, content=query())
        assert url == cce.EVENT_URLS["33"]
        assert 'NFeRecepcaoEvento4/nfeRecepcaoEvento"' in kwargs["headers"]["Content-Type"]
        assert NfeCorrection.query.one().status == "pending"
        root = etree.fromstring(kwargs["data"])
        batch = root.find(".//{*}envEvento")
        info = batch.find(".//{*}infEvento")
        assert info.get("Id") == "ID110110" + KEY + "01"
        assert info.findtext(".//{*}xCorrecao") == TEXT
        assert info.findtext("{*}nSeqEvento") == "1"

        def canonical(node):
            return ET.canonicalize(etree.tostring(node)).encode()

        assert base64.b64decode(batch.findtext(".//{*}DigestValue")) == hashlib.sha1(canonical(info)).digest()
        cert = cce.A1CertificateInspector().load(material, expected_cnpj=KEY[6:20])
        cert.certificate.public_key().verify(
            base64.b64decode(batch.findtext(".//{*}SignatureValue")),
            canonical(batch.find(".//{*}SignedInfo")), padding.PKCS1v15(), hashes.SHA1(),
        )
        return SimpleNamespace(status_code=200, content=reply(batch))

    monkeypatch.setattr(service.client.session, "post", post)
    result = cce.submit(service, draft, PAYLOAD)
    assert result["next_sequence"] == 2 and result["events"][0]["protocol"] == PROT
    row = NfeCorrection.query.one()
    proc = etree.fromstring(row.processed_xml.encode())
    etree.XMLSchema(etree.parse(str(cce.SCHEMAS / "procCCeNFe_v1.00.xsd"))).assertValid(proc)
    assert render_correction(issue, row).startswith(b"%PDF")
    assert issue.status == "authorized" and NfeXmlVersion.query.one().xml_content == "original"
    for data in (PAYLOAD, dict(PAYLOAD, sequence=2), dict(PAYLOAD, sequence=2, confirmed=False)):
        with pytest.raises(ValueError):
            cce.submit(service, draft, data)
    assert len(calls) == 2


@pytest.mark.parametrize("code,key,status", [
    ("135", "33" + "1" * 42, "pending"), ("136", KEY, "pending"), ("573", KEY, "pending"),
    ("594", KEY, "rejected"),
])
def test_ambiguous_vs_definitive_rejection(fixture, monkeypatch, code, key, status):
    draft, service, _, _ = fixture
    monkeypatch.setattr(cce.CorrectionClient, "query_protocol", lambda *a, **kw: query())
    monkeypatch.setattr(cce.CorrectionClient, "send_event", lambda self, batch, *a: reply(batch, code, key))
    result = cce.submit(service, draft, PAYLOAD)
    assert result["events"][0]["status"] == status
    assert result["next_sequence"] == (1 if status == "rejected" else None)
    assert NfeCorrection.query.one().processed_xml is None


def test_timeout_only_recovers_matching_signed_event(fixture, monkeypatch):
    draft, service, _, _ = fixture
    calls = []

    def timeout(*args):
        calls.append(True)
        raise cce.SefazTransportError("timeout")

    monkeypatch.setattr(cce.CorrectionClient, "query_protocol", lambda *a, **kw: query())
    monkeypatch.setattr(cce.CorrectionClient, "send_event", timeout)
    result = cce.submit(service, draft, PAYLOAD)
    with pytest.raises(ValueError):
        cce.submit(service, draft, PAYLOAD)
    request = dict(id=result["events"][0]["id"], access_key=KEY)
    assert cce.submit(service, draft, request, reconcile=True)["next_sequence"] is None
    doc = etree.fromstring(NfeCorrection.query.one().signed_xml.encode())
    event = etree.tostring(doc.find(cce.N + "evento"), encoding="unicode")
    for xml, expected in ((event.replace("Teste", "Outro"), None), (event, 2)):
        response = query(f"<procEventoNFe>{xml}{receipt()}</procEventoNFe>")
        monkeypatch.setattr(cce.CorrectionClient, "query_protocol", lambda *a, **kw: response)
        assert cce.submit(service, draft, request, reconcile=True)["next_sequence"] == expected
    assert len(calls) == 1


def test_eligibility_prevents_io(fixture, monkeypatch):
    draft, service, _, issue = fixture
    monkeypatch.setattr(service.client.session, "post", lambda *a, **kw: pytest.fail("unexpected I/O"))
    for data in (dict(PAYLOAD, confirmed=False), dict(PAYLOAD, correction="curta"),
                 dict(PAYLOAD, access_key="0" * 44), dict(PAYLOAD, sequence=2)):
        with pytest.raises(ValueError):
            cce.submit(service, draft, data)
    service.enabled = False
    with pytest.raises(ValueError):
        cce.submit(service, draft, PAYLOAD)
    service.enabled = True
    for body in (query(code="101"), query(f"<procEventoNFe>{receipt()}</procEventoNFe>")):
        monkeypatch.setattr(cce.CorrectionClient, "query_protocol", lambda *a, **kw: body)
        with pytest.raises(ValueError):
            cce.submit(service, draft, PAYLOAD)
    with pytest.raises(ValueError):
        cce.invoice(SimpleNamespace(**{**vars(draft), "organization_id": uuid4()}))
    issue.status = "signed"
    db.session.commit()
    with pytest.raises(ValueError):
        cce.submit(service, draft, PAYLOAD)
    assert not NfeCorrection.query.count()


def test_lot_rejection_releases_sequence_only_for_matching_lot(fixture, monkeypatch):
    draft, service, _, _ = fixture
    monkeypatch.setattr(cce.CorrectionClient, "query_protocol", lambda *a, **kw: query())

    def reject(self, batch, key, material):
        return (f'<retEnvEvento xmlns="{cce.NS}"><idLote>{batch.findtext(cce.N + "idLote")}</idLote>'
                '<tpAmb>1</tpAmb><cOrgao>33</cOrgao><cStat>215</cStat>'
                '<xMotivo>Falha no esquema XML</xMotivo></retEnvEvento>').encode()

    monkeypatch.setattr(cce.CorrectionClient, "send_event", reject)
    result = cce.submit(service, draft, PAYLOAD)
    assert result["events"][0]["status"] == "rejected" and result["next_sequence"] == 1
    monkeypatch.setattr(cce.CorrectionClient, "send_event",
                        lambda self, batch, key, material: reject(self, batch, key, material).replace(
                            b"<idLote>", b"<idLote>9"))
    result = cce.submit(service, draft, PAYLOAD)
    assert result["events"][0]["status"] == "pending" and result["next_sequence"] is None
