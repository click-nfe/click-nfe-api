"""Inclui os serviços de teste e status do PR; preserva o cadastro de produção."""
import sqlalchemy as sa
from alembic import op

revision = "a7d14e03796c"
down_revision = "634d29af41ce"
branch_labels = None
depends_on = None

# https://sped.fazenda.pr.gov.br/NFe/Pagina/Enderecos-dos-ambientes-de-homologacao-e-producao-Versao-400
HOM = "https://homologacao.nfe.sefa.pr.gov.br/nfe/"
PR = {
    "authorizer": "PR",
    "hom_authorization_url": HOM + "NFeAutorizacao4",
    "hom_receipt_url": HOM + "NFeRetAutorizacao4",
    "hom_protocol_url": HOM + "NFeConsultaProtocolo4",
    "hom_status_url": HOM + "NFeStatusServico4",
    "production_status_url": "https://nfe.sefa.pr.gov.br/nfe/NFeStatusServico4",
}
services = sa.table("sefaz_authorizer_services", *(sa.column(k, sa.String) for k in PR))


def upgrade():
    conn = op.get_bind()
    if conn.scalar(sa.select(services.c.authorizer).where(services.c.authorizer == "PR")) is None:
        conn.execute(services.insert().values(**PR))


def downgrade():
    op.execute(services.delete().where(*(services.c[k] == v for k, v in PR.items())))
