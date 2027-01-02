"""Bind a disposable exercise to a pilot; keep previous tests in demo mode."""
import sqlalchemy as sa
from alembic import op

revision = "4be812856f13"
down_revision = "aa407964d5e0"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("sign_tests") as table:
        table.add_column(sa.Column("pilot_cnpj", sa.String(14), nullable=True))
        table.create_check_constraint("ck_sign_tests_a1_ephemeral", "pilot_cnpj IS NULL OR signed_xml IS NULL")


def downgrade():
    # Never reinterpret a pilot as a self-signed demonstration.
    op.execute("DELETE FROM sign_tests WHERE pilot_cnpj IS NOT NULL")
    with op.batch_alter_table("sign_tests") as table:
        table.drop_constraint("ck_sign_tests_a1_ephemeral", type_="check")
        table.drop_column("pilot_cnpj")
