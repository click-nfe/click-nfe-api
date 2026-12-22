import base64
import binascii
import re
from io import BytesIO

from PIL import Image, ImageOps


MAX_LOGO_BYTES = 1024 * 1024
MAX_LOGO_CHARS = 4 * ((MAX_LOGO_BYTES + 2) // 3)
IMAGE_FORMATS = {"image/png": "PNG", "image/jpeg": "JPEG", "image/webp": "WEBP"}


def contact_phone(value):
    if value is None:
        return None
    if isinstance(value, str) and len(value) <= 64:
        value = value.strip()
        if not value:
            return None
        digits = re.sub(r"\D", "", value)
        if re.fullmatch(r"\+?[0-9 ().-]+", value) and 10 <= len(digits) <= 15:
            return value
    raise ValueError("Informe um telefone com DDD ou deixe o campo em branco.")


def organization_logo(value):
    """Accept only a single raster image and persist a small metadata-free thumbnail."""
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > MAX_LOGO_CHARS + 32:
        raise ValueError("A imagem deve ter no máximo 1 MB.")
    header, _, payload = value.partition(",")
    fmt = next((fmt for mime, fmt in IMAGE_FORMATS.items() if header == f"data:{mime};base64"), None)
    if fmt:
        try:
            raw = base64.b64decode(payload, validate=True)
            if len(raw) > MAX_LOGO_BYTES:
                raise ValueError()
            with Image.open(BytesIO(raw), formats=[fmt]) as source:
                if source.width * source.height > 12_000_000 or getattr(source, "is_animated", False):
                    raise ValueError()
                source.thumbnail((192, 192), Image.Resampling.LANCZOS)
                logo = ImageOps.exif_transpose(source).convert("RGBA")
                logo.info.clear()
                output = BytesIO()
                logo.save(output, format="WEBP", quality=88)
            return "data:image/webp;base64," + base64.b64encode(output.getvalue()).decode("ascii")
        except (ValueError, OSError, SyntaxError, binascii.Error, Image.DecompressionBombError):
            pass
    raise ValueError("Use uma imagem PNG, JPG ou WebP estática de até 1 MB e 12 megapixels.")
