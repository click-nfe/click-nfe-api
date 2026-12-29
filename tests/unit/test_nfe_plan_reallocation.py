from decimal import Decimal
from types import SimpleNamespace as Record

import pytest

from app.services.import_process import ImportNfeService
from app.services.import_tax_calculator import ImportTaxCalculator


def _service():
    service = ImportNfeService.__new__(ImportNfeService)
    service.tax_calculator = ImportTaxCalculator()
    return service


def _planned(number, weight, afrmm, siscomex):
    return Record(
        duimp_item_number=number, customs_value=Decimal("100"),
        raw_source_payload={"net_weight": weight, "customs_value": "100"},
        allocated_shared_costs={"afrmm": afrmm, "siscomex_fee": siscomex},
    )


def test_cst90_resave_recovers_original_shares_by_duimp_item():
    service = _service()
    rule = {"icms_cst": "90", "icms_rate": "6", "icms_gross_up_rate": "6", "icms_origin": "1"}
    plan = Record(items=[_planned("11", "3", "30.00", "0.01"), _planned("5", "1", "10.00", "0.00")])
    # An earlier edit lost the weights and distributed AFRMM by value.
    rows = [
        Record(item_number=i, duimp_item_number=number, other_value=Decimal("20") + fee,
               import_payload={"cost_allocation": {"afrmm": "20", "siscomex_fee": str(fee)}},
               tax_payload={}, tax_rule_snapshot={}, tax_rule=Record(configuration_json=rule))
        for i, (number, fee) in enumerate([("5", Decimal("0.01")), ("11", Decimal("0"))], 1)
    ]
    service._item_to_payload = lambda row: {
        "item_number": row.item_number, "duimp_item_number": row.duimp_item_number,
        "cfop": "3102", "product_value": "94", "other_value": row.other_value,
        "tax_payload": row.tax_payload, "import_payload": row.import_payload,
        "cost_allocation": row.import_payload["cost_allocation"],
    }
    payload = {}
    for _ in range(2):
        service._recalculate_draft_rows(
            rows, fiscal_payload=payload, planned_document=plan,
            additional_costs={"afrmm": "40", "siscomex_fee": "0.01"},
        )
        assert [r.other_value for r in rows] == [Decimal("10"), Decimal("30.01")]
        assert [r.import_payload["afrmm_value"] for r in rows] == ["10.00", "30.00"]
        assert rows[0].tax_payload["icms"]["base"] == "110.64"
        assert payload["totals"]["other_value"] == "40.01"


def test_only_edited_expenses_use_original_weights_not_edited_product_prices():
    plan = Record(items=[_planned("1", "1", "10", "0"), _planned("2", "3", "30", "0.01")])
    items = [{"duimp_item_number": "1", "product_value": "300"},
             {"duimp_item_number": "2", "product_value": "100"}]
    amounts = {"afrmm": Decimal("80"), "tum": Decimal("4"),
               "siscomex_fee": Decimal("0.01"), "thc": Decimal("10")}
    assert _service()._draft_cost_allocations(items, amounts, plan) == {
        "afrmm": [20, 60], "tum": [1, 3], "siscomex_fee": [0, Decimal("0.01")], "thc": [5, 5],
    }


def test_ambiguous_or_missing_item_cannot_use_another_items_share():
    plan = Record(items=[_planned("1", "1", "10", "0"), _planned("2", "3", "30", "0")])
    with pytest.raises(ValueError, match="plano"):
        _service()._draft_cost_allocations([{"duimp_item_number": "1"}] * 2, {"afrmm": Decimal("40")}, plan)
