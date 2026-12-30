"""Reconcile BRL amounts once per declaration, before splitting by exporter."""

from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from .portal_item_fiscal import without_embedded_additions

CENT = Decimal("0.01")
INTERNATIONAL = {"freight": "frete", "insurance": "seguro"}


def reconcile_thc(items, allocations, targets):
    """Only distribute the existing THC. Preserve all other expense allocations."""
    numbers = [str(item.get("number") or "") for item in items]
    if len(set(numbers)) != len(numbers) or set(numbers) != set(targets):
        raise ValueError("Confira as despesas de todos os itens da DUIMP, sem duplicidades.")
    thc = []
    for index, number in enumerate(numbers):
        other = sum(shares[index] for name, shares in allocations.items() if name != "thc")
        share = Decimal(targets[number]) - other
        if not share.is_finite() or share < 0 or share != share.quantize(CENT):
            raise ValueError(f"Item {number}: o total deve cobrir as despesas sem o THC (R$ {other:.2f}).")
        thc.append(share)
    if sum(thc) != sum(allocations["thc"]):
        expected = sum(sum(shares) for shares in allocations.values())
        raise ValueError(f"As despesas por item devem somar R$ {expected:.2f}. Confira o rateio do THC.")
    return thc


def item_order(number: Any) -> tuple[int, int]:
    text = str(number or "").strip()
    return (0, int(text)) if text.isdecimal() else (1, 0)


def _distribute(rows: list[dict[str, Any]], field: str, label: str, target: str | None = None) -> None:
    exact = [Decimal(str(row.get(field) or 0)) for row in rows]
    if any(not value.is_finite() or value < 0 for value in exact):
        raise ValueError(f"Revise os valores de {label} dos itens da DUIMP.")
    rounded = [value.quantize(CENT, rounding=ROUND_HALF_UP) for value in exact]
    expected = (sum(exact, Decimal(0)).quantize(CENT, rounding=ROUND_HALF_UP)
                if target is None else Decimal(str(target)))
    if not expected.is_finite() or expected < 0 or expected != expected.quantize(CENT):
        raise ValueError(f"Informe o total de {label} em reais com até dois decimais.")
    delta = int((expected - sum(rounded)) / CENT)
    if delta:
        direction = 1 if delta > 0 else -1
        # Adjust at most once per positive share. Stable ties follow DUIMP order.
        eligible = [i for i, value in enumerate(exact)
                    if value > 0 and (direction > 0 or rounded[i] > 0)]
        if abs(delta) > len(eligible):
            raise ValueError(
                f"O total de {label} diverge da soma dos itens (R$ {sum(rounded):.2f}). "
                "Confira o extrato: só é permitido ajustar um centavo por item com valor."
            )
        eligible.sort(key=lambda i: (direction * (exact[i] - rounded[i]), exact[i]), reverse=True)
        for i in eligible[:abs(delta)]:
            rounded[i] += direction * CENT

    for row, amount, original in zip(rows, rounded, exact):
        if amount == original:
            continue
        row[field] = format(amount, ".2f")
        if field == "product_value":
            for quantity_field, unit_field in (("quantity", "unit_value"),
                                               ("taxable_quantity", "taxable_unit_value")):
                quantity = Decimal(str(row.get(quantity_field) or 0))
                if quantity > 0:
                    row[unit_field] = format(
                        (amount / quantity).quantize(Decimal("1e-10"), rounding=ROUND_HALF_UP), "f"
                    )


def prepare_import_items(
    items: list[dict[str, Any]], international_totals: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    # Older snapshots still require the original, unrounded amounts to prove
    # that a sale adjustment was already accounted for in the merchandise.
    rows = [without_embedded_additions(dict(row)) for row in items]
    rows.sort(key=lambda row: item_order(row.get("number")))
    _distribute(rows, "product_value", "mercadoria")
    for name, label in INTERNATIONAL.items():
        _distribute(rows, name + "_value", label, (international_totals or {}).get(name))
    return rows
