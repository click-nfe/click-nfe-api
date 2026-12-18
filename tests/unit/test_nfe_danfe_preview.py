from io import BytesIO
from copy import deepcopy

import pytest
from pypdf import PdfReader

from app.services.nfe_danfe_preview import (
    DanfePreviewError,
    render_unnumbered_danfe_preview,
)
from app.services.nfe_xml_builder import NfeXmlBuilder
from app.services.nfe_xsd_validator import NfeXsdValidator
from tests.unit.test_nfe_xml_builder import payload


def test_legacy_500_character_item_renders_once_and_fits_numbered_xml():
    data = payload()
    name = "Medidor " + "A" * 108
    info = (name + " Resistência de 100 a 950 Ω. ").ljust(500, "X")
    data["items"][0].update(description=name, additional_info=info)
    original = deepcopy(data)
    builder = NfeXmlBuilder()
    xml = builder.build(data, access_key="41260700000000000191550010000144221763362375")
    assert NfeXsdValidator().validate(xml, allow_unsigned=True).is_valid
    working = builder.build_unnumbered(data)
    for content in (xml, working):
        assert content.count(name) == 1
        assert "<infAdProd>Resistência de 100 a 950 OHMS." in content
    legacy = working.replace(info[len(name) + 1:].replace("Ω", "OHMS"), info)
    assert "950 Ω" in legacy
    for content in (working, legacy):
        pdf = render_unnumbered_danfe_preview(content)
        text = " ".join(" ".join(p.extract_text() for p in PdfReader(BytesIO(pdf)).pages).split())
        assert text.count("Medidor") == 1
        assert "950 OHMS" in text
    assert data == original


def test_preview_reports_an_unsupported_character_instead_of_failing_with_500():
    data = payload()
    data["items"][0]["additional_info"] = "Modelo ★"
    with pytest.raises(DanfePreviewError, match="★"):
        render_unnumbered_danfe_preview(NfeXmlBuilder().build_unnumbered(data))


def test_preview_shows_import_taxes_in_the_top_summary():
    data = payload()
    xml = NfeXmlBuilder().build(
        data, access_key="41260700000000000191550010000144221763362375",
    )
    from app.services.nfe_danfe_preview import render_danfe_preview

    for preview in (
        render_danfe_preview(xml),
        render_unnumbered_danfe_preview(NfeXmlBuilder().build_unnumbered(data)),
    ):
        text = "\n".join(page.extract_text() for page in PdfReader(BytesIO(preview)).pages)
        assert "IMPOSTO DE IMPORTAÇÃO (II)" in text
        assert "VALOR DO PIS" in text
        assert "VALOR DA COFINS" in text
        assert "1.089,79" in text
        assert "188,90" in text
        assert "870,02" in text


def test_standard_preview_does_not_print_temporary_fiscal_identifiers():
    data = payload()
    for field in ("number", "cnf", "check_digit"):
        data["document"].pop(field)
    xml = NfeXmlBuilder().build_unnumbered(data)

    pdf = render_unnumbered_danfe_preview(xml)
    assert pdf.startswith(b"%PDF-")
    reader = PdfReader(BytesIO(pdf))
    content = "\n".join(page.extract_text() for page in reader.pages)
    assert "DANFE" in content
    assert "Produto sanitizado para teste" in content
    assert "SEM VALOR FISCAL" in content
    assert "Nº PENDENTE" in content
    assert "CHAVE NÃO GERADA" in content
    assert "000.000.000" not in content
    assert "0000 0000 0000 0000" not in content
    assert xml == NfeXmlBuilder().build_unnumbered(data)


def test_unnumbered_preview_refuses_numbered_xml():
    xml = NfeXmlBuilder().build(
        payload(), access_key="41260700000000000191550010000144221763362375",
    )
    with pytest.raises(DanfePreviewError):
        render_unnumbered_danfe_preview(xml)


def test_unnumbered_preview_keeps_every_page_marked_without_a_number():
    data = payload()
    for field in ("number", "cnf", "check_digit"):
        data["document"].pop(field)
    item = data["items"][0]
    data["items"] = [dict(deepcopy(item), item_number=i, product_code=f"PROD-{i}") for i in range(1, 81)]

    pdf = render_unnumbered_danfe_preview(NfeXmlBuilder().build_unnumbered(data))
    pages = PdfReader(BytesIO(pdf)).pages
    assert len(pages) > 1
    for page in pages:
        content = page.extract_text()
        assert "SEM VALOR FISCAL" in content
        assert "Nº PENDENTE" in content
        assert "000.000.000" not in content
