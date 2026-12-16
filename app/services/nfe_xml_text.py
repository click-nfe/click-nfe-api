"""Texto descritivo da NF-e. Não aplicar a códigos, chaves ou valores fiscais."""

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
    return normalize("NFC", value).replace("\r\n", " ").translate(_TYPOGRAPHY).strip(" ")
