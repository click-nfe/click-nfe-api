"""Verify that the bundled authorizer snapshot is installed by Alembic in a test DB."""

from flask_migrate import upgrade

from app import create_app
from app.extensions import db
from app.models.sefaz_endpoint import SefazEndpoint


def test_sefaz_migration_loads_all_production_authorizers(tmp_path):
    class Config:
        TESTING = True
        SECRET_KEY = "sefaz-catalog-test"
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{tmp_path / 'sefaz.db'}"
        SQLALCHEMY_TRACK_MODIFICATIONS = False

    app = create_app(Config)
    with app.app_context():
        upgrade(revision="e62a7b9c104d")
        assert db.session.query(SefazEndpoint).count() == 27
        assert db.session.get(SefazEndpoint, "35").authorizer == "SP"
        assert db.session.get(SefazEndpoint, "23").authorizer == "SVRS"
        assert db.session.get(SefazEndpoint, "21").authorizer == "SVAN"


def test_new_catalog_resolves_27_states_and_retains_production_rows(tmp_path):
    from urllib.parse import urlsplit
    from flask_migrate import downgrade, stamp
    from sqlalchemy import inspect
    from app.services.nfe_sefaz import HomologationClient, SefazClient
    from app.models.sefaz_endpoint import SefazAuthorizerServices

    class Config:
        TESTING = True
        SECRET_KEY = "catalog-test"
        SQLALCHEMY_DATABASE_URI = f"sqlite:///{tmp_path / 'catalog.db'}"
        SQLALCHEMY_TRACK_MODIFICATIONS = False

    app = create_app(Config)
    with app.app_context():
        upgrade(revision="e62a7b9c104d")
        # Test this migration independently: the unrelated CIF revision uses PostgreSQL ALTER DEFAULT.
        upgrade(revision="f4b8c2d901ae")  # A migração de Admin requer a coluna de tags.
        stamp(revision="91c45e62a83f")
        upgrade(revision="5a7e91b2c4d6")
        # A local production adjustment must not be overwritten by the new seed.
        row = db.session.get(SefazEndpoint, "35")
        row.receipt_url = "https://sp.example.invalid/local"
        db.session.commit()
        upgrade()
        opts = {"NFE_SEFAZ_PRODUCTION_ENDPOINTS_JSON": '{"35":{"authorization":"https://prod.example.invalid/override"}}'}
        prod, hom = SefazClient.from_config(opts), HomologationClient.from_config(opts)
        assert len(prod.endpoints) == 27 and set(hom.endpoints) == set(prod.endpoints)
        assert prod.endpoint("35", "receipt") == "https://sp.example.invalid/local"
        assert prod.endpoint("35", "authorization") == "https://prod.example.invalid/override"
        assert db.session.query(SefazAuthorizerServices).count() == 12
        assert hom.endpoint("35", "authorization") == "https://homologacao.nfe.fazenda.sp.gov.br/ws/nfeautorizacao4.asmx"
        assert hom.endpoint("42", "authorization") == "https://nfe-homologacao.svrs.rs.gov.br/ws/NfeAutorizacao/NFeAutorizacao4.asmx"
        assert hom.endpoint("23", "receipt") == hom.endpoint("42", "receipt")
        assert "hom.sefazvirtual.fazenda.gov.br" in hom.endpoint("21", "protocol")
        for state in hom.endpoints:
            for op in ("authorization", "receipt", "protocol", "status"):
                assert urlsplit(hom.endpoint(state, op)).scheme == "https"
                assert urlsplit(hom.endpoint(state, op)).hostname != urlsplit(prod.endpoint(state, "protocol")).hostname
        assert hom.endpoint("41", "authorization") == "https://homologacao.nfe.sefa.pr.gov.br/nfe/NFeAutorizacao4"
        from app.services.nfe_sefaz import status_client
        for env, client, host in [
            ("homologacao", hom, "hnfe.fazenda.mg.gov.br"),
            ("producao", prod, "nfe.fazenda.mg.gov.br"),
        ]:
            base = f"https://{host}/nfe2/services/"
            assert status_client(opts, "31", env).endpoint("31", "status") == base + "NFeStatusServico4"
            assert client.endpoint("31", "authorization") == base + "NFeAutorizacao4"
            assert client.endpoint("31", "receipt") == base + "NFeRetAutorizacao4"
            assert client.endpoint("31", "protocol") == base + "NFeConsultaProtocolo4"
        for env, prefix in [("homologacao", "homologacao."), ("producao", "")]:
            assert status_client(opts, "41", env).endpoint("41", "status") == (
                f"https://{prefix}nfe.sefa.pr.gov.br/nfe/NFeStatusServico4"
            )
        result = app.test_cli_runner().invoke(args=["sefaz", "catalogo"])
        assert result.exit_code == 0, result.exception
        assert "SC (42) · SVRS" in result.output and "SP (35) · SP" in result.output
        assert "PR (41) · PR · produção: bloqueada" in result.output
        assert "responsável técnico" in result.output
        downgrade(revision="5a7e91b2c4d6")
        inspector = inspect(db.engine)
        assert not inspector.has_table("sefaz_authorizer_services")
        assert "certificate_cnpj" in {c["name"] for c in inspector.get_columns("fiscal_certificates")}
        assert db.session.get(SefazEndpoint, "35").receipt_url == "https://sp.example.invalid/local"
