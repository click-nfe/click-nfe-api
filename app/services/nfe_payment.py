"""Regras de pagamento que o XSD da NF-e não cruza entre campos."""

from decimal import Decimal, InvalidOperation


def payment_errors(method, description, value):
    if method == "99":
        if not (description or "").strip():
            return [{"field": "payment.description", "message":
                     "Para 99 — Outros, informe a descrição do pagamento (SEFAZ 441)."}]
        if not 2 <= len(description.strip()) <= 60:
            return [{"field": "payment.description", "message":
                     "A descrição do pagamento deve ter de 2 a 60 caracteres."}]
    elif description is not None:
        return [{"field": "payment.description", "message":
                 "A descrição do pagamento só é permitida para 99 — Outros (SEFAZ 442)."}]
    if method == "90" and value is not None:
        try:
            if Decimal(str(value)) == 0:
                return []
        except InvalidOperation:
            pass
        return [{"field": "payment.value", "message":
                 "Para 90 — Sem pagamento, o valor precisa ser R$ 0,00."}]
    return []
