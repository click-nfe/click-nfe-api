"""Separate real and sandbox purchases; one grant per Asaas payment."""

from sqlalchemy import Column, DateTime, ForeignKey, Integer, JSON, String, UniqueConstraint, CheckConstraint
from sqlalchemy.dialects.postgresql import UUID

from app.extensions import Base
from app.models.utils import uuid_pk


class Order(Base):
    __tablename__ = "billing_orders"
    id = uuid_pk()
    organization_id = Column(UUID(as_uuid=True), ForeignKey("organizations.id"), nullable=False, index=True)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    environment = Column(String(12), nullable=False)
    code = Column(String(24), nullable=False)
    credits = Column(Integer, nullable=False)
    cents = Column(Integer, nullable=False)
    checkout_id = Column(String(100))
    subscription_id = Column(String(100))
    status = Column(String(24), nullable=False)
    created_at = Column(DateTime, nullable=False)
    renews_at = Column(DateTime)
    __table_args__ = (
        UniqueConstraint("environment", "checkout_id", name="uq_order_checkout"),
        UniqueConstraint("environment", "subscription_id", name="uq_order_subscription"),
    )


class Grant(Base):
    __tablename__ = "billing_grants"
    id = uuid_pk()
    order_id = Column(UUID(as_uuid=True), ForeignKey("billing_orders.id"), nullable=False, index=True)
    environment = Column(String(12), nullable=False)
    payment_id = Column(String(100), nullable=False)
    status = Column(String(16), nullable=False)
    quantity = Column(Integer, nullable=False)
    available = Column(Integer, nullable=False)
    starts_at = Column(DateTime, nullable=False)
    expires_at = Column(DateTime, nullable=False)
    __table_args__ = (
        UniqueConstraint("environment", "payment_id", name="uq_billing_payment"),
        CheckConstraint("available >= 0 AND available <= quantity", name="ck_grant_available"),
    )


class CreditUse(Base):
    __tablename__ = "billing_uses"
    id = uuid_pk()
    organization_id = Column(UUID(as_uuid=True), ForeignKey("organizations.id"), nullable=False, index=True)
    issuance_id = Column(UUID(as_uuid=True), ForeignKey("nfe_issuances.id"), nullable=False, index=True)
    scope = Column(String(110), nullable=False)
    status = Column(String(12), nullable=False)
    quantity = Column(Integer, nullable=False)
    allocation = Column(JSON, nullable=False)
    created_at = Column(DateTime, nullable=False)
    __table_args__ = (UniqueConstraint("organization_id", "scope", name="uq_billing_scope"),)


class Notification(Base):
    __tablename__ = "billing_notifications"
    environment = Column(String(12), primary_key=True)
    event_id = Column(String(180), primary_key=True)
    event = Column(String(80), nullable=False)
    received_at = Column(DateTime, nullable=False)
