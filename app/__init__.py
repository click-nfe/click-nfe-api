from flask import Flask, jsonify
from flask_cors import CORS
from marshmallow import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from .config import Config
from .extensions import db, migrate


def create_app(config_object=Config):
    app = Flask(__name__)
    app.config.from_object(config_object)

    if not app.config.get("SECRET_KEY"):
        raise RuntimeError(
            "SECRET_KEY é obrigatória. Copie .env.example para .env "
            "e defina uma chave segura."
        )

    CORS(
        app,
        resources={
            r"/*": {
                "origins": app.config.get(
                    "CORS_ORIGINS",
                    ["http://localhost:3000"],
                ),
            }
        },
        supports_credentials=app.config.get(
            "CORS_SUPPORTS_CREDENTIALS",
            True,
        ),
        allow_headers=["Content-Type", "Authorization"],
        methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    )

    db.init_app(app)
    migrate.init_app(app, db, compare_type=True)

    from .routes.sign_link_routes import sign_link_bp
    from .routes.sign_test_routes import sign_test_bp
    from .routes.auth_routes import auth_bp
    from .routes.user_routes import user_bp
    from .routes.client_routes import client_bp
    from .routes.organization_routes import organization_bp
    from .routes.client_fiscal_profile_routes import client_fiscal_profile_bp
    from .routes.fiscal_certificate_routes import fiscal_certificate_bp
    from .routes.import_process_routes import import_process_bp
    from .routes.nfe_draft_routes import nfe_draft_bp
    from .routes.nfe_number_sequence_routes import nfe_number_sequence_bp
    from .routes.provider_connection_routes import provider_connection_bp
    from .routes.nfe_automation_routes import (
        client_import_tax_rule_bp,
        nfe_context_bp,
    )
    from .routes.nfe_carrier_routes import nfe_carrier_bp
    from .routes.fiscal_reference_routes import fiscal_reference_bp
    from .dev_cli import dev_cli
    from .bootstrap_cli import bootstrap_admin
    from .sefaz_cli import cli as sefaz_cli
    from .fiscal_reference_cli import fiscal_reference_cli

    app.register_blueprint(sign_link_bp)
    app.register_blueprint(sign_test_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(user_bp)
    app.register_blueprint(client_bp)
    app.register_blueprint(organization_bp)
    app.register_blueprint(import_process_bp)
    app.register_blueprint(provider_connection_bp)
    app.register_blueprint(nfe_draft_bp)
    app.register_blueprint(client_fiscal_profile_bp)
    app.register_blueprint(fiscal_certificate_bp)
    app.register_blueprint(nfe_number_sequence_bp)
    app.register_blueprint(client_import_tax_rule_bp)
    app.register_blueprint(nfe_context_bp)
    app.register_blueprint(nfe_carrier_bp)
    app.register_blueprint(fiscal_reference_bp)
    app.cli.add_command(dev_cli)
    app.cli.add_command(bootstrap_admin)
    app.cli.add_command(sefaz_cli)
    app.cli.add_command(fiscal_reference_cli)

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/health/ready")
    def readiness():
        try:
            db.session.execute(text("SELECT 1"))
        except SQLAlchemyError:
            db.session.rollback()
            return {
                "status": "unavailable",
                "database": "unavailable",
            }, 503

        return {"status": "ok", "database": "ok"}

    @app.errorhandler(ValidationError)
    def handle_validation_error(err):
        return jsonify(
            {
                "error": "Validation error",
                "messages": err.messages,
            }
        ), 400

    return app
