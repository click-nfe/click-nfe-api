from decimal import Decimal
from types import SimpleNamespace
from xml.etree import ElementTree as ET

import pytest
from marshmallow import ValidationError

from app.schemas.nfe_automation import ClientImportTaxRuleSchema
from app.services.import_allocation import reconcile_thc
from app.services.import_process import ImportNfeService
from app.services.import_tax_calculator import ImportTaxCalculator
from app.services.nfe_xml_builder import NfeXmlBuilder


def rule(**changes):
    return {
        "name": "Ativo PR", "issuer_state": "PR", "import_purpose": "fixed_asset",
        "tax_regime": "3", "import_modality": "direct", "ncm_scope_type": "exact",
        "ncm_patterns": ["84212300"],
        "configuration_json": {
            "icms_origin": "1", "cfop": "3551", "icms_cst": "90", "icms_rate": "0.00",
            "icms_gross_up_rate": "12", "icms_tax_treatment_confirmed": True, **changes,
        },
    }


def test_cst90_keeps_base_in_xml_even_with_no_highlight():
    payload = ClientImportTaxRuleSchema().load(rule())
    ImportNfeService._validate_import_tax_rule(SimpleNamespace(**payload))
    items, totals = ImportTaxCalculator().calculate(
        [{"product_value": "85"}], configuration=payload["configuration_json"],
        additional_costs={"thc": "3"},
    )
    assert totals["invoice_value"] == "88.00"
    assert totals["icms_base"] == "100.00"
    detail = ET.Element("det")
    taxes = items[0]["tax_payload"]
    assert taxes["icms"]["tax_treatment_confirmed"] is True
    NfeXmlBuilder()._build_taxes(detail, taxes, crt="3")
    group = detail.find(".//{*}ICMS90")
    assert Decimal(group.findtext("{*}vBC")) == 100
    assert Decimal(group.findtext("{*}pICMS")) == Decimal(group.findtext("{*}vICMS")) == 0


@pytest.mark.parametrize("change", [
    {"icms_tax_treatment_confirmed": False}, {"icms_tax_treatment_confirmed": 1},
    {"icms_rate": ""}, {"icms_rate": None}, {"icms_cst": "00"},
    {"icms_gross_up_rate": None}, {"icms_gross_up_rate": "0"},
    {"icms_gross_up_rate": "100"}, {"icms_gross_up_rate": "0.00001"},
    {"icms_st_rate": "18"}, {"icms_deferment_rate": "20"},
])
def test_no_implicit_or_unconfirmed_zero(change):
    payload = rule(**change)
    with pytest.raises(ValidationError):
        ClientImportTaxRuleSchema().load(payload)
    with pytest.raises(ValueError):
        ImportTaxCalculator().calculate([{"product_value": "88"}], configuration=payload["configuration_json"])


@pytest.mark.parametrize("change", [
    {"issuer_state": "SP"}, {"tax_regime": "2"}, {"import_modality": "by_order"},
    {"ncm_scope_type": "all"},
])
def test_zero_rule_requires_narrow_scope(change):
    payload = ClientImportTaxRuleSchema().load(rule())
    with pytest.raises(ValueError):
        ImportNfeService._validate_import_tax_rule(SimpleNamespace(**{**payload, **change}))


def test_reconcile_by_item_preserves_components_and_rejects_bad_totals():
    items = [{"number": "2"}, {"number": "1"}]
    allocations = {"afrmm": [Decimal(1), Decimal(3)], "thc": [Decimal(4), Decimal(2)]}
    assert reconcile_thc(items, allocations, {"1": "6.12", "2": "3.88"}) == [
        Decimal("2.88"), Decimal("3.12")]
    for bad in ({"1": "6.12"}, {"1": "6.13", "2": "3.88"}, {"1": "2.99", "2": "7.01"}):
        with pytest.raises(ValueError):
            reconcile_thc(items, allocations, bad)
