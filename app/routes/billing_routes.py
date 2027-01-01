from hmac import compare_digest

from flask import Blueprint, current_app, g, jsonify, request
from sqlalchemy.exc import IntegrityError

from app.auth import admin_required, auth_required, has_admin_tag
from app.extensions import db
from app.services import asaas, billing
from .route_helpers import json_payload

billing_bp = Blueprint("billing", __name__, url_prefix="/billing")


@billing_bp.get("")
@auth_required
def overview():
    user = g.current_user
    return jsonify(billing.summary(user.organization_id, has_admin_tag(user))), 200, {"Cache-Control": "no-store"}


@billing_bp.post("")
@admin_required
def change():
    try:
        return jsonify(billing.change(g.current_user, json_payload()))
    except ValueError as exc:
        db.session.rollback()
        return jsonify(message=str(exc)), 409
    except asaas.GatewayError as exc:
        db.session.rollback()
        return jsonify(message=str(exc)), 503


@billing_bp.post("/asaas/webhook")
def webhook():
    token = request.headers.get("asaas-access-token", "")
    secret = current_app.config.get("ASAAS_WEBHOOK_TOKEN", "")
    if not asaas.configured() or not compare_digest(token.encode(), secret.encode()):
        return jsonify(error="unauthorized"), 401
    try:
        billing.receive(json_payload())
    except ValueError:
        db.session.rollback()
        return jsonify(error="invalid_event"), 400
    except (asaas.GatewayError, IntegrityError):
        db.session.rollback()
        return jsonify(error="billing_reconciliation_pending"), 503
    return jsonify(received=True)
