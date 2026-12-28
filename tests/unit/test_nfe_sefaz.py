import socket
import ssl
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests
from cryptography import x509
from cryptography.hazmat.primitives import hashes

from app.services import nfe_sefaz
from app.services.nfe_sefaz import NS, SefazClient, SefazTransportError, check_signed_payments, parse_reply
from app.services.nfe_sefaz_issuance import SefazIssuanceService
from tests.helpers import certificate_material
from lxml import etree


KEY = "35" + "1" * 42


@pytest.mark.parametrize("client_type,state,endpoint", [
    (SefazClient, "33", "https://nfe.svrs.rs.gov.br/ws/NfeStatusServico/NfeStatusServico4.asmx"),
    (nfe_sefaz.HomologationClient, "33", "https://nfe-homologacao.svrs.rs.gov.br/ws/NfeStatusServico/NfeStatusServico4.asmx"),
    (SefazClient, "35", "https://nfe.fazenda.sp.gov.br/ws/nfestatusservico4.asmx"),
    (nfe_sefaz.HomologationClient, "35", "https://homologacao.nfe.fazenda.sp.gov.br/ws/nfestatusservico4.asmx"),
    (SefazClient, "41", "https://nfe.sefa.pr.gov.br/nfe/NFeStatusServico4"),
    (nfe_sefaz.HomologationClient, "41", "https://homologacao.nfe.sefa.pr.gov.br/nfe/NFeStatusServico4"),
])
def test_status_adds_only_verified_public_cas_and_keeps_mtls(client_type, state, endpoint, monkeypatch):
    monkeypatch.delenv("REQUESTS_CA_BUNDLE", raising=False)
    monkeypatch.delenv("CURL_CA_BUNDLE", raising=False)
    client = client_type({state: {"status": endpoint}})
    paths = []

    def send(request, **options):
        assert request.url == endpoint and not options["allow_redirects"]
        assert b"consStatServ" in request.body and b"enviNFe" not in request.body
        ca_path = Path(options["verify"])
        paths.extend([ca_path, *map(Path, options["cert"])])
        assert len(set(paths)) == 3 and all(path.is_file() for path in paths)
        original = Path(requests.certs.where()).read_bytes()
        bundle = ca_path.read_bytes()
        assert bundle.startswith(original) and b"PRIVATE KEY" not in bundle
        root, issuer = x509.load_pem_x509_certificates(bundle[len(original):])
        assert root.fingerprint(hashes.SHA256()).hex() == "6e0bff069a26994c15de2c4888cc54af84882e5495b7fbf66be9ccffec7489f6"
        assert issuer.fingerprint(hashes.SHA256()).hex() == "8e30f7f0b678ca1440a94a5be416bed9ae5aff7f0f2e08d4bbe28af2c8eb8660"
        issuer.verify_directly_issued_by(root)
        ctx = ssl.create_default_context(cafile=str(ca_path))
        assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname
        assert issuer.public_bytes(nfe_sefaz.serialization.Encoding.DER) in ctx.get_ca_certs(binary_form=True)
        return SimpleNamespace(status_code=200, content=(
            f'<retConsStatServ xmlns="{NS}"><tpAmb>{client.environment}</tpAmb>'
            '<cStat>107</cStat></retConsStatServ>').encode())

    monkeypatch.setattr(client.session, "send", send)
    assert client.service_status(state, certificate_material("00000000000191")).code == "107"
    assert paths and not any(path.exists() for path in paths)
    assert client.session.verify is True


@pytest.mark.parametrize("state,endpoint", [
    ("33", "https://nfe.svrs.rs.gov.br.example.invalid"),
    ("33", "https://nfe-homologacao.svrs.rs.gov.br:8443"),
    ("33", "http://nfe.svrs.rs.gov.br"),
    ("33", "https://nfe.sefa.pr.gov.br"),
    ("33", "https://nfe.fazenda.sp.gov.br"),
    ("42", "https://nfe.svrs.rs.gov.br"),
    ("35", "https://nfe-homologacao.svrs.rs.gov.br"),
    ("42", "https://nfe.fazenda.sp.gov.br"),
    ("35", "https://nfe.fazenda.sp.gov.br.example.invalid"),
    ("35", "https://nfe.fazenda.sp.gov.br:8443"),
    ("41", "https://nfe.fazenda.sp.gov.br"),
    ("35", "https://nfe.sefa.pr.gov.br"),
    ("41", "https://homologacao.nfe.sefa.pr.gov.br.example.invalid"),
    ("41", "https://nfe.sefa.pr.gov.br:8443"),
    ("41", "http://nfe.sefa.pr.gov.br"),
])
def test_icp_cas_are_not_applied_to_other_destinations(state, endpoint, tmp_path):
    session = requests.Session()
    session.trust_env = False
    client = SefazClient({}, session=session)
    assert client._server_tls_options(state, endpoint, tmp_path) == {}


@pytest.mark.parametrize("state,endpoint", [
    ("33", "https://nfe-homologacao.svrs.rs.gov.br/ws/NfeStatusServico/NfeStatusServico4.asmx"),
    ("35", "https://nfe.fazenda.sp.gov.br/ws/nfestatusservico4.asmx"),
    ("41", "https://nfe.sefa.pr.gov.br/nfe/NFeStatusServico4"),
])
def test_preserves_explicit_trust_store_and_fails_closed_if_bundle_is_missing(state, endpoint, monkeypatch, tmp_path):
    client = SefazClient({state: {"status": endpoint}})
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", "operator.pem")
    assert client._server_tls_options(state, endpoint, tmp_path) == {}
    client.session.trust_env = False
    monkeypatch.setattr(nfe_sefaz, "_ICP_BRASIL_CA", tmp_path / "missing.pem")
    monkeypatch.setattr(client.session, "post", lambda *a, **kw: pytest.fail("unexpected POST"))
    with pytest.raises(SefazTransportError) as failure:
        client.service_status(state, certificate_material("00000000000191"))
    assert failure.value.reason == "tls_ca"


@pytest.mark.parametrize("response,reason", [
    (requests.exceptions.SSLError("sensitive"), "tls"),
    (requests.ConnectTimeout("sensitive"), "timeout"),
    (requests.ConnectionError("sensitive"), "connection"),
    ((500, b'<Envelope xmlns="http://www.w3.org/2003/05/soap-envelope"><Body><Fault>sensitive</Fault></Body></Envelope>'), "soap_fault"),
    ((502, b"sensitive"), "http"),
    ((200, b"sensitive"), "xml"),
    ((200, b"<html>sensitive</html>"), "missing_result"),
    ((200, f'<retConsStatServ xmlns="{NS}"><tpAmb>2</tpAmb><cStat>107</cStat></retConsStatServ>'.encode()), "environment"),
])
def test_status_diagnostics_do_not_expose_raw_response_or_suggest_retrying_the_invoice(response, reason):
    def post(*args, **kwargs):
        if isinstance(response, Exception):
            raise response
        return SimpleNamespace(status_code=response[0], content=response[1])

    client = SefazClient({"35": {"status": "https://test.invalid/"}}, session=SimpleNamespace(post=post))
    with pytest.raises(SefazTransportError) as failed:
        client.service_status("35", certificate_material("00000000000191"))
    error = failed.value
    assert error.reason == reason
    assert error.http_status == (None if isinstance(response, Exception) else response[0])
    assert "sensitive" not in error.status_message()
    assert "consulte a chave" not in error.status_message()


@pytest.mark.parametrize("cause,reason,detail", [
    (ssl.SSLCertVerificationError("sensitive"), "tls_server", "verify_code:20"),
    (socket.gaierror(-2, "sensitive"), "dns", "errno:-2"),
])
def test_nested_network_failures_preserve_only_system_codes(cause, reason, detail):
    from app.services.nfe_sefaz import transport_detail

    def post(*args, **kwargs):
        if isinstance(cause, ssl.SSLCertVerificationError):
            cause.verify_code = 20
            raise requests.exceptions.SSLError("sensitive") from cause
        raise requests.ConnectionError("sensitive") from cause

    client = SefazClient({"35": {"status": "https://test.invalid/"}}, session=SimpleNamespace(post=post))
    with pytest.raises(SefazTransportError) as failed:
        client.service_status("35", certificate_material("00000000000191"))
    assert failed.value.reason == reason
    assert transport_detail(failed.value) == detail


def test_status_guidance_for_duplicate_outage_and_rejection():
    guide = SefazIssuanceService._next_action
    pending = SimpleNamespace(status="processing")
    assert "duplicidade" in guide(pending, SimpleNamespace(response_code="204"))
    assert "indisponível" in guide(pending, SimpleNamespace(response_code="109"))
    assert "não será reenviada" in guide(SimpleNamespace(status="rejected"), SimpleNamespace(response_code="539"))


def reply(code, protocol=""):
    return (f'<retConsReciNFe xmlns="{NS}"><tpAmb>1</tpAmb>'
            f'<cStat>{code}</cStat><xMotivo>Resultado</xMotivo>{protocol}'
            '</retConsReciNFe>').encode()


def test_receipt_requires_matching_key_and_protocol_for_authorization():
    protocol = (f'<protNFe><infProt><tpAmb>1</tpAmb><chNFe>{KEY}</chNFe>'
                '<nProt>141260000000001</nProt><cStat>100</cStat>'
                '<xMotivo>Autorizado</xMotivo></infProt></protNFe>')
    parsed = parse_reply(reply("104", protocol), KEY, kind="receipt")
    assert parsed.code == "100" and parsed.protocol == "141260000000001"
    with pytest.raises(SefazTransportError):
        parse_reply(reply("104", protocol.replace(KEY, "42" + "1" * 42)), KEY, kind="receipt")
    with pytest.raises(SefazTransportError):
        parse_reply(reply("100"), KEY, kind="receipt")


def test_receipt_pending_and_https_endpoints():
    assert parse_reply(reply("105"), KEY, kind="receipt").code == "105"
    client = SefazClient({"41": {"authorization": "http://insecure.example"}})
    with pytest.raises(ValueError):
        client.endpoint("41", "authorization")


def test_soap_request_uses_signed_xml_and_tls_without_network():
    class Session:
        def post(self, url, *, data, headers, cert, timeout, allow_redirects):
            assert url == "https://sefaz.example.invalid/authorize"
            assert timeout == 5 and allow_redirects is False
            assert "nfeAutorizacaoLote" in headers["Content-Type"]
            lot = etree.fromstring(data).find(f".//{{{NS}}}enviNFe")
            assert lot.findtext(f"{{{NS}}}indSinc") == "1"
            assert len(lot.findall(f"{{{NS}}}NFe")) == 1
            assert lot.find(f"{{{NS}}}NFe/{{{NS}}}infNFe").get("Id") == "NFe" + KEY
            assert all(__import__("pathlib").Path(path).exists() for path in cert)
            return type("Response", (), {"status_code": 200, "content": (
                f'<retEnviNFe xmlns="{NS}"><tpAmb>1</tpAmb><cStat>104</cStat>'
                f'<protNFe><infProt><tpAmb>1</tpAmb><chNFe>{KEY}</chNFe>'
                '<cStat>100</cStat><nProt>135260000000001</nProt>'
                '</infProt></protNFe></retEnviNFe>').encode()})()

    signed = (f'<NFe xmlns="{NS}"><infNFe Id="NFe{KEY}"><ide>'
              '<cUF>35</cUF><tpAmb>1</tpAmb></ide><emit><enderEmit><UF>SP</UF></enderEmit></emit></infNFe></NFe>')
    client = SefazClient({"35": {"authorization": "https://sefaz.example.invalid/authorize"}},
                         session=Session(), timeout=5)
    result = client.authorize(signed, certificate_material("00000000000191"))
    assert (result.code, result.protocol, result.receipt) == ("100", "135260000000001", None)


def test_sync_rejections_and_inconsistent_authorization():
    def envelope(code, info=""):
        return f'<retEnviNFe xmlns="{NS}"><tpAmb>1</tpAmb><cStat>{code}</cStat>{info}</retEnviNFe>'.encode()

    info = (f'<protNFe><infProt><tpAmb>1</tpAmb><chNFe>{KEY}</chNFe>'
            '<cStat>539</cStat></infProt></protNFe>')
    assert parse_reply(envelope("452"), KEY, kind="authorization").code == "452"
    assert parse_reply(envelope("104", info), KEY, kind="authorization").code == "539"
    for lot, detail in [("452", info), ("104", info.replace("539", "100")),
                        ("104", info.replace("<tpAmb>1", "<tpAmb>2")),
                        ("104", info.replace(KEY, "41" + "0" * 42))]:
        with pytest.raises(SefazTransportError):
            parse_reply(envelope(lot, detail), KEY, kind="authorization")


def test_cancelled_query_does_not_authorize_from_original_protocol():
    payload = (f'<retConsSitNFe xmlns="{NS}"><tpAmb>1</tpAmb><cStat>101</cStat>'
               f'<protNFe><infProt><tpAmb>1</tpAmb><chNFe>{KEY}</chNFe>'
               '<cStat>100</cStat><nProt>135260000000001</nProt></infProt></protNFe></retConsSitNFe>')
    with pytest.raises(SefazTransportError):
        parse_reply(payload.encode(), KEY, kind="protocol")


def test_pr_requires_technical_contact_even_when_allowed():
    from app.services.nfe_sefaz import allowed_production_states, HomologationClient
    assert allowed_production_states(" SP,sc, PR ") == {"35", "42", "41"}
    assert allowed_production_states("") == set()
    with pytest.raises(ValueError):
        allowed_production_states("SP,*")
    for cls, env in [(SefazClient, "1"), (HomologationClient, "2")]:
        xml = (f'<NFe xmlns="{NS}"><infNFe Id="NFe41{"1"*42}"><ide><cUF>41</cUF><tpAmb>{env}</tpAmb>'
               '</ide><emit><enderEmit><UF>PR</UF></enderEmit></emit></infNFe></NFe>')
        with pytest.raises(ValueError, match="responsável técnico"):
            cls({"41": {"authorization": "https://example.invalid/"}}).authorize(xml, None)


@pytest.mark.parametrize("client_name,tp_amb", [("SefazClient", "1"), ("HomologationClient", "2")])
def test_service_status_is_read_only_and_checks_environment(client_name, tp_amb):
    class Session:
        def post(self, url, *, data, headers, **kwargs):
            assert url == "https://status.example.invalid/"
            assert "nfeStatusServicoNF" in headers["Content-Type"]
            root = etree.fromstring(data)
            msg = root.find(f".//{{{NS}}}consStatServ")
            assert [tag.text for tag in msg] == [tp_amb, "42", "STATUS"]
            assert root.find(f".//{{{NS}}}enviNFe") is None
            return SimpleNamespace(status_code=200, content=(
                f'<retConsStatServ xmlns="{NS}"><tpAmb>{tp_amb}</tpAmb><cStat>107</cStat>'
                '<xMotivo>Servico em Operacao</xMotivo></retConsStatServ>').encode())
    client = getattr(nfe_sefaz, client_name)({"42": {"status": "https://status.example.invalid/"}}, session=Session())
    assert client.service_status("42", certificate_material("00000000000191")).code == "107"
    with pytest.raises(SefazTransportError):
        parse_reply(f'<retConsStatServ xmlns="{NS}"><tpAmb>9</tpAmb><cStat>107</cStat></retConsStatServ>'.encode(),
                    "", kind="status", expected_environment=tp_amb)


@pytest.mark.parametrize("method,description,value,expected", [
    ("90", "", "0.00", None),
    ("99", "<xPag>Outros</xPag>", "20.00", None),
    ("90", "<xPag>Outros</xPag>", "0.00", "442"),
    ("01", "<xPag/>", "10.00", "442"),
    ("99", "", "10.00", "441"),
    ("90", "", "20.00", "0,00"),
])
def test_preflight_checks_each_payment_in_the_xml(method, description, value, expected):
    xml = (f'<NFe xmlns="{NS}"><infNFe><pag>'
           '<detPag><tPag>01</tPag><vPag>10.00</vPag></detPag>'
           f'<detPag><tPag>{method}</tPag>{description}<vPag>{value}</vPag></detPag>'
           '</pag></infNFe></NFe>')
    if expected:
        with pytest.raises(ValueError, match="Pagamento 2: .*" + expected):
            check_signed_payments(xml)
    else:
        check_signed_payments(xml)
