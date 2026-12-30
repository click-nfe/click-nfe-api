"""Regras de consistência entre CRT do emitente e o grupo de ICMS por item."""
import re
from decimal import Decimal, InvalidOperation

SN_NO_OWN = frozenset({"102", "103", "300", "400"})
SUPPORTED_CSOSN = SN_NO_OWN | {"900"}


def validate_regime(crt, cst, csosn):
    if str(crt) == "1":
        if (
            cst not in (None, "") or not isinstance(csosn, str)
            or csosn not in SUPPORTED_CSOSN
        ):
            raise ValueError(
                "Simples Nacional (CRT 1) exige CSOSN 102, 103, 300, 400 ou 900 "
                "sem CST de ICMS. Confira a regra fiscal."
            )
    elif csosn not in (None, ""):
        raise ValueError("Esta opção de CSOSN exige o regime Simples Nacional (CRT 1).")


PR_ART459 = "PR830131"


def zero_highlight_cst90(config):
    """Identify an explicit zero, never a missing/defaulted rate."""
    if config.get("icms_cst") != "90" or "icms_csosn" in config:
        return False
    try:
        rate = Decimal(str(config.get("icms_rate")))
        if not rate.is_zero():
            return False
        gross = Decimal(str(config.get("icms_gross_up_rate")))
    except InvalidOperation:
        return False
    return (
        gross.is_finite() and 0 < gross < 100
        and gross == gross.quantize(Decimal("0.0001"))
        and config.get("icms_tax_treatment_confirmed") is True
        and not config.get("icms_pr_art459")
        and not any(v not in (None, "") for k, v in config.items() if (
            k.startswith("icms_st_") or k in {"icms_base_reduction_rate", "icms_deferment_rate"}
        ))
    )


def validate_benefit(config, *, uf=None):
    code = config.get("icms_benefit_code")
    if code not in (None, "", "SEM CBENEF"):
        if not isinstance(code, str) or not re.fullmatch(r"[A-Z]{2}[0-9A-Z]{6}(?:[0-9A-Z]{2})?", code):
            raise ValueError("cBenef inválido: informe a UF e o código com 8 ou 10 caracteres.")
        if uf is not None and code[:2] != uf:
            raise ValueError("O cBenef deve pertencer à UF do emitente.")
    active = config.get("icms_pr_art459", False)
    if not isinstance(active, bool):
        raise ValueError("icms_pr_art459 deve ser booleano.")
    if not active:
        if code == PR_ART459:
            raise ValueError("Para PR830131 selecione o cálculo do art. 459 do Paraná.")
        return
    if (code != PR_ART459 or config.get("icms_cst") != "51" or config.get("icms_csosn")
            or config.get("cfop") != "3102" or config.get("icms_origin") not in ("1", "6")
            or str(config.get("icms_base_method") or "3") != "3"):
        raise ValueError("Art. 459: use PR830131, CST 51, CFOP 3102, origem 1 ou 6 e base por valor da operação.")
    try:
        rate = Decimal(str(config.get("icms_rate")))
    except InvalidOperation as exc:
        raise ValueError("Informe a alíquota nominal do art. 459.") from exc
    if not rate.is_finite() or not 6 < rate < 100 or rate != rate.quantize(Decimal("0.0001")):
        raise ValueError("Art. 459: alíquota nominal acima de 6% e abaixo de 100%, até quatro decimais.")
    if not isinstance(config.get("icms_tax_treatment_confirmed", False), bool):
        raise ValueError("A conferência do art. 459 deve ser booleana.")
    if any(value not in (None, "") for key, value in config.items() if (
        key.startswith("icms_st_") or key in {
            "icms_deferment_rate", "icms_base_reduction_rate", "icms_base_benefit_code",
            "icms_gross_up_rate", "icms_credit_rate",
        }
    )):
        raise ValueError("Art. 459: não combine com diferimento manual, redução, ST ou outro benefício.")


def validate_rule_icms(crt, config):
    code = config.get("icms_csosn")
    validate_regime(crt, config.get("icms_cst"), code)
    if not code:
        return

    def number(key):
        raw = config.get(key)
        try:
            value = Decimal("0") if raw in (None, "") else Decimal(str(raw))
        except InvalidOperation as exc:
            raise ValueError(f"{key} inválido.") from exc
        if not value.is_finite():
            raise ValueError(f"{key} inválido.")
        return value

    if config.get("icms_tax_treatment_confirmed") is not None and not isinstance(
        config["icms_tax_treatment_confirmed"], bool
    ):
        raise ValueError("icms_tax_treatment_confirmed deve ser booleano.")
    if any(number(field) for field in (
        "icms_gross_up_rate", "icms_deferment_rate", "icms_st_rate",
        "icms_st_base_reduction_rate", "icms_st_mva_rate", "icms_st_retained_base",
        "icms_st_retained_rate", "icms_st_retained_value", "icms_credit_rate",
    )):
        raise ValueError("CSOSN sem suporte a ST, crédito, diferimento ou gross-up separado.")
    rate = number("icms_rate")
    reduction = number("icms_base_reduction_rate")
    if code in SN_NO_OWN:
        if rate or reduction:
            raise ValueError(f"CSOSN {code} não aceita alíquota ou redução de ICMS próprio.")
    elif not (0 < rate < 100 and 0 <= reduction < 100):
        raise ValueError(
            "CSOSN 900 com destaque exige alíquota maior que 0 e menor que 100%. "
            "A redução deve ser de 0 a menos de 100%."
        )
