"""Hosted checkout. API keys and card details never pass through the dashboard."""

import re
from datetime import datetime
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import requests
from flask import current_app

BR = ZoneInfo("America/Sao_Paulo")
HOSTS = {
    "sandbox": ("https://api-sandbox.asaas.com/v3", "https://sandbox.asaas.com"),
    "production": ("https://api.asaas.com/v3", "https://asaas.com"),
}


class GatewayError(Exception):
    def __init__(self, message="Não foi possível confirmar a operação na Asaas.", *, refused=False):
        super().__init__(message)
        self.refused = refused


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{5,100}", value):
        raise GatewayError("Identificador inválido da Asaas.")
    return value


def configured():
    cfg = current_app.config
    return bool(cfg.get("ASAAS_ENVIRONMENT") in HOSTS and cfg.get("ASAAS_API_KEY")
                and 32 <= len(cfg.get("ASAAS_WEBHOOK_TOKEN", "")) <= 255
                and cfg.get("ASAAS_WEBHOOK_TOKEN") != cfg.get("ASAAS_API_KEY"))


def request(method, path, **kwargs):
    if not configured():
        raise GatewayError("Pagamento indisponível.")
    cfg = current_app.config
    try:
        r = requests.request(
            method, HOSTS[cfg["ASAAS_ENVIRONMENT"]][0] + path,
            headers={"User-Agent": "Click-NFe/1.0", "access_token": cfg["ASAAS_API_KEY"],
                     "Accept": "application/json"},
            allow_redirects=False, timeout=(4, 12), **kwargs,
        )
        if r.status_code not in (200, 201):
            raise GatewayError(refused=r.status_code in {400, 401, 403, 422})
        result = r.json()
        if not isinstance(result, dict):
            raise GatewayError()
        return result
    except (requests.RequestException, ValueError) as exc:
        raise GatewayError() from exc


def link(order):
    return HOSTS[order.environment][1] + "/checkoutSession/show?id=" + identifier(order.checkout_id)


def checkout(order, offer):
    origin = current_app.config.get("BILLING_RETURN_ORIGIN", "https://www.clicknfe.com").rstrip("/")
    parsed = urlsplit(origin)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.path or parsed.query or parsed.fragment:
        raise GatewayError("Endereço de retorno inválido.", refused=True)
    path = origin + "/dashboard/creditos?retorno="
    monthly = offer["monthly"]
    payload = {
        "externalReference": str(order.id),
        "billingTypes": ["CREDIT_CARD"] if monthly else ["PIX", "CREDIT_CARD"],
        "chargeTypes": ["RECURRENT" if monthly else "DETACHED"],
        "minutesToExpire": 60,
        "callback": {"successUrl": path + "sucesso", "cancelUrl": path + "cancelado",
                     "expiredUrl": path + "expirado"},
        "items": [{"name": "Click NFe · " + offer["name"], "quantity": 1,
                   "value": order.cents / 100, "description": "Assinatura mensal" if monthly else "Créditos avulsos"}],
    }
    if monthly:
        payload["subscription"] = {"cycle": "MONTHLY", "nextDueDate": datetime.now(BR).date().isoformat()}
    return identifier(request("POST", "/checkouts", json=payload).get("id"))


def payments(checkout_id):
    result = request("GET", "/payments", params={"checkoutSession": identifier(checkout_id)})
    if not isinstance(result.get("data"), list):
        raise GatewayError()
    return result["data"]


def payment(payment_id):
    result = request("GET", "/payments/" + identifier(payment_id))
    if result.get("id") != payment_id:
        raise GatewayError()
    return result


def cancel_subscription(subscription_id):
    result = request("DELETE", "/subscriptions/" + identifier(subscription_id))
    if result.get("deleted") is not True:
        raise GatewayError()


def cancel_checkout(checkout_id):
    result = request("POST", "/checkouts/" + identifier(checkout_id) + "/cancel", json={})
    if result.get("id") != checkout_id or result.get("status") != "CANCELED":
        raise GatewayError()
