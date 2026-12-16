from types import SimpleNamespace
from xml.etree import ElementTree as ET

import pytest
from marshmallow import ValidationError

from app.schemas.nfe_automation import ClientImportTaxRuleSchema
from app.services.import_process import ImportNfeService
from app.services.import_tax_calculator import ImportTaxCalculator
from app.services.nfe_sefaz import SefazConfigurationError, check_signed_icms
from app.services.nfe_xml_builder import NfeXmlBuilder, NfeXmlBuildError
from app.services.nfe_xsd_validator import NfeXsdValidator
from app.services.simplified_issuance import normalize_config
from tests.unit.test_nfe_xml_builder import payload


def calculate(config):
    return ImportTaxCalculator().calculate(
        [{"product_value": "100.00", "import_payload": {}, "tax_payload": {}}],
        configuration={"icms_origin": "1", **config},
    )


def build(items):
    data = payload()
    data["issuer"]["tax_regime"] = "1"
    data["items"][0]["tax_payload"]["icms"] = items[0]["tax_payload"]["icms"]
    xml = NfeXmlBuilder().build(data, access_key="41260700000000000191550010000144221763362375")
    assert NfeXsdValidator().validate(xml, allow_unsigned=True).is_valid
    check_signed_icms(xml)
    return xml


def test_artificial_import_and_recalculation_keep_explicit_treatment():
    items, totals = calculate({"icms_csosn": "900", "icms_rate": "19.50"})
    assert (totals["icms_base"], totals["icms_value"]) == ("124.22", "24.22")
    assert not ImportNfeService._authorization_metadata(items)["ready"]
    config = ImportNfeService._tax_configuration_from_item(SimpleNamespace(**items[0]))
    assert config["icms_csosn"] == "900" and "icms_cst" not in config
    config["icms_tax_treatment_confirmed"] = True
    confirmed, recalculated = calculate(config)
    assert ImportNfeService._authorization_metadata(confirmed)["ready"]
    assert recalculated["icms_value"] == totals["icms_value"]
    xml = build(confirmed)
    assert "<vBC>124.22</vBC>" in xml and "<vICMS>24.22</vICMS>" in xml
    assert "<pRedBC>" not in xml


def test_reduced_base_order_and_amounts():
    items, totals = calculate({
        "icms_csosn": "900", "icms_rate": "20", "icms_base_reduction_rate": "50",
    })
    assert (totals["icms_base"], totals["icms_value"]) == ("55.56", "11.11")
    xml = build(items)
    sn = ET.fromstring(xml).find(".//{*}ICMSSN900")
    assert [el.tag.split("}")[1] for el in sn] == [
        "orig", "CSOSN", "modBC", "vBC", "pRedBC", "pICMS", "vICMS",
    ]


@pytest.mark.parametrize("code", ["102", "103", "300", "400"])
def test_no_own_icms(code):
    items, totals = calculate({"icms_csosn": code})
    assert totals["icms_value"] == totals["icms_base"] == "0.00"
    assert f"<ICMSSN102><orig>1</orig><CSOSN>{code}</CSOSN></ICMSSN102>" in build(items)


@pytest.mark.parametrize("crt,config", [
    ("1", {}), ("1", {"icms_cst": "90"}),
    ("1", {"icms_csosn": "900", "icms_cst": "90", "icms_rate": "12"}),
    ("1", {"icms_csosn": "900"}), ("1", {"icms_csosn": "201"}),
    ("1", {"icms_csosn": "900", "icms_rate": "12", "icms_st_rate": "18"}),
    ("1", {"icms_csosn": "102", "icms_rate": "12"}),
    ("3", {"icms_csosn": "102"}), ("2", {"icms_csosn": "102"}),
])
def test_reject_incompatible_rule(crt, config):
    with pytest.raises(ValidationError, match="CSOSN"):
        ClientImportTaxRuleSchema().load({
            "name": "Teste", "issuer_state": "PR", "import_purpose": "resale", "tax_regime": crt,
            "configuration_json": {"cfop": "3102", "icms_origin": "1", **config},
        })


def test_simplified_template_preserves_csosn_as_distinct_code():
    taxes = {"icms_csosn": "900", "icms_rate": "12", "icms_tax_treatment_confirmed": True}
    item = {"ncm": "87087090", "reference": "P1", "tax_configuration": taxes}
    result = normalize_config({"items": [item]})
    assert result["items"][0]["tax_configuration"] == taxes
    with pytest.raises(ValueError, match="CSOSN"):
        normalize_config({"items": [{**item, "tax_configuration": {**taxes, "icms_cst": "90"}}]})


def test_block_legacy_cst_before_build_and_before_network():
    data = payload()
    xml = NfeXmlBuilder().build(data, access_key="41260700000000000191550010000144221763362375")
    data["issuer"]["tax_regime"] = "1"
    with pytest.raises(NfeXmlBuildError, match="CSOSN"):
        NfeXmlBuilder().build(data, access_key="41260700000000000191550010000144221763362375")
    with pytest.raises(SefazConfigurationError, match="CSOSN"):
        check_signed_icms(xml.replace("<CRT>3</CRT>", "<CRT>1</CRT>"))
