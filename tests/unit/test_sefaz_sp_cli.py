from types import SimpleNamespace
from uuid import uuid4

from flask import Flask
from lxml import etree

from app import sefaz_sp_cli as pilot
from app.services.nfe_sefaz import NS, SefazClient, signed_identity, SefazConfigurationError
from app.services.nfe_xml_builder import NfeXmlBuilder
from tests.helpers import certificate_material
from tests.unit.test_nfe_xml_builder import payload
import pytest


def test_sp_pilot_round_trip_and_guards(tmp_path, monkeypatch):
    data = payload()
    data["issuer"]["address"].update(state="SP", city_code="3550308", city_name="São Paulo")
    data["document"]["state_code"] = "35"
    original = NfeXmlBuilder().build(data, access_key="35" + "1" * 42)
    source, out = tmp_path / "origem.xml", tmp_path / "teste.xml"
    source.write_text(original, encoding="utf-8")
    app = Flask(__name__)
    app.config.update(NFE_SEFAZ_TIMEOUT_SECONDS=2)
    app.cli.add_command(pilot.cli)
    cli = app.test_cli_runner()
    scope = ["--org", str(uuid4()), "--cliente", str(uuid4())]
    material = certificate_material(data["issuer"]["cnpj"])
    monkeypatch.setattr(pilot, "_credential", lambda org, client: (data["issuer"]["cnpj"], material))

    def run(command, *args):
        return cli.invoke(args=["sefaz-sp-teste", command, *scope, *map(str, args)])

    assert run("preparar", source, out, "--serie", "1", "--numero", "14422").exit_code != 0
    prepared = run("preparar", source, out, "--serie", "2", "--numero", "3")
    assert prepared.exit_code == 0, (prepared.output, prepared.exception)
    signed = out.read_text(encoding="utf-8")
    key, state, environment = signed_identity(signed, expected_environment="2")
    assert source.read_text(encoding="utf-8") == original
    assert (state, environment, key[22:34]) == ("35", "2", "002000000003")
    assert etree.fromstring(signed.encode()).findtext(f".//{{{NS}}}dest/{{{NS}}}xNome") == pilot.HOM_NAME
    with pytest.raises(SefazConfigurationError):
        SefazClient({}).authorize(signed, material)

    calls = []
    def post(session, url, *, data, **kwargs):
        assert url.startswith("https://homologacao.nfe.fazenda.sp.gov.br/ws/")
        assert key.encode() in data
        if not calls:
            assert url.endswith("/nfeautorizacao4.asmx") and b"<indSinc>1</indSinc>" in data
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
    app.config["NFE_SEFAZ_SP_HOMOLOGATION_ENABLED"] = True
    assert run("enviar", source).exit_code != 0 and not calls
    sent = run("enviar", out)
    assert sent.exit_code == 0 and "135260000000001" in sent.output, sent.output
    assert run("enviar", out).exit_code != 0 and len(calls) == 1
    assert run("consultar", out).exit_code == 0 and len(calls) == 2
