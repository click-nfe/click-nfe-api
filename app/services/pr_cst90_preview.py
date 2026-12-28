"""Comparação de ICMS para rascunhos do Paraná. Sem persistência ou numeração."""
import re
from copy import deepcopy
from decimal import Decimal, ROUND_HALF_UP

from .import_tax_calculator import ImportTaxCalculator
from .nfe_icms import PR_ART459


CENT = Decimal("0.01")
RATE = Decimal("0.06")


def _tax(base):
    return (base * RATE).quantize(CENT, rounding=ROUND_HALF_UP)


def _allocate(bases, payments, target):
    delta = target - sum(bases)
    if abs(delta) > CENT * len(bases):
        raise ValueError("A diferença da base ultrapassa um centavo por item.")
    if _tax(target) != sum(payments):
        raise ValueError("A base informada altera o ICMS a recolher. Confira os documentos de origem.")

    # Priorizar os maiores resíduos em sentido oposto, com desempate pela ordem.
    step = CENT.copy_sign(delta)
    order = sorted(range(len(bases)), key=lambda i: step * (payments[i] - bases[i] * RATE))
    adjusted = bases.copy()
    for i in order:
        if not delta:
            break
        candidate = bases[i] + step
        if candidate > payments[i] and _tax(candidate) == payments[i]:
            adjusted[i] = candidate
            delta -= step
    if delta:
        raise ValueError("Não é possível conciliar a base sem alterar o ICMS dos itens.")
    return adjusted


def simulate_pr_cst90(source: dict, reference: str) -> dict:
    """Simula 6% por dentro e no destaque, preservando o ICMS de cada item."""
    if not isinstance(reference, str) or not re.fullmatch(r"[0-9]{1,13}(?:\.[0-9]{1,2})?", reference):
        raise ValueError("Informe a base do despacho com até duas casas decimais.")
    target = Decimal(reference).quantize(CENT)
    if target <= 0:
        raise ValueError("A base do despacho deve ser positiva.")
    issuer = source.get("issuer") or {}
    duimp = source.get("duimp") or {}
    document = source.get("document") or {}
    if (
        document.get("number") or document.get("access_key") or source.get("pr_cst90_preview")
        or str(issuer.get("tax_regime")) != "3" or (issuer.get("address") or {}).get("state") != "PR"
        or duimp.get("clearance_state") != "PR" or duimp.get("import_modality") != "direct"
        or str(duimp.get("intermediation_type")) != "1" or not source.get("items")
    ):
        raise ValueError("Simulação restrita a rascunho sem número, importação própria no PR e CRT 3.")

    draft = deepcopy(source)
    calculator = ImportTaxCalculator()
    rows = draft["items"]
    bases, payments = [], []
    kinds = set()
    for item in rows:
        icms = (item.get("tax_payload") or {}).get("icms") or {}
        benefit = item.get("benefit_code") or icms.get("benefit_code")
        art = (icms.get("pr_art459") and icms.get("cst") == "51" and benefit == PR_ART459)
        regular = (
            icms.get("cst") == "90" and not benefit and not icms.get("pr_art459")
            and calculator._decimal(icms.get("rate")) == 6
            and calculator._decimal(icms.get("gross_up_rate") or icms.get("rate")) == 6
        )
        kinds.add(icms.get("cst"))
        if (
            len(kinds) != 1 or not (art or regular)
            or item.get("cfop") != "3102" or item.get("import_purpose") != "resale"
            or icms.get("origin") not in {"1", "6"} or icms.get("base_method") != "3"
            or icms.get("csosn") or icms.get("calculation_source") == "manual_adjustment"
            or any(calculator._decimal(icms.get(k)) for k in ("st_value", "st_base", "st_rate", "base_reduction_rate"))
        ):
            raise ValueError("Use somente revenda 3102 com art. 459 ou CST 90 a 6%, sem ST ou ajuste manual.")
        # O total de entrada já inclui o ICMS devido; retirá-lo antes de dividir por 0,94.
        due = calculator._money(icms.get("value"))
        original = calculator.rtc_item_value(item)
        base = ((original - due) / (1 - RATE)).quantize(CENT, rounding=ROUND_HALF_UP)
        if base <= 0 or base != original or _tax(base) != due:
            raise ValueError(f"Item {item.get('item_number')}: o cálculo de 6% muda o ICMS ou a composição.")
        bases.append(base)
        payments.append(due)

    adjusted = _allocate(bases, payments, target)
    for row, base, new_base, due in zip(rows, bases, adjusted, payments):
        row.pop("benefit_code", None)
        row["pr_preview_rounding"] = str(new_base - base)
        row["tax_payload"]["icms"] = {
            "cst": "90", "origin": row["tax_payload"]["icms"]["origin"], "base_method": "3",
            "rate": "6.0000", "base": str(new_base), "value": str(due), "diagnostic_only": True,
        }
    totals = calculator.calculate_totals(rows)
    if (Decimal(totals["invoice_value"]) != sum(bases)
            or calculator._decimal((source.get("totals") or {}).get("invoice_value")) != sum(bases)
            or calculator._decimal((source.get("totals") or {}).get("icms_value")) != sum(payments)):
        raise ValueError("O total original não corresponde à composição dos itens.")
    adjustment = target - sum(bases)
    totals.update(invoice_value=str(target), rtc_invoice_value=str(target))
    draft["totals"] = {**(source.get("totals") or {}), **totals}
    payment = draft.get("payment") or {}
    if payment.get("method") not in (None, "90") and payment.get("value") is not None:
        if calculator._decimal(payment["value"]) != sum(bases):
            raise ValueError("O pagamento informado não acompanha o total do documento.")
        payment["value"] = str(target)
    draft["pr_cst90_preview"] = True
    draft["authorization"] = {"ready": False, "mode": "diagnostic"}
    info = draft["additional_info"] = draft.get("additional_info") or {}
    previous = info.pop("pr_art459_text", None)
    text = (info.get("complementary") or "").strip()
    if previous and text.endswith(previous):
        text = text[:-len(previous)].strip()
    if re.search(r"PR830131|art(?:igo)?\.?\s*459|ICMS parcialmente diferido", text, re.I):
        raise ValueError("Revise a referência manual ao diferimento nas informações complementares.")
    notice = "SIMULAÇÃO CST 90 A 6% - SEM VALOR FISCAL. Enquadramento sujeito a confirmação."
    if adjustment:
        amount = format(adjustment, "+.2f").replace(".", ",")
        notice += f" Ajuste simulado de R$ {amount} na base e no total, sem alterar as parcelas de origem."
    info["complementary"] = f"{notice} {text}".strip()
    if len(info["complementary"]) > 5000:
        raise ValueError("Espaço insuficiente nas informações complementares para identificar a simulação.")
    return draft
