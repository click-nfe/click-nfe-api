"""Grupo ZD da NF-e. O segredo da fornecedora não faz parte do payload do cliente."""
import base64
import hashlib
import json
import re

from flask import current_app, has_app_context

from app.cnpj import is_valid_cnpj, normalize_cnpj
from .nfe_xml_text import xml_text

# NT 2018.005, ZD01-10. A UF é a do emitente, não a do desembaraço.
REQUIRED = {"13": "AM", "17": "TO", "26": "PE", "41": "PR", "42": "SC", "50": "MS"}
NS = "{http://www.portalfiscal.inf.br/nfe}"


class TechnicalContactError(ValueError):
    pass


def _settings():
    raw = current_app.config.get("NFE_RESP_TEC_JSON") if has_app_context() else None
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        raise TechnicalContactError("Configuração do responsável técnico inválida.") from None
    if not isinstance(data, dict) or not all(isinstance(v, str) for v in data.values()):
        raise TechnicalContactError("Dados do responsável técnico devem ser textos.")
    return data


def production_service():
    return has_app_context() and (
        current_app.config.get("APP_ENV") == "production"
        or current_app.config.get("NFE_SEFAZ_TRANSMISSION_ENABLED")
    )


def fields(state, key, *, required=True):
    """Somente uma prévia local, sem transmissão habilitada, pode omitir o grupo."""
    if state not in REQUIRED:
        return {}
    data = _settings()
    if not data and not required and not production_service():
        return {}
    result = {
        "CNPJ": normalize_cnpj(data.get("cnpj")),
        "xContato": xml_text("xContato", data.get("contato", "").strip()),
        "email": data.get("email", "").strip(),
        "fone": data.get("fone", "").strip(),
    }
    if not (is_valid_cnpj(result["CNPJ"]) and 2 <= len(result["xContato"]) <= 60
            and 6 <= len(result["email"]) <= 60 and re.fullmatch(r"[^@\s]+@[^@\s]+", result["email"])
            and re.fullmatch(r"[0-9]{6,14}", result["fone"])):
        raise TechnicalContactError(
            f"{REQUIRED[state]}: configure CNPJ, contato, e-mail e telefone do responsável técnico da Click."
        )
    if state == "41":
        identifier, token = data.get("id_csrt", ""), data.get("csrt", "")
        if not identifier and not token and not required and not production_service():
            return result
        if not re.fullmatch(r"[0-9]{2}", identifier) or not re.fullmatch(r"[a-zA-Z0-9]{16,36}", token):
            raise TechnicalContactError("Paraná: configure o identificador de dois dígitos e o CSRT da fornecedora.")
        if key:
            # Receita/PR: SHA-1 binário do CSRT seguido da chave, depois Base64.
            digest = hashlib.sha1((token + key).encode("ascii")).digest()
            result.update(idCSRT=identifier, hashCSRT=base64.b64encode(digest).decode("ascii"))
    return result


def validate_group(inf, state, key):
    if state not in REQUIRED:
        return
    expected = fields(state, key)
    groups = inf.findall(NS + "infRespTec")
    if len(groups) != 1 or [(child.tag, child.text) for child in groups[0]] != [
        (NS + tag, value) for tag, value in expected.items()
    ]:
        raise TechnicalContactError(
            f"{REQUIRED[state]}: responsável técnico ou CSRT divergente. Gere o XML e assine novamente."
        )
