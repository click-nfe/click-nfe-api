from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace as Record

import pytest

from app.services import pr_draft_reconciliation as reconciliation


@pytest.fixture
def example():
    payload = {
        "duimp": {"number": "26BR0000999999-1"},
        "document": {"include_international_costs_in_product": True},
        "issuer": {"tax_regime": "3", "address": {"state": "PR"}},
        "additional_costs": {"thc": "0.50"},
    }
    # 101,98 x 19,5% = 19,8861: a referência admite o centavo inferior,
    # mas a alíquota não pode ser alterada para forçar o total.
    row = Record(
        duimp_item_number="7", cfop="3551", ncm="84249090", product_value=Decimal("81.59"),
        commercial_quantity=7, taxable_quantity=2, commercial_unit_value=Decimal("11.6557142857"),
        taxable_unit_value=Decimal("40.80"), other_value=Decimal("0.50"),
        freight_value=0, insurance_value=0, discount_value=0,
        import_payload={"cost_allocation": {"thc": "0.50"}},
        tax_payload={"icms": {"rate": "19.5", "cst": "90", "value": "19.89", "base": "101.99"},
                     "ibs_cbs": {"source": "duimp_memoria_calculo", "base": "50.00"}},
    )
    document = Record(document_plan=Record(status="planned"),
                      items=[Record(duimp_item_number="7", customs_value=Decimal("81.60"))])
    ref = dict(duimp="26BR00009999991", cif="81.60", base="101.98", icms="19.88")
    ref["items"] = [dict(number="7", ncm="84249090", cif="81.60", base="101.98", icms="19.88")]
    return payload, document, [row], ref, datetime.now()


def test_documented_cif_updates_units_and_preserves_rtc(example):
    row = example[2][0]
    reconciliation.reconcile(*example)
    assert row.tax_payload["icms"]["value"] == "19.88"
    assert row.tax_payload["icms"]["rate"] == "19.5"
    assert row.commercial_unit_value == Decimal("11.6571428571")
    assert row.taxable_unit_value == Decimal("40.80")
    assert row.product_value == Decimal("81.60")
    assert row.tax_payload["ibs_cbs"]["base"] == "50.00"


@pytest.mark.parametrize("problem", ["benefit", "suspension", "manual", "cif", "negative_thc", "rate"])
def test_reject_incompatible_documents_before_writing(example, problem):
    payload, _, rows, ref, _ = example
    row = rows[0]
    if problem == "benefit":
        row.tax_payload["icms"]["benefit_code"] = "PR000000"
    elif problem == "suspension":
        row.tax_payload["icms"].update(rate="0", gross_up_rate="19.5", value="0.00")
    elif problem == "manual":
        row.tax_payload["icms"]["calculation_source"] = "manual_adjustment"
    elif problem == "cif":
        row.product_value = Decimal("81.58")
    elif problem == "negative_thc":
        row.other_value = Decimal("0.51")
        payload["additional_costs"] = {"thc": "0.00", "other": "0.51"}
        row.import_payload["cost_allocation"] = payload["additional_costs"]
    else:
        row.tax_payload["icms"]["rate"] = "12"
    original = reconciliation.capture(rows)
    with pytest.raises(ValueError):
        reconciliation.reconcile(*example)
    assert reconciliation.capture(rows) == original
