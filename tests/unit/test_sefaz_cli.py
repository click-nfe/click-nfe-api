from types import SimpleNamespace
from uuid import uuid4

from flask import Flask
from lxml import etree

from app import sefaz_cli as pilot
from app.services.nfe_sefaz import NS, SOAP, SefazClient, signed_identity, SefazConfigurationError
from app.services.nfe_xml_signer import NfeXmlSigner
from app.services.nfe_xml_builder import NfeXmlBuilder
from tests.helpers import certificate_material
from tests.unit.test_nfe_xml_builder import payload
import pytest


@pytest.mark.parametrize("uf,cuf,host", [("SP", "35", "homologacao.nfe.fazenda.sp.gov.br"),
                                        ("SC", "42", "nfe-homologacao.svrs.rs.gov.br"),
                                        ("PR", "41", "homologacao.nfe.sefa.pr.gov.br")])
def test_pilot_round_trip_and_guards(tmp_path, monkeypatch, uf, cuf, host):
    data = payload()
    data["issuer"]["address"].update(state=uf, city_code={"SP": "3550308", "SC": "4208203", "PR": "4106902"}[uf])
    data["document"]["state_code"] = cuf
    original = NfeXmlBuilder().build(data, access_key=cuf + "1" * 42)
    source, out = tmp_path / "origem.xml", tmp_path / "teste.xml"
    source.write_text(original, encoding="utf-8")
    app = Flask(__name__)
    app.config.update(NFE_SEFAZ_TIMEOUT_SECONDS=2, NFE_RESP_TEC_JSON=(
        '{"cnpj":"11222333000181","contato":"Teste","email":"dev@example.org","fone":"4130000000",'
        '"id_csrt":"01","csrt":"G8063VRTNDMO886SFNK5LDUDEI24XJ22YIPO"}'
    ))
    app.cli.add_command(pilot.cli)
    cli = app.test_cli_runner()
    scope = ["--org", str(uuid4()), "--cliente", str(uuid4())]
    material = certificate_material(data["issuer"]["cnpj"])
    monkeypatch.setattr(pilot, "_credential", lambda org, client: (data["issuer"]["cnpj"], material))

    def run(command, *args):
        return cli.invoke(args=["sefaz", command, *scope, *map(str, args)])

    assert run("preparar", source, out, "--serie", "1", "--numero", "14422").exit_code != 0
    prepared = run("preparar", source, out, "--serie", "2", "--numero", "3")
    assert prepared.exit_code == 0, (prepared.output, prepared.exception)
    signed = out.read_text(encoding="utf-8")
    key, state, environment = signed_identity(signed, expected_environment="2")
    assert source.read_text(encoding="utf-8") == original
    if uf == "PR":
        import base64
        import hashlib
        token = "G8063VRTNDMO886SFNK5LDUDEI24XJ22YIPO"
        expected = base64.b64encode(hashlib.sha1((token + key).encode()).digest()).decode()
        assert expected in signed and token not in signed
    assert (state, environment, key[22:34]) == (cuf, "2", "002000000003")
    assert etree.fromstring(signed.encode()).findtext(f".//{{{NS}}}dest/{{{NS}}}xNome") == pilot.HOM_NAME
    with pytest.raises(SefazConfigurationError):
        SefazClient({}).authorize(signed, material)

    from app.services.nfe_sefaz import HomologationClient
    # Catalog routes are checked independently by the migration integration tests.
    monkeypatch.setattr(HomologationClient, "from_config", lambda config: HomologationClient(
        {cuf: {"authorization": f"https://{host}/ws/nfeautorizacao4.asmx",
               "protocol": f"https://{host}/ws/nfeconsultaprotocolo4.asmx"}}))
    calls = []
    def post(session, url, *, data, **kwargs):
        assert url.startswith(f"https://{host}/ws/")
        assert key.encode() in data
        if not calls:
            assert url.endswith("/nfeautorizacao4.asmx") and b"<indSinc>1</indSinc>" in data
            envelope = etree.fromstring(data)
            assert envelope.tag == f"{{{SOAP}}}Envelope"
            nfe = envelope.find(
                f"./{{{SOAP}}}Body/{{{NS}/wsdl/NFeAutorizacao4}}nfeDadosMsg/"
                f"{{{NS}}}enviNFe/{{{NS}}}NFe"
            )
            assert nfe is not None and nfe.nsmap == {None: NS}
            NfeXmlSigner().verify(
                etree.tostring(nfe, encoding="unicode"), expected_cnpj="00000000000191",
            )
            tag, code = "retEnviNFe", "104"
        else:
            assert url.endswith("/nfeconsultaprotocolo4.asmx") and b"<tpAmb>2</tpAmb>" in data
            tag, code = "retConsSitNFe", "100"
        calls.append(url)
        body = (f'<{tag} xmlns="{NS}"><tpAmb>2</tpAmb><cStat>{code}</cStat><protNFe><infProt>'
                f'<tpAmb>2</tpAmb><chNFe>{key}</chNFe><cStat>100</cStat>'
                f'<nProt>135260000000001</nProt></infProt></protNFe></{tag}>')
        return SimpleNamespace(status_code=200, content=body.encode())
    monkeypatch.setattr("requests.sessions.Session.post", post)
    assert run("enviar", out).exit_code != 0 and not calls
    app.config["NFE_SEFAZ_HOMOLOGATION_ENABLED"] = True
    assert run("enviar", source).exit_code != 0 and not calls
    sent = run("enviar", out)
    assert sent.exit_code == 0 and "135260000000001" in sent.output, sent.output
    assert run("enviar", out).exit_code != 0 and len(calls) == 1
    assert run("consultar", out).exit_code == 0 and len(calls) == 2
