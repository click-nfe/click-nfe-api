"""Store a compact company logo and grant the admin tag to existing administrators."""

from alembic import op
import sqlalchemy as sa


revision = "ca91314e5eb8"
down_revision = "a7d14e03796c"
branch_labels = None
depends_on = None

users = sa.table(
    "users", sa.column("id", sa.Uuid), sa.column("role", sa.String),
    sa.column("access_tags", sa.JSON),
)


def _admin_tag(enabled):
    conn = op.get_bind()
    for user in conn.execute(sa.select(users)).mappings().all():
        tags = [tag for tag in (user["access_tags"] or []) if tag != "admin"]
        if enabled and user["role"] == "admin":
            tags.append("admin")
        if tags != user["access_tags"]:
            conn.execute(users.update().where(users.c.id == user["id"]).values(access_tags=tags))


def upgrade():
    op.add_column("organizations", sa.Column("logo_url", sa.Text(), nullable=True))
    _admin_tag(True)


def downgrade():
    _admin_tag(False)
    op.drop_column("organizations", "logo_url")
