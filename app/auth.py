from datetime import datetime, timedelta
from functools import wraps
from uuid import UUID, uuid4

import jwt
from flask import current_app, g, jsonify, request

from .extensions import db
from .models import RefreshToken, User


ACCESS_TAGS = ("clientes", "processos", "emissao", "configuracoes", "admin")


def has_admin_tag(user) -> bool:
    tags = getattr(user, "access_tags", None)
    return isinstance(tags, list) and "admin" in tags


def required_access_tag(path: str, method: str) -> str | None:
    if path.startswith("/import-processes"):
        if any(part in path for part in ("/nfe-", "/item-classifications", "/simplified-prepare")):
            return "emissao"
        return "processos|emissao" if method in {"GET", "HEAD"} else "processos"
    if path.startswith("/nfe-drafts"):
        return "emissao"
    if path.startswith("/nfe-carriers"):
        return "emissao"
    if path.startswith("/external-provider-connections"):
        return "processos"
    if path.startswith("/clients"):
        if method in {"GET", "HEAD"}:
            return "clientes|processos|emissao"
        return "clientes"
    # O indicador no cabeçalho só informa a disponibilidade pública do serviço.
    if path == "/organizations/me/integrations/portal-unico/availability" and method in {"GET", "HEAD"}:
        return None
    if path.startswith("/organizations/me/integrations"):
        return "configuracoes"
    return None


def serialize_identity(identity) -> dict:
    return {
        "id": str(identity.id),
        "nome": identity.nome,
        "email": identity.email,
        "role": "admin" if has_admin_tag(identity) else "user",
        "setor": identity.setor,
        "tipo": "user",
        "organizationId": str(identity.organization_id) if identity.organization_id else None,
        "access_tags": list(ACCESS_TAGS) if has_admin_tag(identity) else list(identity.access_tags or []),
    }


def resolve_identity(principal_id: str):
    try:
        identity_id = UUID(str(principal_id))
    except (TypeError, ValueError, AttributeError):
        return None
    return db.session.get(User, identity_id)


def _jwt_payload(identity, principal_type: str, token_type: str, expires_in: int) -> dict:
    now = datetime.utcnow()
    return {
        "sub": str(identity.id),
        "email": identity.email,
        "role": "admin" if has_admin_tag(identity) else "user",
        "principal_type": principal_type,
        "type": token_type,
        "jti": str(uuid4()),
        "iat": now,
        "exp": now + timedelta(seconds=expires_in),
    }


def generate_tokens(identity, principal_type: str = "user") -> dict:
    access_expires = current_app.config["JWT_ACCESS_EXPIRES_SECONDS"]
    refresh_expires = current_app.config["JWT_REFRESH_EXPIRES_SECONDS"]

    access_token = jwt.encode(
        _jwt_payload(identity, principal_type, "access", access_expires),
        current_app.config["SECRET_KEY"],
        algorithm="HS256",
    )
    refresh_token = jwt.encode(
        _jwt_payload(identity, principal_type, "refresh", refresh_expires),
        current_app.config["SECRET_KEY"],
        algorithm="HS256",
    )

    db.session.add(
        RefreshToken(
            user_id=identity.id,
            token=refresh_token,
            expires_at=datetime.utcnow() + timedelta(seconds=refresh_expires),
        )
    )
    db.session.commit()

    return {"accessToken": access_token, "refreshToken": refresh_token, "expiresIn": access_expires}


def decode_token(token: str) -> dict:
    return jwt.decode(token, current_app.config["SECRET_KEY"], algorithms=["HS256"])


def auth_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        header = request.headers.get("Authorization", "")
        if not header.startswith("Bearer "):
            return jsonify({"error": "Missing Bearer token"}), 401

        token = header.split(" ", 1)[1].strip()
        try:
            payload = decode_token(token)
        except jwt.PyJWTError:
            return jsonify({"error": "Invalid token"}), 401

        if payload.get("type") != "access":
            return jsonify({"error": "Invalid access token"}), 401

        identity = resolve_identity(payload["sub"])
        if not identity or not identity.ativo:
            return jsonify({"error": "User not found or inactive"}), 401
        if not identity.organization_id or not identity.organization:
            return jsonify(
                {
                    "error": "organization_required",
                    "message": "O usuário precisa estar vinculado a uma organização.",
                }
            ), 403
        if not identity.organization.ativo:
            return jsonify(
                {
                    "error": "organization_inactive",
                    "message": "A organização do usuário está inativa.",
                }
            ), 403

        required = required_access_tag(request.path, request.method)
        if not has_admin_tag(identity) and required and not set(required.split("|")) & set(identity.access_tags or []):
            return jsonify({
                "error": "access_tag_required",
                "message": "Seu usuário não possui a tag de acesso necessária para esta operação.",
                "required_tags": required.split("|"),
            }), 403

        g.current_user = identity
        g.current_user_type = "admin" if has_admin_tag(identity) else "user"
        g.current_identity = serialize_identity(identity)
        return fn(*args, **kwargs)

    return wrapper


def admin_required(fn):
    @wraps(fn)
    @auth_required
    def wrapper(*args, **kwargs):
        if not has_admin_tag(g.current_user):
            return jsonify({"error": "Forbidden"}), 403
        return fn(*args, **kwargs)

    return wrapper
