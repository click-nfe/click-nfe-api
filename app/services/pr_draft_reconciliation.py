"""Conciliação opcional da prévia PR com os documentos externos, em centavos."""
from copy import deepcopy
from decimal import Decimal, ROUND_HALF_UP

from app.services.import_allocation import reconcile_thc

CENT = Decimal("0.01")
UNIT = Decimal("0.0000000001")


def money(value):
    return Decimal(str(value or 0)).quantize(CENT, rounding=ROUND_HALF_UP)


def capture(rows):
    return {str(row.duimp_item_number): {
        "product_value": str(row.product_value),
        "commercial_unit_value": str(row.commercial_unit_value),
        "taxable_unit_value": str(row.taxable_unit_value),
        "other_value": str(row.other_value),
        "allocation": deepcopy(row.import_payload["cost_allocation"]),
        "icms": deepcopy(row.tax_payload["icms"]),
    } for row in rows}


def write_values(rows, values, now):
    if len(values) != len(rows) or set(values) != {str(row.duimp_item_number) for row in rows}:
        raise ValueError("Os itens da DUIMP mudaram. Revise o rascunho.")
    for row in rows:
        data = values[str(row.duimp_item_number)]
        for field in ("product_value", "commercial_unit_value", "taxable_unit_value", "other_value"):
            setattr(row, field, Decimal(data[field]))
        row.import_payload = {**row.import_payload, "cost_allocation": data["allocation"]}
        row.tax_payload = {**row.tax_payload, "icms": data["icms"]}
        row.updated_at = now


def _line(row, original, ref):
    number = str(row.duimp_item_number)
    taxes = row.tax_payload or {}
    icms = taxes.get("icms") or {}
    if (
        row.cfop != "3551" or row.ncm != ref["ncm"] or icms.get("cst") != "90"
        or icms.get("benefit_code") or icms.get("csosn") or icms.get("pr_art459")
        or icms.get("calculation_source") == "manual_adjustment"
        or any(money(icms.get(k)) for k in ("st_base", "st_value", "base_reduction_rate"))
        or any((row.freight_value, row.insurance_value, row.discount_value))
        or not (row.import_payload or {}).get("cost_allocation")
        or (taxes.get("ibs_cbs") and taxes["ibs_cbs"].get("source") != "duimp_memoria_calculo")
    ):
        raise ValueError(f"Item {number}: confira NCM, CIF, CST 90, CFOP 3551 e os tributos de origem.")
    rate = Decimal(str(icms.get("rate") or 0)) / 100
    gross = Decimal(str(icms.get("gross_up_rate") or rate * 100)) / 100
    if not 0 < gross < 1 or rate not in (0, gross) or icms.get("rate") in (None, ""):
        raise ValueError(f"Item {number}: alíquotas incompatíveis com a conciliação.")
    cif, base, value = (Decimal(ref[field]) for field in ("cif", "base", "icms"))
    if (min(cif, base) <= 0 or abs(cif - row.product_value) > CENT
            or abs(cif - original.customs_value) > CENT):
        raise ValueError(f"Item {number}: confira o valor aduaneiro. Limite de um centavo por item.")
    if (abs(value - rate * base) >= CENT or abs(value - money(icms.get("value"))) > CENT
            or (not rate and value)):
        raise ValueError(f"Item {number}: ICMS incompatível com a base ou com a alíquota do rascunho.")

    # No destaque integral, vBC = subtotal + ICMS. Na suspensão, só há
    # composição por dentro, sem destaque. Nunca cobrar o imposto suspenso.
    subtotal = base - value if rate else money(base * (1 - gross))
    if abs(base - subtotal / (1 - gross)) >= CENT:
        raise ValueError(f"Item {number}: a base informada não fecha com a alíquota por dentro.")
    federal = sum(money((taxes.get(key) or {}).get("value")) for key in ("ii", "ipi", "pis", "cofins"))
    expenses = subtotal - cif - federal
    allocation = row.import_payload["cost_allocation"]
    if expenses < 0 or sum(money(v) for v in allocation.values()) != row.other_value:
        raise ValueError(f"Item {number}: despesas manuais ou inconsistentes com o rateio.")
    return expenses


def reconcile(payload, document, rows, reference, now):
    issuer = payload.get("issuer") or {}
    number = str((payload.get("duimp") or {}).get("number") or "").replace("-", "")
    if (not document or document.document_plan.status != "planned"
            or not (payload.get("document") or {}).get("include_international_costs_in_product")
            or (issuer.get("address") or {}).get("state") != "PR"
            or str(issuer.get("tax_regime")) != "3" or number != reference["duimp"]):
        raise ValueError("Confira a DUIMP, o plano ativo, o regime normal do PR e o CIF incluído nos produtos.")
    refs = {line["number"]: line for line in reference["items"]}
    planned = {str(p.duimp_item_number): p for p in document.items}
    numbers = [str(row.duimp_item_number) for row in rows]
    if (not rows or len(refs) != len(reference["items"]) or len(rows) != len(refs)
            or len(planned) != len(document.items) or set(numbers) != set(refs) or set(refs) != set(planned)):
        raise ValueError("Informe todos os itens da DUIMP desta nota uma única vez.")
    for field in ("cif", "base", "icms"):
        if sum(Decimal(line[field]) for line in refs.values()) != Decimal(reference[field]):
            raise ValueError(f"A soma dos itens não confere com o total de {field.upper()} informado.")

    targets = {n: _line(row, planned[n], refs[n]) for n, row in zip(numbers, rows)}
    before = capture(rows)
    shares = {name: [money(before[n]["allocation"].get(name)) for n in numbers]
              for name in ("thc", "afrmm", "tum", "siscomex_fee", "other")}
    if any(sum(values) != money(payload["additional_costs"].get(name)) for name, values in shares.items()):
        raise ValueError("O rateio atual diverge das despesas da nota. Revise os totais antes de conciliar.")
    thc = reconcile_thc([{"number": n} for n in numbers], shares, targets)
    moved = sum(max(new - old, 0) for new, old in zip(thc, shares["thc"]))
    if moved > min(len(rows), 10) * CENT:
        raise ValueError("As diferenças ultrapassam o limite de centavos para redistribuir o THC.")

    after = deepcopy(before)
    for n, row, share in zip(numbers, rows, thc):
        ref, data = refs[n], after[n]
        cif = Decimal(ref["cif"])
        if cif != row.product_value:
            data["product_value"] = ref["cif"]
            for unit in ("commercial", "taxable"):
                quantity = getattr(row, f"{unit}_quantity")
                if not quantity or quantity <= 0:
                    raise ValueError(f"Item {n}: quantidade inválida para recalcular o valor unitário.")
                price = (cif / quantity).quantize(UNIT, rounding=ROUND_HALF_UP)
                if money(price * quantity) != cif:
                    raise ValueError(f"Item {n}: o valor unitário não reproduz o CIF.")
                data[f"{unit}_unit_value"] = str(price)
        data["allocation"]["thc"] = format(share, ".2f")
        data["other_value"] = format(targets[n], ".2f")
        icms = data["icms"]
        icms.update(base=ref["base"], value=ref["icms"], calculation_source="pr_documents")
        if icms.get("duimp_value") not in (None, ""):
            icms["difference"] = format(Decimal(ref["icms"]) - money(icms["duimp_value"]), ".2f")
    write_values(rows, after, now)
    return {"reference": reference, "original": before, "thc_moved": format(moved, ".2f")}
