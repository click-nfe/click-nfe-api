from datetime import datetime

from flask import Blueprint, Response, current_app, g, jsonify, request
from sqlalchemy.exc import IntegrityError

from app.auth import admin_required
from app.extensions import db
from app.models.nfe_issuance import NfeSignLink
from app.services import nfe_sign_links as links
from app.services.import_process import ImportNfeService
from app.services.nfe_danfe_preview import render_danfe_preview, DanfePreviewError
from app.services.nfe_link_certificates import sender_ready
from app.services.nfe_xsd_validator import NfeXsdConfigurationError

sign_link_bp = Blueprint("sign_links", __name__)


@sign_link_bp.after_request
def no_store(response):
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def body():
    if not request.is_json or not request.content_length or request.content_length > 32768:
        raise ValueError("Envie somente os dados solicitados em JSON.")
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        raise ValueError("Dados inválidos.")
    return payload


@sign_link_bp.route("/nfe-drafts/<uuid:draft_id>/sign-link", methods=["GET", "POST"])
@admin_required
def manage(draft_id):
    service = ImportNfeService(g.current_user)
    try:
        draft = service._lock_numbered_draft(draft_id)
        if request.method == "GET":
            result = dict(enabled=links.enabled(), pending=None,
                          transmission_ready=bool(sender_ready() and current_app.config.get("NFE_SIGN_LINK_TRANSMIT")),
                          signed=draft.status == "signed")
            row = links.pending(draft).filter(NfeSignLink.expires_at > datetime.utcnow()).first()
            if row and result["enabled"]:
                try:
                    links.current_xml(service, draft, row.xml_id)
                except ValueError:
                    pass
                else:
                    result["pending"] = links.describe(row)
            return jsonify(result)
        payload = body()
        if payload.get("action") == "create":
            result = links.issue(service, draft, payload.get("xml_id"))
        elif payload.get("action") == "revoke":
            row = links.pending(draft).first()
            if not row or str(row.id) != payload.get("id"):
                raise ValueError("O convite mudou. Atualize a página.")
            row.revoked_at = datetime.utcnow()
            result = {"revoked": True}
        else:
            raise ValueError("Ação inválida.")
        db.session.commit()
        return jsonify(result)
    except ValueError as exc:
        db.session.rollback()
        return jsonify(message=str(exc)), 409


@sign_link_bp.post("/sign-links/<any(review,preview,xml,complete):action>")
def external(action):
    try:
        data = body()
        fields = {"token", "code"}
        if action == "complete":
            fields.update(("cert", "signature"))
        if set(data) != fields:
            raise ValueError("Campos inválidos.")
        service, draft, xml, row = links.authorize(data)
        if action == "review":
            _, canonical = links.signing_input(xml)
            return jsonify(canonical=canonical.decode(), key=row.access_key,
                           version=xml.version_number, expires_at=row.expires_at.isoformat()+"Z")
        if action == "xml":
            return Response(xml.xml_content, mimetype="application/xml",
                            headers={"Content-Disposition": "attachment; filename=Previa-NFe.xml"})
        if action == "preview":
            return Response(render_danfe_preview(xml.xml_content), mimetype="application/pdf",
                            headers={"Content-Disposition": "attachment; filename=Previa-DANFE.pdf"})
        links.complete(service, draft, xml, row, data)
        db.session.commit()
        return jsonify(signed=True)
    except links.InvalidInvitation:
        db.session.rollback()
        return jsonify(message=links.INVALID), 403
    except (DanfePreviewError, NfeXsdConfigurationError, IntegrityError):
        db.session.rollback()
        return jsonify(message="Confira a situação da nota com o operador."), 409
    except ValueError as exc:
        db.session.rollback()
        return jsonify(message=str(exc)), 400
