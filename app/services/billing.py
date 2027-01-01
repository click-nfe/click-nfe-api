"""One commercial account per organization. Monetary amounts are integer cents."""

import calendar
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from uuid import UUID

from flask import current_app
from sqlalchemy import func

from app.extensions import db
from app.models.billing import CreditUse, Grant, Notification, Order
from app.models.import_process import ImportProcess
from app.models.organization import Organization
from app.models.nfe_issuance import NfeIssuance
from app.services import asaas

CATALOG = {
    code: dict(code=code, name=name, credits=credits, cents=cents, monthly=monthly)
    for code, name, credits, cents, monthly in [
        ("team", "Equipe", 10, 29900, True),
        ("office", "Escritório", 25, 59900, True),
        ("single", "1 crédito", 1, 5900, False),
        ("five", "5 créditos", 5, 24900, False),
        ("ten", "10 créditos", 10, 39900, False),
    ]
}
PLANS = [o["code"] for o in CATALOG.values() if o["monthly"]]
OPEN = ("creating", "pending", "processing", "uncertain")
ACTIVE = ("active", "overdue")
PAID = ("CONFIRMED", "RECEIVED")


def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def local_date(value):
    if value:
        return value.replace(tzinfo=timezone.utc).astimezone(asaas.BR).date().isoformat()


def offset_months(start, count):
    year, month = divmod(start.month - 1 + count, 12)
    year += start.year
    month += 1
    return start.replace(year=year, month=month, day=min(start.day, calendar.monthrange(year, month)[1]))


def environment():
    return current_app.config.get("ASAAS_ENVIRONMENT", "disabled")


def enforce():
    return current_app.config.get("BILLING_ENFORCE_CREDITS") is True and environment() == "production"


def selling():
    return current_app.config.get("BILLING_CHECKOUT_ENABLED") is True and asaas.configured()


def lock_account(org):
    # One ordering point for eligibility, grants and reservations, across API replicas.
    Organization.query.filter_by(id=org).with_for_update().one()


def orders(org):
    return Order.query.filter_by(organization_id=org, environment=environment())


def grants(org, env):
    return Grant.query.join(Order).filter(
        Order.organization_id == org, Order.environment == env, Grant.environment == env,
    ).populate_existing()


def valid_grants(org, env):
    at = now()
    return grants(org, env).filter(
        Grant.status == "paid", Grant.starts_at <= at, Grant.expires_at > at, Grant.available > 0,
    ).order_by(Grant.expires_at, Grant.id).all()


class InsufficientCredits(ValueError):
    pass


def reserve(issuance, signed_xml=None):
    if not enforce():
        return
    org = issuance.organization_id
    lock_account(org)
    unit = current_app.config.get("BILLING_CREDIT_UNIT", "duimp")
    cost = current_app.config.get("BILLING_CREDIT_COST", 1)
    if unit not in ("duimp", "invoice") or type(cost) is not int or cost < 1:
        raise ValueError("Confira a configuração de consumo de créditos.")
    process = db.session.get(ImportProcess, issuance.import_process_id)
    if not process or process.organization_id != org or process.importer_id != issuance.importer_id:
        raise ValueError("Não foi possível identificar o processo da emissão.")
    number = re.sub(r"[^0-9A-Z]", "", (process.duimp_number or "").upper())
    key = issuance.access_key
    if unit == "duimp" and signed_xml:
        from app.services.nfe_sefaz import _xml, NS
        declarations = {
            re.sub(r"[^0-9A-Z]", "", (node.text or "").upper())
            for node in _xml(signed_xml).iter(f"{{{NS}}}nDI") if node.text
        }
        if len(declarations) > 1 or (number and declarations and number not in declarations):
            raise ValueError("A DUIMP assinada diverge do processo. Confira o documento.")
        if declarations:
            number = declarations.pop()
    scope = ("invoice:" + key if unit == "invoice"
             else key[6:20] + ":" + (number or "process:" + str(process.id)))
    usage = CreditUse.query.filter_by(organization_id=org, scope=scope).populate_existing().first()
    if usage and usage.status == "spent":
        return
    if usage and usage.status == "held":
        raise ValueError("Outra nota desta operação aguarda a SEFAZ. Consulte o resultado antes de transmitir.")
    if unit == "duimp":
        # Include siblings authorized before enforcement was enabled.
        previous = NfeIssuance.query.join(ImportProcess, ImportProcess.id == NfeIssuance.import_process_id).filter(
            NfeIssuance.organization_id == org, NfeIssuance.status == "authorized",
            NfeIssuance.environment == "production", func.substr(NfeIssuance.access_key, 7, 14) == key[6:20],
        )
        other = previous.filter(func.upper(func.replace(ImportProcess.duimp_number, "-", "")) == number
                                if number else ImportProcess.id == process.id).first()
        if other:
            return
    available = valid_grants(org, "production")
    if sum(g.available for g in available) < cost:
        raise InsufficientCredits("Saldo insuficiente. Acesse Planos e créditos para transmitir.")
    remaining = cost
    allocation = {}
    for grant in available:
        take = min(grant.available, remaining)
        grant.available -= take
        allocation[str(grant.id)] = take
        remaining -= take
        if not remaining:
            break
    if not usage:
        usage = CreditUse(organization_id=org, scope=scope)
        db.session.add(usage)
    usage.status, usage.issuance_id = "held", issuance.id
    usage.created_at, usage.quantity, usage.allocation = now(), cost, allocation


def settle(issuance):
    # Finish earlier holds even if the consumption switch changed during the request.
    if issuance.status not in {"authorized", "rejected", "denied"}:
        return
    lock_account(issuance.organization_id)
    usage = CreditUse.query.filter_by(organization_id=issuance.organization_id,
                                      issuance_id=issuance.id, status="held").populate_existing().first()
    if not usage:
        return
    if issuance.status == "authorized":
        usage.status = "spent"
        return
    for grant_id, amount in usage.allocation.items():
        grant = grants(issuance.organization_id, "production").filter(Grant.id == UUID(grant_id)).one()
        grant.available += amount
    usage.status = "released"


def change(user, payload):
    org = user.organization_id
    if payload.get("organization_id") != str(org):
        raise ValueError("A organização mudou. Atualize a página.")
    lock_account(org)
    action = payload.get("action")
    if action in ("cancel", "abandon", "sync"):
        order = orders(org).filter_by(id=UUID(str(payload.get("order_id")))).first()
        if not order:
            raise ValueError("Pedido não encontrado.")
        if action == "sync" and order.checkout_id and order.status in OPEN:
            payments = asaas.payments(order.checkout_id)
            for item in payments:
                _apply_payment(order, item)
            db.session.commit()
            return {"verified": order.status in ("paid", "active")}
        if action == "cancel" and order.status in ACTIVE and order.subscription_id:
            asaas.cancel_subscription(order.subscription_id)
        elif action == "abandon" and order.status == "pending" and order.checkout_id:
            asaas.cancel_checkout(order.checkout_id)
        else:
            raise ValueError("O pedido mudou. Consulte o histórico.")
        order.status = "cancelled"
        db.session.commit()
        return {"cancelled": True}
    if action != "checkout" or not selling():
        raise ValueError("As compras ainda não estão disponíveis.")
    offer = CATALOG.get(str(payload.get("code")))
    if not offer or any(payload.get(k) != offer[k] for k in ("cents", "credits")):
        raise ValueError("Oferta alterada. Atualize a página para conferir o preço.")
    if orders(org).filter(Order.status.in_(OPEN)).first():
        raise ValueError("Existe um pedido em andamento. Atualize o saldo.")
    if offer["monthly"] and orders(org).filter(Order.code.in_(PLANS), Order.status.in_(ACTIVE)).first():
        raise ValueError("Já existe um plano. Cancele a renovação antes de assinar outro.")
    order = Order(organization_id=org, user_id=user.id, code=offer["code"], environment=environment(),
                  credits=offer["credits"], cents=offer["cents"], status="creating", created_at=now())
    db.session.add(order)
    db.session.flush()
    order_id = order.id
    db.session.commit()  # keep the externalReference even when the HTTP response is lost
    try:
        checkout_id = asaas.checkout(order, offer)
    except asaas.GatewayError as exc:
        lock_account(org)
        order = orders(org).populate_existing().filter_by(id=order_id).one()
        if order.status == "creating":
            order.status = "failed" if exc.refused else "uncertain"
        db.session.commit()
        raise
    lock_account(org)
    order = orders(org).populate_existing().filter_by(id=order_id).one()
    if order.checkout_id and order.checkout_id != checkout_id:
        raise ValueError("Confira o pedido na Asaas.")
    order.checkout_id = checkout_id
    if order.status == "creating":
        order.status = "pending"
    db.session.commit()
    return {"url": asaas.link(order)} if order.status == "pending" else {"updated": True}


def _find(checkout=None, subscription=None, payment=None, reference=None):
    query = Order.query.filter_by(environment=environment())
    if payment:
        row = query.join(Grant).filter(Grant.payment_id == payment).first()
        if row:
            return row
    if subscription:
        row = query.filter_by(subscription_id=subscription).first()
        if row:
            return row
    if checkout:
        row = query.filter_by(checkout_id=checkout).first()
        if row:
            return row
    if reference:
        try:
            return query.filter_by(id=UUID(str(reference))).first()
        except ValueError:
            return None
    return None


def _apply_payment(order, payment):
    payment_id = asaas.identifier(payment.get("id"))
    subscription = payment.get("subscription")
    recurring = order.code in PLANS
    status = payment.get("status")
    try:
        total = Decimal(str(payment.get("value"))) * 100
    except InvalidOperation as exc:
        raise asaas.GatewayError() from exc
    if (total != order.cents or recurring != bool(subscription)
            or (order.subscription_id and order.subscription_id != subscription)
            or (not order.subscription_id and payment.get("checkoutSession") != order.checkout_id)
            or not order.checkout_id):
        raise asaas.GatewayError("Cobrança divergente do pedido.")
    if recurring:
        order.subscription_id = asaas.identifier(subscription)
    grant = Grant.query.filter_by(environment=environment(), payment_id=payment_id).first()
    if grant and grant.order_id != order.id:
        raise asaas.GatewayError()
    if status not in PAID or payment.get("deleted") or payment.get("refunds"):
        if grant:
            grant.status = "suspended"
        if status == "OVERDUE" and recurring and order.status != "cancelled":
            order.status = "overdue"
        return
    if grant:
        grant.status = "paid"
        return
    if not recurring and Grant.query.filter_by(order_id=order.id).first():
        raise asaas.GatewayError("Pacote já creditado.")
    starts = now()
    if recurring:
        # Anchor the cycle on the due date, not on delivery/replay of the webhook.
        try:
            due = datetime.strptime(payment["dueDate"], "%Y-%m-%d").replace(tzinfo=asaas.BR)
        except (KeyError, TypeError, ValueError) as exc:
            raise asaas.GatewayError() from exc
        starts = due.astimezone(timezone.utc).replace(tzinfo=None)
        expires = offset_months(starts, 1)
        if not order.renews_at or expires >= order.renews_at:
            order.renews_at = expires
            if order.status != "cancelled":
                order.status = "active"
    else:
        expires = offset_months(starts, 12)
        order.status = "paid"
    db.session.add(Grant(order_id=order.id, environment=environment(), payment_id=payment_id,
                         quantity=order.credits, available=order.credits, status="paid",
                         starts_at=starts, expires_at=expires))


def receive(data):
    """Handle duplicate and out-of-order notifications using current gateway state."""
    event_id = data.get("id")
    event = data.get("event")
    if not isinstance(event_id, str) or not 1 <= len(event_id) <= 180 or not isinstance(event, str):
        raise ValueError("Evento inválido.")
    if len(event) > 80:
        raise ValueError("Evento inválido.")
    identity = {"environment": environment(), "event_id": event_id}
    if Notification.query.filter_by(**identity).first():
        return
    checkout = data.get("checkout") or {}
    payment = data.get("payment") or {}
    subscription = data.get("subscription") or {}
    if not all(isinstance(obj, dict) for obj in (checkout, payment, subscription)):
        raise ValueError("Evento inválido.")
    checkout_id = checkout.get("id") or payment.get("checkoutSession") or subscription.get("checkoutSession")
    sub_id = subscription.get("id") or payment.get("subscription")
    reference = checkout.get("externalReference") or payment.get("externalReference") or subscription.get("externalReference")
    order = _find(checkout_id, sub_id, payment.get("id"), reference)
    if not order:
        return  # other sales on the same Asaas account
    lock_account(order.organization_id)
    if Notification.query.filter_by(**identity).first():
        return
    db.session.refresh(order)
    if not order.checkout_id and checkout_id and order.status in ("creating", "uncertain"):
        order.checkout_id = asaas.identifier(checkout_id)
        order.status = "pending"
    if event.startswith("PAYMENT_"):
        verified = asaas.payment(payment.get("id"))
        _apply_payment(order, verified)
    elif event == "CHECKOUT_PAID" and checkout_id == order.checkout_id:
        if order.status in OPEN:
            order.status = "processing"
        payments = asaas.payments(order.checkout_id)
        if not payments:
            raise asaas.GatewayError()
        for item in payments:
            _apply_payment(order, item)
    elif event in ("CHECKOUT_EXPIRED", "CHECKOUT_CANCELED", "CHECKOUT_CANCELLED"):
        if checkout_id == order.checkout_id and order.status in OPEN and not order.subscription_id:
            order.status = "expired" if event == "CHECKOUT_EXPIRED" else "cancelled"
    elif event in ("SUBSCRIPTION_DELETED", "SUBSCRIPTION_INACTIVATED"):
        if sub_id and sub_id == order.subscription_id:
            order.status = "cancelled"
    db.session.add(Notification(**identity, event=event, received_at=now()))
    db.session.commit()


def summary(org, admin):
    env = environment()
    purchases = orders(org).order_by(Order.created_at.desc())
    current = purchases.filter(Order.code.in_(PLANS), Order.status.in_(ACTIVE)).first()
    if not current:
        current = purchases.filter(Order.code.in_(PLANS), Order.status == "cancelled",
                                   Order.renews_at > now()).first()
    pending = purchases.filter(Order.status.in_(OPEN)).first() if admin else None
    items = valid_grants(org, env)
    recent = grants(org, env).order_by(Grant.starts_at.desc()).limit(12).all()
    refs = {g.order_id for g in items + recent}
    purchases_by_id = {o.id: o for o in orders(org).filter(Order.id.in_(refs))} if refs else {}
    monthly = prepaid = 0
    for row in items:
        if purchases_by_id[row.order_id].code in PLANS:
            monthly += row.available
        else:
            prepaid += row.available
    usage = CreditUse.query.filter_by(organization_id=org)
    events = []
    if env == "production":
        for u in usage.order_by(CreditUse.created_at.desc()).limit(12):
            events.append(dict(id=str(u.id), date=local_date(u.created_at), label="Emissão de NF-e",
                               credits=-u.quantity if u.status != "released" else 0,
                               status={"held": "Em transmissão", "spent": "Autorizada",
                                       "released": "Reserva liberada"}[u.status]))
    for grant in recent:
        source = purchases_by_id[grant.order_id]
        paid = grant.status == "paid"
        label = ("Plano " if source.code in PLANS else "Pacote · ") + CATALOG[source.code]["name"]
        status = ("Válido até " if grant.expires_at > now() else "Vencido em ") + local_date(grant.expires_at)
        events.append(dict(id=str(grant.id), label=label, date=local_date(grant.starts_at),
                           credits=grant.quantity if paid else 0, status=status if paid else "Pagamento em revisão"))
    events.sort(key=lambda entry: entry["date"], reverse=True)
    return dict(
        organization_id=str(org), environment=env, checkout_enabled=selling(), enforced=enforce(),
        cost=current_app.config.get("BILLING_CREDIT_COST", 1), unit=current_app.config.get("BILLING_CREDIT_UNIT", "duimp"),
        balance=monthly + prepaid, monthly=monthly, prepaid=prepaid, history=events[:12],
        reserved=sum(u.quantity for u in usage.filter_by(status="held")) if env == "production" else 0,
        expires=local_date(items[0].expires_at) if items else None, catalog=list(CATALOG.values()),
        plan={**CATALOG[current.code], "credits": current.credits, "cents": current.cents, "id": str(current.id),
              "status": current.status, "renews": local_date(current.renews_at)} if current else None,
        pending={"id": str(pending.id), "code": pending.code, "can_sync": bool(pending.checkout_id), "url": asaas.link(pending)
                 if pending.checkout_id and pending.status == "pending" else None} if pending else None,
    )
