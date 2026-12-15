"""Store the validated A1 holder separately from the NF-e issuer."""

from alembic import op
import sqlalchemy as sa

revision = "5a7e91b2c4d6"
down_revision = "91c45e62a83f"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "fiscal_certificates",
        sa.Column("certificate_cnpj", sa.String(14), nullable=True),
    )


def downgrade():
    op.drop_column("fiscal_certificates", "certificate_cnpj")
