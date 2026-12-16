import base64
import json

import pytest
from flask import Flask
from lxml import etree

from app.services.nfe_sefaz import NS, SefazConfigurationError, check_technical_contact
from app.services.nfe_technical_contact import TechnicalContactError, fields
from app.services.nfe_xml_builder import NfeXmlBuilder
from app.services.nfe_xml_signer import NfeXmlSigner, NfeXmlSignatureError
from app.services.nfe_xsd_validator import NfeXsdValidator
from tests.helpers import certificate_material
from tests.unit.test_nfe_xml_builder import payload

# Vetor público do SAC da Receita/PR, pergunta 2557. Não é uma credencial.
TOKEN = "G8063VRTNDMO886SFNK5LDUDEI24XJ22YIPO"
CONTACT = dict(cnpj="11222333000181", contato="Suporte – Fiscal", email="teste@example.org", fone="4130000000")
KEY = "41260700000000000191550010000144221763362375"


@pytest.fixture()
def app():
    service = Flask(__name__)
    service.config.update(APP_ENV="production",
                          NFE_RESP_TEC_JSON=json.dumps(dict(CONTACT, id_csrt="01", csrt=TOKEN)))
    with service.app_context():
        yield service


def test_pr_official_hash_and_signed_identity(app):
    digest = fields("41", "41180678393592000146558900000006041028190697")["hashCSRT"]
    assert base64.b64decode(digest, validate=True).hex() == "696bfa2de10ce17eaee3ea8123639867c82b8a0c"
    data = payload()
    xml = NfeXmlBuilder().build(data, access_key=KEY)
    assert TOKEN not in xml and "Suporte - Fiscal" in xml
    assert NfeXsdValidator().validate(xml, allow_unsigned=True).is_valid
    cnpj = data["issuer"]["cnpj"]
    signed = NfeXmlSigner().sign(xml, material=certificate_material(cnpj), expected_cnpj=cnpj).signed_xml
    assert NfeXsdValidator().validate(signed, allow_unsigned=False).is_valid
    check_technical_contact(signed, "41", KEY)
    with pytest.raises(SefazConfigurationError, match="CSRT"):
        check_technical_contact(signed, "41", KEY[:-1] + "0")
    assert TOKEN not in signed and TOKEN not in NfeXmlBuilder().build_unnumbered(data)


@pytest.mark.parametrize("state", ["13", "17", "26", "42", "50"])
def test_other_required_states_never_include_pr_token_or_hash(app, state):
    data = fields(state, state + "1" * 42)
    assert set(data) == {"CNPJ", "xContato", "email", "fone"}
    assert data["CNPJ"] == CONTACT["cnpj"]
    assert fields("35", None) == {}


def test_legacy_xml_requires_regeneration_before_signing(app):
    data = payload()
    root = etree.fromstring(NfeXmlBuilder().build(data, access_key=KEY).encode())
    group = root.find(f".//{{{NS}}}infRespTec")
    group.getparent().remove(group)
    old = etree.tostring(root, encoding="unicode")
    cnpj = data["issuer"]["cnpj"]
    with pytest.raises(NfeXmlSignatureError, match="responsável técnico"):
        NfeXmlSigner().sign(old, material=certificate_material(cnpj), expected_cnpj=cnpj)


@pytest.mark.parametrize("raw", ["", "not-json", "[]", json.dumps(CONTACT),
                                 json.dumps(dict(CONTACT, id_csrt="1", csrt=TOKEN))])
def test_missing_or_bad_config_blocks_pr_but_not_other_states(app, raw):
    app.config["NFE_RESP_TEC_JSON"] = raw
    with pytest.raises(TechnicalContactError) as caught:
        NfeXmlBuilder().build(payload(), access_key=KEY)
    assert TOKEN not in str(caught.value)
    assert not fields("35", None)
    assert "infRespTec" not in NfeXmlBuilder().build_unnumbered(payload())
