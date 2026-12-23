from copy import deepcopy
from decimal import Decimal
from xml.etree import ElementTree as ET

import pytest
from marshmallow import ValidationError

from app.schemas.import_process import CreateNfeDocumentPlanSchema
from app.services.import_allocation import prepare_import_items
from app.services.import_process import ImportNfeService
from app.services.import_tax_calculator import ImportTaxCalculator
from app.services.nfe_xml_builder import NfeXmlBuilder
from tests.unit.test_nfe_xml_builder import NS, payload


def test_adjust_before_splitting_without_overwriting_the_declaration():
    rows = [{"number": str(i), "freight_value": "5.00", "insurance_value": "0.006",
             "product_value": "3.337", "quantity": "2", "taxable_quantity": "1"}
            for i in range(23, 0, -1)]
    original = deepcopy(rows)
    result = prepare_import_items(rows, {"freight": "114.92"})
    assert [row["number"] for row in result] == [str(i) for i in range(1, 24)]
    assert rows == original
    assert [row["freight_value"] for row in result] == ["4.99"] * 8 + ["5.00"] * 15
    assert sum(Decimal(row["insurance_value"]) for row in result) == Decimal(".14")
    assert sum(Decimal(row["product_value"]) for row in result) == Decimal("76.75")
    assert all(Decimal(row["unit_value"]) * 2 == Decimal(row["product_value"]) for row in result)
    assert prepare_import_items(result[:10]) == result[:10]


def test_reconcile_only_nonzero_shares_and_use_largest_residuals():
    rows = [{"number": str(i), "freight_value": value}
            for i, value in enumerate(["0", "2.001", "1.004", "1.003"], 1)]
    assert [row["freight_value"] for row in prepare_import_items(rows)] == ["0", "2.00", "1.01", "1.00"]
    with pytest.raises(ValueError, match="centavo"):
        prepare_import_items(rows, {"freight": "4.04"})
    with pytest.raises(ValueError, match="centavo"):
        prepare_import_items(rows, {"insurance": "0.01"})


@pytest.mark.parametrize("totals", [{"freight": "-1"}, {"insurance": "1.001"}, {"other": "1"}])
def test_reject_unsupported_totals(totals):
    with pytest.raises(ValidationError):
        CreateNfeDocumentPlanSchema().load({"international_totals": totals})


@pytest.mark.parametrize("cif", [True, False])
def test_import_xml_recomputes_rtc_even_from_stale_totals(cif):
    data = payload()
    first = data["items"][0]
    first.update(freight_value="10.01", insurance_value="1.00", discount_value="0.50")
    first["tax_payload"]["rtc_invoice_value"] = "0.01"
    second = deepcopy(first)
    second["item_number"] = 2
    second["tax_payload"].pop("ibs_cbs")
    second["tax_payload"]["icms"]["st_value"] = "4.00"
    data["items"].append(second)
    if cif:
        ImportNfeService(None)._include_international_costs_in_product(data["items"])
    totals = ImportTaxCalculator().calculate_totals(data["items"])
    assert totals["invoice_value"] == totals["rtc_invoice_value"] == "19398.00"
    data["totals"] = {**totals, "rtc_invoice_value": "0.02"}
    root = ET.fromstring(NfeXmlBuilder().build_unnumbered(data))
    assert [e.text for e in root.findall(".//nfe:det/nfe:vItem", NS)] == ["9697.00", "9701.00"]
    assert root.findtext(".//nfe:total/nfe:vNFTot", namespaces=NS) == "19398.00"


def test_map_child_draft_in_numeric_order_preserving_duimp_references():
    declaration = {
        "number": "26BR0000000000-1", "raw": {"provider": "portal_unico"},
        "items": [
            {"number": number, "catalog_product_id": "REF-" + number, "description": "Produto",
             "commercial_unit": "PC", "taxable_unit": "PC", "quantity": "1",
             "taxable_quantity": "1", "taxable_unit_value": "10", "product_value": "10",
             "ncm": "87087090", "manufacturer_code": "FAB", "exporter_code": "EXP"}
            for number in ("1", "10", "11", "2", "7")
        ],
    }
    service = ImportNfeService(None)
    data = payload()
    data["items"] = service.map_duimp_items_to_nfe_items(duimp=declaration, import_purpose="resale")
    for item in data["items"]:
        item["tax_payload"] = payload()["items"][0]["tax_payload"]
    root = ET.fromstring(service.xml_builder.build_unnumbered(data))
    assert [(det.get("nItem"), det.findtext(".//nfe:nSeqAdic", namespaces=NS),
             det.findtext(".//nfe:cProd", namespaces=NS))
            for det in root.findall(".//nfe:det", NS)] == [
        ("1", "1", "REF-1"), ("2", "2", "REF-2"), ("3", "7", "REF-7"),
        ("4", "10", "REF-10"), ("5", "11", "REF-11"),
    ]
