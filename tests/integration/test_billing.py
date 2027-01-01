from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app import create_app
from app.auth import generate_tokens
from app.extensions import db
from app.models import Organization, User
from app.models.billing import CreditUse, Grant
from app.models.import_process import ImportProcess
from app.services import asaas, billing


class Settings:
    TESTING = True
    SECRET_KEY = "local-test-only-billing-credentials"
    SQLALCHEMY_DATABASE_URI = "sqlite://"
    JWT_ACCESS_EXPIRES_SECONDS = 3600
    JWT_REFRESH_EXPIRES_SECONDS = 604800
    ASAAS_ENVIRONMENT = "sandbox"
    ASAAS_API_KEY = "test-only"
    ASAAS_WEBHOOK_TOKEN = "z" * 40
    BILLING_CHECKOUT_ENABLED = True


@pytest.fixture
def account(monkeypatch):
    app = create_app(Settings)
    with app.app_context():
        db.create_all()
        org = Organization(nome="Equipe Teste", slug="teste")
        db.session.add(org)
        db.session.flush()
        user = User(organization_id=org.id, nome="Teste", email="admin@example.invalid",
                    ativo=True, role="admin", access_tags=["admin"])
        user.set_password("test-only")
        db.session.add(user)
        db.session.commit()
        token = generate_tokens(user)["accessToken"]
        client = app.test_client()
        headers = {"Authorization": "Bearer " + token}
        calls = []
        responses = {}

        def gateway(method, path, **kwargs):
            calls.append((method, path, kwargs))
            if path == "/checkouts":
                return {"id": "checkout-" + str(len(calls))}
            if method == "DELETE":
                return {"deleted": True}
            return responses[path]

        monkeypatch.setattr(asaas, "request", gateway)

        def buy(code="five", **options):
            payload = dict(billing.CATALOG[code], action="checkout", organization_id=str(org.id))
            return client.post("/billing", headers=headers, json={**payload, **options})

        def notify(payment, event="PAYMENT_CONFIRMED", event_id=None):
            responses["/payments/" + payment["id"]] = payment
            return client.post("/billing/asaas/webhook", json={
                "payment": payment, "id": event_id or str(uuid4()), "event": event,
            }, headers={"asaas-access-token": Settings.ASAAS_WEBHOOK_TOKEN})

        def summary():
            return client.get("/billing", headers=headers).get_json()

        yield SimpleNamespace(**locals())


def test_admin_price_and_tenant_isolation(account):
    a = account
    assert a.client.get("/billing").status_code == 401
    assert a.client.post("/billing/asaas/webhook", json={}).status_code == 401
    assert a.buy(cents=1).status_code == 409
    assert a.buy(credits=1000).status_code == 409
    assert a.buy(organization_id=str(uuid4())).status_code == 409
    a.user.access_tags = []
    db.session.commit()
    assert a.buy().status_code == 403
    assert a.summary()["balance"] == 0
    assert not a.calls


def test_checkout_does_not_grant_until_verified_once(account):
    a = account
    assert a.buy().get_json()["url"].startswith("https://sandbox.asaas.com/")
    assert a.calls[0][2]["json"]["items"][0]["value"] == 249
    assert a.buy().status_code == 409 and len(a.calls) == 1
    assert a.summary()["balance"] == 0
    payment = dict(id="pay_111", checkoutSession="checkout-1", value=1, status="CONFIRMED")
    assert a.notify(payment).status_code == 503
    assert a.summary()["balance"] == 0
    payment.update(value=249)
    for _ in range(2):
        assert a.notify(payment, event_id="evt-1").status_code == 200
    payment.update(status="RECEIVED")
    assert a.notify(payment, "PAYMENT_RECEIVED").status_code == 200
    assert a.summary()["prepaid"] == 5 and Grant.query.count() == 1
    assert a.summary()["pending"] is None
    assert billing.summary(uuid4(), True)["balance"] == 0
    a.app.config["ASAAS_ENVIRONMENT"] = "production"
    assert a.summary()["balance"] == 0
    a.app.config["ASAAS_ENVIRONMENT"] = "sandbox"
    payment.update(status="REFUNDED")
    assert a.notify(payment, "PAYMENT_REFUNDED").status_code == 200
    assert a.summary()["balance"] == 0
    assert a.notify(payment, "PAYMENT_CONFIRMED").status_code == 200
    assert a.summary()["balance"] == 0


def test_card_plan_renewal_and_cancellation(account):
    a = account
    assert a.buy("team").status_code == 200
    data = a.calls[0][2]["json"]
    assert data["billingTypes"] == ["CREDIT_CARD"] and data["subscription"]["cycle"] == "MONTHLY"
    today = billing.local_date(billing.now())
    payment = dict(id="pay_first", subscription="sub_test", checkoutSession="checkout-1",
                   value=299, status="CONFIRMED", dueDate=today)
    assert a.notify(payment).status_code == 200
    assert a.summary()["monthly"] == 10
    assert a.buy("office").status_code == 409
    old = Grant.query.one()
    old.starts_at = billing.now() - timedelta(days=32)
    old.expires_at = billing.now() - timedelta(days=1)
    db.session.commit()
    assert a.summary()["balance"] == 0
    payment.update(id="pay_other", checkoutSession=None)
    assert a.notify(payment).status_code == 200
    assert a.summary()["monthly"] == 10
    assert a.client.post("/billing", headers=a.headers, json=dict(
        action="cancel", organization_id=str(a.org.id), order_id=a.summary()["plan"]["id"],
    )).status_code == 200
    assert a.calls[-1][:2] == ("DELETE", "/subscriptions/sub_test")
    assert a.summary()["plan"]["status"] == "cancelled" and a.summary()["balance"] == 10


def test_shared_duimp_reservation_and_only_first_authorization(account):
    a = account
    a.app.config.update(ASAAS_ENVIRONMENT="production")
    process = ImportProcess(organization_id=a.org.id, importer_id=uuid4(), reference_code="operation",
                            duimp_number="26BR0000000000-1", created_at=billing.now(), updated_at=billing.now())
    db.session.add(process)
    db.session.commit()
    issue = SimpleNamespace(id=uuid4(), organization_id=a.org.id, import_process_id=process.id,
                            importer_id=process.importer_id, access_key="35" + "0" * 42, status="signed")
    billing.reserve(issue)
    assert CreditUse.query.count() == 0
    a.app.config.update(BILLING_ENFORCE_CREDITS=True, BILLING_CREDIT_COST=2)
    with pytest.raises(billing.InsufficientCredits):
        billing.reserve(issue)
    assert a.buy().status_code == 200
    assert a.notify(dict(id="pay_test", checkoutSession="checkout-1", value=249, status="RECEIVED")).status_code == 200
    billing.reserve(issue)
    db.session.commit()
    assert a.summary()["balance"] == 3 and a.summary()["reserved"] == 2
    issue.status = "processing"
    billing.settle(issue)
    with pytest.raises(ValueError, match="aguarda"):
        billing.reserve(issue)
    issue.status = "rejected"
    billing.settle(issue)
    db.session.commit()
    assert a.summary()["balance"] == 5
    billing.reserve(issue)
    db.session.commit()
    a.app.config["BILLING_ENFORCE_CREDITS"] = False
    issue.status = "authorized"
    billing.settle(issue)
    db.session.commit()
    a.app.config["BILLING_ENFORCE_CREDITS"] = True
    issue.id = uuid4()
    issue.access_key = issue.access_key[:-1] + "2"
    billing.reserve(issue)
    assert a.summary()["reserved"] == 0 and a.summary()["balance"] == 3
    assert CreditUse.query.one().status == "spent"


def test_manual_sync_and_late_webhook_share_the_same_grant(account):
    a = account
    assert a.buy("single").status_code == 200
    query = dict(action="sync", organization_id=str(a.org.id), order_id=a.summary()["pending"]["id"])
    payment = dict(id="pay_late", checkoutSession="checkout-1", value=59, status="RECEIVED")
    a.responses["/payments"] = {"data": [payment]}
    result = a.client.post("/billing", headers=a.headers, json=query)
    assert result.get_json()["verified"]
    assert a.calls[-1][2]["params"] == {"checkoutSession": "checkout-1"}
    assert a.notify(payment, "PAYMENT_RECEIVED").status_code == 200
    assert a.summary()["balance"] == 1
    assert a.client.post("/billing", headers=a.headers, json=query).status_code == 409


def test_expired_order_and_disabled_purchases(account):
    a = account
    a.app.config["BILLING_CHECKOUT_ENABLED"] = False
    assert a.buy().status_code == 409
    a.app.config["BILLING_CHECKOUT_ENABLED"] = True
    a.buy()
    result = a.client.post("/billing/asaas/webhook", headers={"asaas-access-token": Settings.ASAAS_WEBHOOK_TOKEN},
                           json={"id": "evt-expired", "event": "CHECKOUT_EXPIRED", "checkout": {"id": "checkout-1"}})
    assert result.status_code == 200
    assert a.summary()["pending"] is None and a.summary()["balance"] == 0
    assert a.buy("single").status_code == 200
