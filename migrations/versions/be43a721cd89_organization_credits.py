"""Organization credit orders, confirmed payments and fiscal reservations."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID


revision = "be43a721cd89"
down_revision = "d635e04971ad"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "billing_orders",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("organization_id", UUID(as_uuid=True), sa.ForeignKey("organizations.id"), nullable=False, index=True),
        sa.Column("user_id", UUID(as_uuid=True), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("environment", sa.String(12), nullable=False),
        sa.Column("code", sa.String(24), nullable=False),
        sa.Column("credits", sa.Integer, nullable=False),
        sa.Column("cents", sa.Integer, nullable=False),
        sa.Column("checkout_id", sa.String(100)),
        sa.Column("subscription_id", sa.String(100)),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("renews_at", sa.DateTime),
        sa.UniqueConstraint("environment", "checkout_id", name="uq_order_checkout"),
        sa.UniqueConstraint("environment", "subscription_id", name="uq_order_subscription"),
    )
    op.create_table(
        "billing_grants",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("order_id", UUID(as_uuid=True), sa.ForeignKey("billing_orders.id"), nullable=False, index=True),
        sa.Column("environment", sa.String(12), nullable=False),
        sa.Column("payment_id", sa.String(100), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("quantity", sa.Integer, nullable=False),
        sa.Column("available", sa.Integer, nullable=False),
        sa.Column("starts_at", sa.DateTime, nullable=False),
        sa.Column("expires_at", sa.DateTime, nullable=False),
        sa.UniqueConstraint("environment", "payment_id", name="uq_billing_payment"),
        sa.CheckConstraint("available >= 0 AND available <= quantity", name="ck_grant_available"),
    )
    op.create_table(
        "billing_uses",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("organization_id", UUID(as_uuid=True), sa.ForeignKey("organizations.id"), nullable=False, index=True),
        sa.Column("issuance_id", UUID(as_uuid=True), sa.ForeignKey("nfe_issuances.id"), nullable=False, index=True),
        sa.Column("scope", sa.String(110), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("quantity", sa.Integer, nullable=False),
        sa.Column("allocation", sa.JSON, nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.UniqueConstraint("organization_id", "scope", name="uq_billing_scope"),
    )
    op.create_table(
        "billing_notifications",
        sa.Column("environment", sa.String(12), primary_key=True),
        sa.Column("event_id", sa.String(180), primary_key=True),
        sa.Column("event", sa.String(80), nullable=False),
        sa.Column("received_at", sa.DateTime, nullable=False),
    )


def downgrade():
    op.drop_table("billing_notifications")
    op.drop_table("billing_uses")
    op.drop_table("billing_grants")
    op.drop_table("billing_orders")
