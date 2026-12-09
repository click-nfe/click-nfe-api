from copy import deepcopy
from xml.etree import ElementTree as ET

import pytest

from app.services.duimp_normalizer import DuimpNormalizer
from app.services.import_process import ImportNfeService
from app.services.import_tax_calculator import ImportTaxCalculationError, ImportTaxCalculator
from app.services.nfe_xml_builder import NfeXmlBuilder
from app.services.nfe_xsd_validator import NfeXsdValidator
from app.services.portal_item_fiscal import without_embedded_additions
from tests.unit.test_duimp_normalizer import portal_payload
from tests.unit.test_nfe_xml_builder import NS, payload


def source_declaration():
    source = portal_payload()
    original = source["itens"][0]
    original.pop("cClassTrib")
    sale = original["condicaoVenda"]
    sale.update(incoterm={"codigo": "CFR"}, valorBRL=980,
                acrescimosDeducoes=[{"tipo": "ACRESCIMO", "valorBRL": 10}])
    original["tributos"]["mercadoria"]["valorLocalEmbarqueBRL"] = 900
    for name, rate, value in [("CBS", "0.9", "8.10"), ("IBS_ESTADUAL", "0.1", "0.90"),
                              ("IBS_MUNICIPAL", "0", "0")]:
        original["tributos"]["tributosCalculados"].append({
            "tipo": name, "valoresBRL": {"devido": value},
            "memoriaCalculo": {
                "baseCalculoBRL": "900.003", "valorAliquota": rate, "tipoAliquota": "AD_VALOREM",
                "fundamentosAplicados": [{"tipoUso": "N", "cst": "000", "cclassTrib": "000001"}],
            },
        })
    source["itens"] = [deepcopy(original) for _ in range(3)]
    source["dadosGerais"]["quantidadeItens"] = 3
    for i, row in enumerate(source["itens"], 1):
        row["identificacao"]["numeroItem"] = i
    return source


@pytest.mark.parametrize("old_capture", [False, True])
def test_from_capture_to_numbered_xml_without_double_counting(old_capture):
    source = source_declaration()
    unchanged = deepcopy(source)
    norm = DuimpNormalizer().normalize(source)
    for item in norm["items"]:
        assert item["other_value"] == "0.00"
        assert item["tax_classification_code"] == "000001"
        if old_capture:
            item["other_value"] = "10.00"
            item.pop("import_payload")
            item["tax_classification_code"] = None
    service = ImportNfeService(None)
    mapped = service.map_duimp_items_to_nfe_items(duimp=norm, import_purpose="resale")
    items, _ = service.tax_calculator.calculate(
        mapped, configuration={"icms_rate": "2.6", "icms_gross_up_rate": "4"},
        additional_costs={"siscomex_fee": "25.00", "afrmm": "5.00", "other": "1.00"},
    )
    assert all(i["import_payload"]["sale_additions_in_customs_value"] == "10" for i in items)
    data = payload()
    data["items"] = service._include_international_costs_in_product(items)
    data["totals"] = service.calculate_nfe_totals(data["items"])
    xml = NfeXmlBuilder().build(data, access_key="41260700000000000191550010000144221763362375")
    result = NfeXsdValidator().validate(xml, allow_unsigned=True)
    assert result.is_valid, result.errors
    root = ET.fromstring(xml)
    assert source == unchanged
    for tag, expected in {"vProd": "3000.00", "vOutro": "31.00", "vBCIBSCBS": "2700.00",
                          "vIBS": "2.70", "vCBS": "24.30"}.items():
        assert root.findtext(f".//nfe:total//nfe:{tag}", namespaces=NS) == expected
    groups = root.findall(".//nfe:det/nfe:imposto/nfe:IBSCBS", NS)
    assert len(groups) == 3
    for g in groups:
        assert g.findtext("nfe:cClassTrib", namespaces=NS) == "000001"
        assert g.findtext(".//nfe:vIBSMun", namespaces=NS) == "0.00"


@pytest.mark.parametrize("term,price", [("CFR",980), ("CIF",990), ("FOB",890)])
def test_only_remove_adjustment_if_sale_and_presented_amounts_both_reconcile(term, price):
    raw = source_declaration()["itens"][0]
    raw["condicaoVenda"].update(incoterm={"codigo": term}, valorBRL=price)
    item = {"raw_source_payload": raw, "product_value": 1000, "other_value": "10"}
    assert without_embedded_additions(item)["other_value"] == "0.00"  # CIF presentation
    for change in [{"other_value": 8}, {"product_value": 990}]:
        changed = {**item, **change}
        assert without_embedded_additions(changed) == changed
    raw["condicaoVenda"]["valorBRL"] = price + 10
    assert without_embedded_additions(item) == item
    raw["condicaoVenda"]["valorBRL"] = price
    del raw["tributos"]["mercadoria"]["valorLocalEmbarqueBRL"]
    assert without_embedded_additions(item) == item


@pytest.mark.parametrize("case", ["missing_city", "duplicate", "conflict", "rate", "special", "amount", "no_value"])
def test_inconsistent_or_special_rtc_is_reported_per_item(case):
    raw = source_declaration()["itens"][0]
    rows = raw["tributos"]["tributosCalculados"]
    config = {"icms_rate": "4"}
    if case == "missing_city":
        rows.pop()
    elif case == "duplicate":
        rows.append(rows[-1])
    elif case == "conflict":
        config["tax_classification_code"] = "000002"
    elif case == "rate":
        config["cbs_rate"] = "0"
    elif case == "special":
        rows[-1]["memoriaCalculo"]["fundamentosAplicados"][0]["cst"] = "200"
    elif case == "amount":
        rows[-1]["valoresBRL"]["devido"] = "5"
    else:
        rows[-1]["valoresBRL"]["devido"] = None
    with pytest.raises(ImportTaxCalculationError, match="Item 1 da DUIMP.*IBS/CBS"):
        ImportTaxCalculator().calculate([{"raw_source_payload": raw, "product_value": "1000"}],
                                        configuration=config)


def test_zero_base_still_emits_totals_for_an_informed_group():
    data = payload()
    data["totals"].update(ibs_cbs_base="0", cbs_value="0", ibs_uf_value="0", ibs_value="0")
    group = data["items"][0]["tax_payload"]["ibs_cbs"]
    group.update(base="0", ibs_uf_value="0", ibs_value="0", cbs_value="0")
    xml = ET.fromstring(NfeXmlBuilder().build_unnumbered(data))
    assert xml.findtext(".//nfe:IBSCBSTot/nfe:vBCIBSCBS", namespaces=NS) == "0.00"
