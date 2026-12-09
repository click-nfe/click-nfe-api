"""Fiscal evidence from a Portal Único item, also available in older captures."""
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

CENT = Decimal("0.01")
RTC_TYPES = {"CBS": "cbs", "IBS_ESTADUAL": "ibs_uf", "IBS_MUNICIPAL": "ibs_mun"}


def _amount(value: Any) -> Decimal | None:
    try:
        number = Decimal(str(value))
    except (TypeError, ValueError, InvalidOperation):
        return None
    return number if number.is_finite() and number >= 0 else None


def _object(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def without_embedded_additions(item: dict) -> dict:
    """Remove only a separately mapped addition proven to be in the product already."""
    raw = _object(item.get("raw_source_payload") or item.get("raw"))
    sale = _object(raw.get("condicaoVenda"))
    adjustments = sale.get("acrescimosDeducoes") or []
    if not isinstance(adjustments, list) or not adjustments or any(
        _object(a).get("tipo") != "ACRESCIMO" for a in adjustments
    ):
        return item
    additions = [_amount(a.get("valorBRL")) for a in adjustments]
    if None in additions:
        return item
    included = sum(additions)
    if not included or _amount(item.get("other_value")) != included:
        return item  # Preserve independent charges and operator overrides.

    goods = _object(_object(raw.get("tributos")).get("mercadoria"))
    local = _amount(goods.get("valorLocalEmbarqueBRL"))
    customs = _amount(goods.get("valorAduaneiroBRL"))
    price = _amount(sale.get("valorBRL"))
    freight = _amount(_object(sale.get("frete")).get("valorBRL"))
    insurance = _amount(_object(sale.get("seguro")).get("valorBRL"))
    if None in (local, customs, price, freight, insurance):
        return item

    # Convert the negotiated price to the same delivery basis as the customs value.
    extra = {"CFR": insurance, "CIF": Decimal(0), "FOB": freight + insurance}
    term = _object(sale.get("incoterm")).get("codigo")
    if not isinstance(term, str) or term not in extra or price + extra[term] + included != customs:
        return item
    presented = [_amount(item.get(key, 0)) for key in
                 ("product_value", "freight_value", "insurance_value")]
    if local + freight + insurance != customs or None in presented or sum(presented) != customs:
        return item
    return {
        **item,
        "other_value": "0.00",
        "import_payload": {**(item.get("import_payload") or {}),
                           "sale_additions_in_customs_value": format(included, "f")},
    }


def _foundations(row: dict) -> list[dict]:
    entries = _object(row.get("memoriaCalculo")).get("fundamentosAplicados")
    return [_object(f) for f in entries] if isinstance(entries, list) else []


def _rtc_rows(raw: dict) -> list[dict]:
    rows = _object(raw.get("tributos")).get("tributosCalculados")
    if not isinstance(rows, list):
        return []
    return [r for r in rows if _object(r).get("tipo") in RTC_TYPES]


def portal_rtc_classification(raw: dict) -> str | None:
    codes = {str(f.get("cclassTrib") or f.get("cClassTrib") or "")
             for row in _rtc_rows(raw) for f in _foundations(row)}
    if len(codes) == 1:
        code = codes.pop()
        if re.fullmatch(r"[0-9]{6}", code):
            return code
    return None


class PortalRtcError(ValueError):
    pass


def portal_rtc_group(item: dict, configuration: dict) -> dict | None:
    """Import the documented ordinary RTC group. Never infer missing amounts or special treatments."""
    raw = _object(item.get("raw_source_payload") or item.get("raw"))
    rows = _rtc_rows(raw)
    if not rows:
        return None
    number = item.get("duimp_item_number") or (raw.get("identificacao") or {}).get("numeroItem")

    def error(reason: str) -> PortalRtcError:
        return PortalRtcError(f"Item {number or '?'} da DUIMP: {reason}. Revise os dados de IBS/CBS.")

    if len(rows) != 3 or {r["tipo"] for r in rows} != RTC_TYPES.keys():
        raise error("memória de cálculo incompleta ou duplicada")
    classification = portal_rtc_classification(raw)
    if not classification:
        raise error("classificação tributária ausente ou divergente entre os fundamentos")
    for explicit in (item.get("tax_classification_code"), configuration.get("tax_classification_code")):
        if explicit and str(explicit) != classification:
            raise error("a classificação informada diverge da memória da DUIMP")
    if configuration.get("ibs_cbs_cst") not in (None, "", "000"):
        raise error("o CST da regra diverge do tratamento normal da DUIMP")

    group = {"cst": "000", "classification": classification, "source": "duimp_memoria_calculo"}
    bases = set()
    for row in rows:
        key = RTC_TYPES[row["tipo"]]
        memory = _object(row.get("memoriaCalculo"))
        foundations = _foundations(row)
        if (len(foundations) != 1 or foundations[0].get("cst") != "000"
                or foundations[0].get("tipoUso") != "N"
                or memory.get("tipoAliquota") != "AD_VALOREM"
                or memory.get("enteFederativo") is not None
                or any(memory.get(field) is not None and _amount(memory[field]) != 0 for field in (
                    "baseCalculoReduzidaBRL", "percentualReducaoBaseCalculo",
                    "percentualReducaoAliquotaReduzida", "valorAliquotaReduzida",
                    "percentualReducaoAliquotaComprasGov", "valorAliquotaEfetivaComprasGov",
                    "valorAliquotaReduzidaComprasGov", "percentualDestinacaoComprasGov",
                    "percentualPagamento", "valorAliquotaEspecifica", "percentualBiocombustivel",
                ))):
            raise error("o tratamento informado requer um grupo especial ainda não suportado")
        values = _object(row.get("valoresBRL"))
        if any(values.get(k) is not None and _amount(values[k]) != 0
               for k in ("diferido", "aReduzir", "suspenso")):
            raise error("memória com diferimento, redução ou suspensão")
        base = _amount(memory.get("baseCalculoBRL"))
        rate = _amount(memory.get("valorAliquota"))
        value = _amount(values.get("devido") if values.get("devido") is not None else values.get("calculado"))
        if None in (base, rate, value) or rate > 100 or rate != rate.quantize(Decimal("0.0001")):
            raise error("base, alíquota ou valor inválido na memória de cálculo")
        configured = configuration.get(key + "_rate")
        if configured not in (None, "") and rate != _amount(configured):
            raise error("a alíquota da regra diverge da memória da DUIMP")
        rounded = (base * rate / 100).quantize(CENT, rounding=ROUND_HALF_UP)
        if rounded != value:
            raise error("o valor informado não reconcilia com a base e a alíquota")
        bases.add(base)
        group[key + "_rate"] = format(rate, ".4f")
        group[key + "_value"] = format(value, ".2f")
    if len(bases) != 1:
        raise error("as bases de IBS e CBS divergem")
    group["base"] = format(bases.pop().quantize(CENT, rounding=ROUND_HALF_UP), ".2f")
    group["ibs_value"] = format(Decimal(group["ibs_uf_value"]) + Decimal(group["ibs_mun_value"]), ".2f")
    return group
