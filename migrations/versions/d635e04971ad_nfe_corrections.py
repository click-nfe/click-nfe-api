"""Separate NF-e correction events from the immutable authorized XML."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = "d635e04971ad"
down_revision = "ca91314e5eb8"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "nfe_corrections",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("nfe_issuance_id", UUID(as_uuid=True), sa.ForeignKey("nfe_issuances.id"), nullable=False),
        sa.Column("actor_user_id", UUID(as_uuid=True), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("certificate_id", UUID(as_uuid=True), sa.ForeignKey("fiscal_certificates.id"), nullable=False),
        sa.Column("sequence", sa.Integer, nullable=False),
        sa.Column("correction", sa.Text, nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("code", sa.String(8)),
        sa.Column("message", sa.Text),
        sa.Column("protocol", sa.String(20)),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("registered_at", sa.String(32)),
        sa.Column("signed_xml", sa.Text, nullable=False),
        sa.Column("response_xml", sa.Text),
        sa.Column("processed_xml", sa.Text),
        sa.CheckConstraint("sequence BETWEEN 1 AND 20", name="ck_cce_sequence"),
        sa.CheckConstraint("status IN ('pending','registered','rejected')", name="ck_cce_status"),
    )
    active = sa.text("status != 'rejected'")
    op.create_index("uq_cce_active", "nfe_corrections", ["nfe_issuance_id", "sequence"],
                    unique=True, postgresql_where=active, sqlite_where=active)


def downgrade():
    op.drop_table("nfe_corrections")
