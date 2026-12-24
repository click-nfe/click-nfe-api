"""Fiscal data is scoped to the exporter identity of the captured DUIMP items."""
import re
from copy import deepcopy

from marshmallow import ValidationError

ADDRESS = {"street": "logradouro", "number": "numero", "complement": "complemento",
           "district": "bairro", "city_name": "municipio"}
LIMITS = {"name": (2, 60), "foreign_id": (0, 20), "country_name": (2, 60),
          "country_code": (4, 4), "country_iso_alpha_2": (2, 2),
          **{key: (2 if key in ("street", "district", "city_name") else 1, 60) for key in ADDRESS}}


def foreign_address(address):
    """Use the NF-e municipality without losing the city in the captured address."""
    result = {"street": address} if isinstance(address, str) else dict(address or {})
    city = str(result.get("city_name") or result.get("municipio") or result.get("nomeCidade") or "").strip()
    complement = str(result.get("complement") or result.get("complemento") or "").strip()
    if city and city.upper() != "EXTERIOR":
        # Compare whole words so e.g. Yorktown does not suppress York.
        pattern = r"(?<!\w)" + r"\s+".join(map(re.escape, city.split())) + r"(?!\w)"
        if not re.search(pattern, complement, re.IGNORECASE):
            complement = f"{complement} - {city}" if complement else city
    result["city_name"] = "EXTERIOR"
    result["complement"] = complement or None
    return result


def identity(row, code=None):
    for prefix, value in (
        ("code", code or row.get("code") or row.get("codigo")),
        ("foreign_id", row.get("foreign_tax_id") or row.get("foreign_id") or row.get("tin")),
        ("name", row.get("name") or row.get("legal_name") or row.get("razaoSocial")),
    ):
        if value and str(value).strip():
            text = str(value).strip()
            return f"{prefix}:{text.upper() if prefix == 'name' else text}"
    return "single:default"


def item_identity(item, normalized, *, ambiguous=False):
    row = item.get("exporter") or {}
    key = identity(row, item.get("exporter_code"))
    if key == "single:default":
        roster = normalized.get("foreign_suppliers") or []
        if not ambiguous and len(normalized.get("exporter_contexts") or {}) <= 1 and len(roster) <= 1:
            key = identity((roster or [normalized.get("captured_supplier", normalized.get("foreign_supplier")) or {}])[0],
                           normalized.get("exporter_code"))
    return key


def raw_groups(normalized):
    rows = {identity(row): row for row in normalized.get("foreign_suppliers") or []}
    legacy = normalized.get("foreign_supplier") or {}
    rows.setdefault(identity(legacy), legacy)
    groups = {}
    items = normalized.get("items") or []
    known = {identity(item.get("exporter") or {}, item.get("exporter_code")) for item in items}
    ambiguous = len(known - {"single:default"}) > 1
    for item in items:
        key = item_identity(item, normalized, ambiguous=ambiguous)
        row = {**(item.get("exporter") or {}), **rows.get(key, {})}
        if key.startswith("code:"):
            row["code"] = key[5:]
        group = groups.setdefault(key, {"row": row, "item_count": 0})
        group["item_count"] += 1
    if len(groups) == 1 and len(normalized.get("foreign_suppliers") or []) <= 1:
        key, group = next(iter(groups.items()))
        # Planilhas antigas trazem o código nos itens e o cadastro sem código no cabeçalho.
        if key.startswith("code:") and not legacy.get("code") and not legacy.get("codigo") and not group["row"].get("name"):
            group["row"] = {**legacy, **group["row"]}
    return groups or {identity(legacy): {"row": legacy, "item_count": 0}}


def canonical(row):
    address = row.get("address") or {}
    if isinstance(address, str):
        address = {"street": address}
    return {
        **row,
        "name": row.get("name") or row.get("legal_name"),
        "foreign_id": row.get("foreign_id") or row.get("foreign_tax_id"),
        "address": {**address, **{k: address.get(k) or address.get(alias) for k, alias in ADDRESS.items()}},
    }


def problem(field, value):
    if not value:
        return "Campo obrigatório." if field in ("name", "country_name", "country_code") else None
    low, high = LIMITS[field]
    if not low <= len(value) <= high:
        return f"Valor com {len(value)} caracteres. Informe de {low} a {high}."
    if field == "country_code" and (not value.isascii() or not value.isdigit() or value == "0000"):
        return "Selecione um país com código BACEN válido."
    if field == "country_iso_alpha_2" and not (value.isascii() and value.isalpha()):
        return "Informe uma sigla de país com duas letras."
    return None


def validate_changes(groups, changes):
    if not isinstance(changes, dict):
        raise ValidationError({"exporters": ["Informe os campos por exportador."]})
    for key, fields in changes.items():
        if key not in groups or not isinstance(fields, dict):
            raise ValidationError({"exporters": ["Exportador ausente na versão selecionada da DUIMP."]})
        for path, value in fields.items():
            field = path.removeprefix("address.")
            if (field not in LIMITS or (field in ADDRESS) != path.startswith("address.")
                    or not isinstance(value, str)):
                raise ValidationError({"exporters": ["Campo de exportador inválido."]})
            error = problem(field, value.strip())
            if error:
                raise ValidationError({f"exporters.{key}.{path}": [error]})


def resolve_groups(groups, overrides, country_for):
    blocks = {}
    for key, group in groups.items():
        supplier = canonical(group["row"])
        sources = {}
        reference = country_for(supplier)
        if reference:
            for field in ("country_name", "country_code", "country_iso_alpha_2"):
                if (not supplier.get(field) or (field == "country_code" and problem(field, str(supplier[field])))) and reference.get(field):
                    supplier[field] = reference[field]
                    sources[field] = reference.get("sources", {}).get(field, "local_fiscal_reference")
        edits = deepcopy(overrides.get(key) or {})
        for path, value in edits.items():
            if path.startswith("address."):
                field = path.split(".", 1)[1]
                supplier["address"].pop(ADDRESS[field], None)
                supplier["address"][field] = value.strip()
            else:
                supplier[path] = value.strip()
                if path == "name":
                    supplier["legal_name"] = value.strip()
                elif path == "foreign_id":
                    supplier["foreign_tax_id"] = value.strip()
            sources[path] = "operator_override"
        address = supplier["address"]
        supplier["address"] = foreign_address(address)
        for field in ("city_name", "complement"):
            if supplier["address"][field] != address.get(field):
                sources[f"address.{field}"] = "nfe_foreign_address"
        problems = {}
        for field in LIMITS:
            path = f"address.{field}" if field in ADDRESS else field
            value = (supplier["address"] if field in ADDRESS else supplier).get(field)
            error = problem(field, str(value or "").strip())
            if error:
                problems[path] = error
            if value:
                sources.setdefault(path, "duimp")
        if key == "single:default" and len(groups) > 1:
            problems["identity"] = "Há itens sem vínculo com um exportador na DUIMP."
        blocks[key] = {"supplier": supplier, "sources": sources, "issues": problems,
                       "item_count": group["item_count"], "overrides": edits}
    return blocks
