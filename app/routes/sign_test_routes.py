from flask import Blueprint, Response, current_app, g, jsonify, request
from sqlalchemy.exc import IntegrityError

from app.auth import admin_required
from app.extensions import db
from app.models.sign_test import SignTest
from app.routes.sign_link_routes import body, no_store
from app.services import nfe_sign_links as links, sign_test as lab
from app.services.icp_storage import public_summary
from app.services.nfe_danfe_preview import render_danfe_preview
from app.services.nfe_xsd_validator import NfeXsdConfigurationError
from app.services.sign_test_candidates import inventory

sign_test_bp = Blueprint("sign_test", __name__, url_prefix="/sign-test")
sign_test_bp.after_request(no_store)


def file(content, name, mime="application/xml"):
    return Response(content, mimetype=mime, headers={"Content-Disposition": "attachment; filename=" + name})


@sign_test_bp.get("/candidates")
@admin_required
def candidates():
    if not lab.allowed(g.current_user):
        return jsonify(message="Consulta indisponível."), 403
    return jsonify(inventory(g.current_user.organization_id))


@sign_test_bp.route("/manage", methods=["GET", "POST"])
@admin_required
def manage():
    user = g.current_user
    if not lab.allowed(user):
        return jsonify(enabled=False), 200 if request.method == "GET" else 403
    query = SignTest.query.filter_by(created_by=user.id, organization_id=user.organization_id)
    if request.method == "GET":
        row = lab.state(query.first())
        ready = lab.icp_available()
        return jsonify(enabled=True, invite=row, icp_ready=ready, supports_a1_test=True, supports_candidates=True,
                       icp=public_summary(current_app) if ready else None)
    try:
        data = body()
        row = query.with_for_update().first()
        a1 = data.get("action") == "create_a1"
        fields = {"action", "id", "cnpj"} if a1 else {"action", "id"}
        if set(data) != fields or data["id"] != (str(row.invite_id) if row else None):
            raise ValueError("O ensaio mudou. Atualize a página antes de continuar.")
        if a1 and not (row and row.signed_at):
            if not isinstance(data["cnpj"], str):
                raise ValueError("Informe o CNPJ do piloto.")
            result = lab.issue(user, row, pilot_cnpj=data["cnpj"])
        elif data["action"] == "create" and not (row and row.signed_at):
            result = lab.issue(user, row)
        elif row and (data["action"] == "clear" or (data["action"] == "revoke" and not row.signed_at)):
            db.session.delete(row)
            result = {"invite": None}
        elif row and not row.pilot_cnpj and data["action"] == "download" and row.signed_at and row.signed_xml:
            return file(row.signed_xml, "Teste-Click-assinado.xml")
        else:
            raise ValueError("Ação indisponível para esse ensaio.")
        db.session.commit()
        return jsonify(result)
    except ValueError as exc:
        db.session.rollback()
        return jsonify(message=str(exc)), 409
    except (IntegrityError, NfeXsdConfigurationError):
        db.session.rollback()
        return jsonify(message="Confira o ensaio e atualize a página."), 409


@sign_test_bp.post("/<any(review,preview,xml,complete):action>")
def visitor(action):
    try:
        data = body()
        fields = {"token", "code", "cert", "signature"} if action == "complete" else {"token", "code"}
        if set(data) != fields:
            raise ValueError("Campos inválidos.")
        row, xml = lab.authorize(data)
        if action == "review":
            if row.pilot_cnpj and not lab.icp_available():
                raise ValueError("Listas da ICP-Brasil indisponíveis. Aguarde a atualização.")
            _, canonical = links.signing_input(xml)
            return jsonify(canonical=canonical.decode(), key=xml.access_key, version=1,
                           mode="a1" if row.pilot_cnpj else "demo",
                           expires_at=row.expires_at.isoformat()+"Z")
        if action == "preview":
            return file(render_danfe_preview(xml.xml_content, rehearsal=True), "Teste-DANFE.pdf", "application/pdf")
        if action == "xml":
            return file(xml.xml_content, "Teste-NFe.xml")
        lab.complete(row, xml, data)
        db.session.commit()
        return jsonify(signed=True)
    except links.InvalidInvitation:
        db.session.rollback()
        return jsonify(message=links.INVALID), 403
    except (NfeXsdConfigurationError, IntegrityError):
        db.session.rollback()
        return jsonify(message="Confira o ensaio com o operador."), 409
    except ValueError as exc:
        db.session.rollback()
        return jsonify(message=str(exc)), 400
