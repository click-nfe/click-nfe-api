"""Regras de consistência entre CRT do emitente e o grupo de ICMS por item."""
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
