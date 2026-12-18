"""Texto descritivo da NF-e. Não aplicar a códigos, chaves ou valores fiscais."""

import re
from unicodedata import normalize


TEXT_FIELDS = {
    "xContato": "Contato do responsável técnico",
    "xFant": "Nome fantasia do emitente",
    "xNome": "Nome / razão social",
    "natOp": "Natureza da operação",
    "xLgr": "Logradouro",
    "xCpl": "Complemento",
    "xBairro": "Bairro",
    "xMun": "Município",
    "xPais": "País",
    "xProd": "Descrição do produto",
    "xLocDesemb": "Local de desembaraço",
    "xEnder": "Endereço da transportadora",
    "esp": "Espécie do volume",
    "marca": "Marca do volume",
    "xPag": "Descrição do pagamento",
    "infAdProd": "Informações adicionais do produto",
    "infAdFisco": "Informações adicionais ao fisco",
    "infCpl": "Informações complementares",
}

# O tipo TString do leiaute aceita de U+0020 a U+00FF, sem espaço nas pontas.
# Só substituir equivalentes tipográficos; o XSD deve detectar os demais erros.
_TYPOGRAPHY = str.maketrans({
    **dict.fromkeys("‐‑‒–—―", "-"),
    **dict.fromkeys("‘’", "'"),
    **dict.fromkeys("“”", '"'),
    **dict.fromkeys("\u00a0\u2007\u202f\t\r\n", " "),
})


def xml_text(tag: str, value: str) -> str:
    if tag not in TEXT_FIELDS:
        return value
    text = normalize("NFC", value).replace("\r\n", " ").translate(_TYPOGRAPHY).strip(" ")
    if tag in ("xProd", "infAdProd"):
        # Resistência elétrica: não substituir símbolos em códigos ou nomes de modelos.
        text = re.sub(r"(?<=\d) *Ω(?!\w)", " OHMS", text)
        text = re.sub(r"(?<=\d)( *)μ(?=[a-zA-Z])", r"\1µ", text)
    return text


def product_prefix(text: str, limit: int) -> str:
    """Limite da sugestão importada. Nunca cortar texto digitado no editor."""
    prefix = text[:limit].rstrip()
    if len(text) > limit and len(prefix) == limit and not text[limit].isspace() and " " in prefix:
        return prefix.rsplit(" ", 1)[0]
    return prefix


def product_text(description, additional_info, *, legacy: bool) -> tuple[str, str | None]:
    """Mesmos textos para o editor, a validação e os dois tipos de XML."""
    name = str(description or "").strip()
    extra = str(additional_info or "").strip()
    # O normalizador antigo copiava os primeiros 500 caracteres, inclusive
    # o xProd. Reconhecer só esse recorte exato, antes de expandir as unidades.
    if legacy and 120 < len(extra) <= 500 and name == product_prefix(extra, 120):
        extra = extra[len(name):].lstrip()
    return xml_text("xProd", name), xml_text("infAdProd", extra) or None


def item_text_errors(name: str, extra: str | None) -> dict[str, str]:
    errors = {}
    for field, tag, text, limit in (
        ("description", "xProd", name, 120),
        ("additional_info", "infAdProd", extra or "", 500),
    ):
        label = TEXT_FIELDS[tag]
        if not text and field == "description":
            errors[field] = "Descrição do item é obrigatória."
        elif len(text) > limit:
            errors[field] = f"{label} ({tag}): {len(text)} caracteres. Máximo de {limit}."
        elif invalid := next((c for c in text if not " " <= c <= "ÿ" or "\x7f" <= c <= "\x9f"), None):
            errors[field] = f"{label} ({tag}): caractere não permitido {invalid!r} (U+{ord(invalid):04X})."
    return errors
