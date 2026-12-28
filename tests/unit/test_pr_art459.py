from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.services.import_process import ImportNfeService
from app.services.import_tax_calculator import ImportTaxCalculator


CONFIG = {
    "cfop": "3102", "icms_origin": "1", "icms_cst": "51",
    "icms_pr_art459": True, "icms_rate": "19.5", "icms_benefit_code": "PR830131",
    "icms_tax_treatment_confirmed": False,
}


def calculate(*amounts, **options):
    return ImportTaxCalculator().calculate(
        [{"cfop": "3102", "product_value": amount, "tax_classification_code": "000001"}
         for amount in amounts],
        configuration={**CONFIG, **options},
    )


def test_pr_grosses_up_each_tax_separately_and_blocks_pending_review():
    items, totals = calculate("1000")
    tax = items[0]["tax_payload"]["icms"]
    assert tax["base"] == totals["icms_base"] == "1242.24"
    assert tax["effective_base"] == totals["invoice_value"] == totals["rtc_invoice_value"] == "1063.83"
    assert tax["operation_value"] == "242.24"
    assert tax["deferred_value"] == "178.41"
    assert tax["value"] == totals["icms_value"] == "63.83"
    assert tax["deferment_rate"] == "73.6501"
    assert items[0]["tax_payload"]["ibs_cbs"]["base"] == "936.17"
    assert ImportNfeService._authorization_metadata(items)["blockers"][0]["code"] == "unconfirmed_pr_art459"
    reviewed, _ = calculate("1000", icms_tax_treatment_confirmed=True)
    assert ImportNfeService._authorization_metadata(reviewed)["ready"]


def test_grouped_rounding_is_stable_across_mixed_rules_and_recalculation():
    calculator = ImportTaxCalculator()
    items, totals = calculate("333.33", "333.33", "333.34")
    assert totals["icms_value"] == "63.83"
    separate = [calculate(value)[0][0] for value in ("333.33", "333.33", "333.34")]
    other = calculate("1000", icms_rate="12")[0][0]
    mixed = separate + [other, {"tax_payload": {"icms": {"cst": "00"}}}]
    for _ in range(2):
        calculator.allocate_pr_art459(mixed)
        assert separate == items
        assert other["tax_payload"]["icms"]["operation_value"] == "136.36"
        assert other["tax_payload"]["icms"]["value"] == "63.83"
        for item in mixed[:-1]:
            icms = item["tax_payload"]["icms"]
            op = Decimal(icms["operation_value"])
            diff = Decimal(icms["deferred_value"])
            assert op - diff == Decimal(icms["value"])
            assert abs(op * Decimal(icms["deferment_rate"]) / 100 - diff) < Decimal("0.01")


def test_legal_text_tracks_amount_once_even_without_automatic_summary():
    service = ImportNfeService.__new__(ImportNfeService)
    previous = None
    for value, expected in [("1000", "178,41"), ("2000", "356,81")]:
        items, totals = calculate(value)
        previous = service._build_import_additional_info(
            duimp={}, items=items, totals=totals, additional_costs={}, previous=previous,
            options={"automatic_summary": False, "legal_text": "Referência.",
                     "complementary": previous["complementary"] if previous else "Operador."},
        )
        assert previous["complementary"].startswith("Operador. Referência. ")
        assert previous["complementary"].count("art. 459") == 1
        assert "R$ " + expected in previous["complementary"]


def test_benefit_scope_and_conflicting_settings():
    rule = dict(issuer_state="PR", tax_regime="3", import_purpose="resale",
                import_modality="direct", ncm_scope_type="exact", effective_from=None,
                effective_until=None, configuration_json=CONFIG)
    validate = ImportNfeService._validate_import_tax_rule
    validate(SimpleNamespace(**rule))
    for change in ({"issuer_state": "SP"}, {"tax_regime": "2"}, {"import_purpose": "fixed_asset"},
                   {"import_modality": "by_order"}, {"ncm_scope_type": "all"}):
        with pytest.raises(ValueError):
            validate(SimpleNamespace(**{**rule, **change}))
    for change in ({"icms_cst": "90"}, {"icms_deferment_rate": "50"}, {"icms_rate": "6"},
                   {"icms_gross_up_rate": "6"}, {"icms_base_reduction_rate": "10"},
                   {"icms_benefit_code": "PR83013"}, {"icms_pr_art459": "false"},
                   {"icms_pr_art459": False}, {"icms_st_rate": "12"}):
        with pytest.raises(ValueError):
            calculate("1000", **change)


def test_cost_edit_uses_frozen_rule_and_allocation_weights():
    from copy import deepcopy

    service = ImportNfeService.__new__(ImportNfeService)
    service.tax_calculator = ImportTaxCalculator()
    sources = [
        {"cfop": "3102", "product_value": "500", "net_weight": str(weight)}
        for weight in (1, 3)
    ]
    items, totals = service.tax_calculator.calculate(
        sources, configuration=CONFIG, additional_costs={"afrmm": "40"}
    )
    rows = [
        SimpleNamespace(
            base=src, item_number=i, other_value=item["other_value"],
            import_payload={**item["import_payload"], "cost_allocation": item["cost_allocation"]},
            tax_payload=deepcopy(item["tax_payload"]),
            tax_rule_snapshot={"configuration_json": CONFIG},
            tax_rule=SimpleNamespace(configuration_json={**CONFIG, "icms_tax_treatment_confirmed": True}),
        )
        for i, (src, item) in enumerate(zip(sources, items))
    ]

    def serialize(row):
        return {
            "cfop": "3102", "product_value": row.base["product_value"],
            "other_value": row.other_value, "tax_payload": row.tax_payload,
            "import_payload": row.import_payload, "cost_allocation": row.import_payload["cost_allocation"],
            "item_number": row.item_number,
        }

    service._item_to_payload = serialize
    payload = {}
    for cost in ("80", "40"):
        service._recalculate_draft_rows(rows, fiscal_payload=payload, additional_costs={"afrmm": cost})
        assert rows[0].other_value == Decimal(cost) / 4
    assert payload["totals"] == totals
    assert not service._authorization_metadata(payload["items"])["ready"]
    for item, row in zip(items, rows):
        assert item["tax_payload"]["icms"] == row.tax_payload["icms"]
