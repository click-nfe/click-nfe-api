import pytest
from types import SimpleNamespace

from app.services.nfe_sefaz import NS, SefazClient, SefazTransportError, parse_reply
from app.services.nfe_sefaz_issuance import SefazIssuanceService
from tests.helpers import certificate_material
from lxml import etree


KEY = "35" + "1" * 42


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
              '<cUF>35</cUF><tpAmb>1</tpAmb></ide></infNFe></NFe>')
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
