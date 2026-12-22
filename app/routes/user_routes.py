from flask import Blueprint, abort, g, jsonify

from ..auth import ACCESS_TAGS, admin_required, auth_required, has_admin_tag
from ..extensions import db
from ..models import Organization, User
from ..schemas import UserSchema
from .route_helpers import json_payload, uuid_or_404

user_bp = Blueprint("users", __name__, url_prefix="/users")
user_schema = UserSchema()


def _user_query_for_current_organization():
    return User.query.filter(User.organization_id == g.current_user.organization_id)


def _lock_user_changes():
    # Serialize changes per tenant, then recheck the actor. Together with the
    # self-lockout check, two admins cannot deactivate/demote each other at once.
    Organization.query.filter_by(id=g.current_user.organization_id).with_for_update().one()
    db.session.refresh(g.current_user)
    if not g.current_user.ativo or not has_admin_tag(g.current_user):
        abort(403)


def _validate_user(payload, *, creating=False, existing=None):
    if "role" in payload:
        return None, "Use as tags de acesso para definir as permissões."
    nome = payload.get("nome", existing.nome if existing else None)
    email = payload.get("email", existing.email if existing else None)
    tags = payload.get("access_tags", existing.access_tags if existing else [])
    password = payload.get("password")
    if not isinstance(nome, str) or not nome.strip() or len(nome.strip()) > 255:
        return None, "Informe o nome (até 255 caracteres)."
    if not isinstance(email, str) or "@" not in email or len(email.strip()) > 255:
        return None, "Informe um email válido."
    if not isinstance(tags, list) or any(not isinstance(tag, str) or tag not in ACCESS_TAGS for tag in tags):
        return None, "Selecione apenas tags de acesso disponíveis."
    if not tags:
        return None, "Selecione pelo menos uma tag de acesso."
    if creating and (not isinstance(password, str) or len(password) < 8):
        return None, "A senha inicial deve conter ao menos 8 caracteres."
    if password is not None and (not isinstance(password, str) or (password and len(password) < 8)):
        return None, "A nova senha deve conter ao menos 8 caracteres."
    setor = payload.get("setor", existing.setor if existing else None)
    if setor is not None and (not isinstance(setor, str) or len(setor) > 255):
        return None, "Setor inválido."
    ativo = payload.get("ativo", existing.ativo if existing else True)
    if not isinstance(ativo, bool):
        return None, "Estado do usuário inválido."
    # Maintain the legacy column for older readers. Only access_tags grants access.
    return dict(nome=nome.strip(), email=email.strip().lower(), role="admin" if "admin" in tags else "user",
                access_tags=list(dict.fromkeys(tags)),
                setor=setor.strip() or None if isinstance(setor, str) else None, ativo=ativo), None


def _email_in_use(email, excluding=None):
    query = User.query.filter(db.func.lower(User.email) == email)
    if excluding:
        query = query.filter(User.id != excluding)
    return query.first() is not None


@user_bp.get("")
@admin_required
def list_users():
    users = _user_query_for_current_organization().order_by(User.nome.asc()).all()
    return jsonify(UserSchema(many=True).dump(users))


@user_bp.get("/responsibles")
@auth_required
def list_responsibles():
    users = _user_query_for_current_organization().filter(User.ativo.is_(True)).order_by(User.nome.asc()).all()
    return jsonify([{"id": user.id, "nome": user.nome, "email": user.email,
                     "role": user.role, "setor": user.setor} for user in users])


@user_bp.post("")
@admin_required
def create_user():
    _lock_user_changes()
    values, error = _validate_user(json_payload(), creating=True)
    if error:
        return jsonify({"error": "validation_error", "message": error}), 400
    if _email_in_use(values["email"]):
        return jsonify({"error": "email_in_use", "message": "Email já está em uso."}), 409
    user = User(**values, organization_id=g.current_user.organization_id)
    user.set_password(json_payload()["password"])
    db.session.add(user)
    db.session.commit()
    return jsonify({"ok": True, "data": user_schema.dump(user)}), 201


@user_bp.put("/user/<user_id>")
@admin_required
def update_user(user_id: str):
    _lock_user_changes()
    user = _user_query_for_current_organization().populate_existing().filter(User.id == uuid_or_404(user_id)).first_or_404()
    payload = json_payload()
    values, error = _validate_user(payload, existing=user)
    if error:
        return jsonify({"error": "validation_error", "message": error}), 400
    if user.id == g.current_user.id and ("admin" not in values["access_tags"] or not values["ativo"]):
        return jsonify({"error": "self_lockout", "message": "Não é possível remover seu próprio acesso administrativo."}), 409
    if _email_in_use(values["email"], user.id):
        return jsonify({"error": "email_in_use", "message": "Email já está em uso."}), 409
    for field, value in values.items():
        setattr(user, field, value)
    if payload.get("password"):
        user.set_password(payload["password"])
    db.session.commit()
    return jsonify({"ok": True, "data": user_schema.dump(user)})


@user_bp.delete("/user/<user_id>")
@admin_required
def delete_user(user_id: str):
    _lock_user_changes()
    user = _user_query_for_current_organization().populate_existing().filter(User.id == uuid_or_404(user_id)).first_or_404()
    if user.id == g.current_user.id:
        return jsonify({"error": "self_lockout", "message": "Não é possível desativar seu próprio usuário."}), 409
    user.ativo = False
    db.session.commit()
    return "", 204
