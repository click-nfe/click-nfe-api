"""Separate, disposable signing exercises. No draft, sequence or issuance changes."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "aa407964d5e0"
down_revision = "926a851ec5d4"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "sign_tests",
        sa.Column("created_by", UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("organization_id", UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("invite_id", UUID(as_uuid=True), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("code_mac", sa.String(64), nullable=False),
        sa.Column("xml_hash", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime, nullable=False),
        sa.Column("failures", sa.Integer, nullable=False),
        sa.Column("signed_at", sa.DateTime),
        sa.Column("signed_xml", sa.Text),
    )
    if op.get_bind().dialect.name == "postgresql":
        op.execute("ALTER TABLE sign_tests ENABLE ROW LEVEL SECURITY")


def downgrade():
    op.drop_table("sign_tests")
