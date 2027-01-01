"""Single-use NF-e signature invitations and associated transport identity."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "926a851ec5d4"
down_revision = "d635e04971ad"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "nfe_sign_links",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("organization_id", UUID(as_uuid=True), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("importer_id", UUID(as_uuid=True), sa.ForeignKey("clients.id"), nullable=False),
        sa.Column("draft_id", UUID(as_uuid=True), sa.ForeignKey("nfe_drafts.id"), nullable=False, index=True),
        sa.Column("xml_id", UUID(as_uuid=True), sa.ForeignKey("nfe_xml_versions.id"), nullable=False),
        sa.Column("created_by", UUID(as_uuid=True), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("issuance_id", UUID(as_uuid=True), sa.ForeignKey("nfe_issuances.id"), unique=True),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("code_mac", sa.String(64), nullable=False),
        sa.Column("access_key", sa.String(44), nullable=False),
        sa.Column("xml_hash", sa.String(64), nullable=False),
        sa.Column("signed_hash", sa.String(64)),
        sa.Column("sender_cnpj", sa.String(14)),
        sa.Column("failures", sa.Integer, nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("expires_at", sa.DateTime, nullable=False),
        sa.Column("revoked_at", sa.DateTime),
        sa.Column("signed_at", sa.DateTime),
    )


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM nfe_sign_links WHERE issuance_id IS NOT NULL LIMIT 1")).first():
        raise RuntimeError("Há assinaturas por link. Preserve o histórico e desative o recurso pela configuração.")
    op.drop_table("nfe_sign_links")
