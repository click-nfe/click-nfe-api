"""Add official homologation and service-status routes without modifying production rows."""
import csv
from pathlib import Path
from urllib.parse import urlsplit

from alembic import op
import sqlalchemy as sa

revision = "634d29af41ce"
down_revision = "91c45e62a83f"
branch_labels = None
depends_on = None
CATALOG = Path(__file__).resolve().parents[1] / "data" / "nfe_authorizer_services_2026-12-10.csv"
URLS = ["hom_authorization_url", "hom_receipt_url", "hom_protocol_url", "hom_status_url", "production_status_url"]


def upgrade():
    with CATALOG.open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    if len(rows) != 11 or {r["authorizer"] for r in rows} != set("AM BA GO MG MS MT PE RS SP SVAN SVRS".split()):
        raise ValueError("Catálogo de homologação incompleto.")
    for row in rows:
        for field in URLS:
            uri = urlsplit(row[field])
            if uri.scheme != "https" or not uri.hostname or uri.username or uri.query or uri.fragment:
                raise ValueError(f"URL inválida: {row['authorizer']} {field}")
            if field.startswith("hom_") and uri.hostname == urlsplit(row["production_status_url"]).hostname:
                raise ValueError("Homologação não pode usar o host de produção.")
    table = op.create_table(
        "sefaz_authorizer_services",
        sa.Column("authorizer", sa.String(8), primary_key=True),
        *(sa.Column(key, sa.String(500), nullable=False) for key in URLS),
    )
    op.bulk_insert(table, rows)


def downgrade():
    op.drop_table("sefaz_authorizer_services")
