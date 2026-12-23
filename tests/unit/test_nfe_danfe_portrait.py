"""Exercise the three real PDF entry points using only synthetic fiscal data."""

from io import BytesIO
from xml.etree import ElementTree as ET

import pytest
from pypdf import PdfReader

from app.services.nfe_danfe import render_authorized_danfe
from app.services.nfe_danfe_preview import render_danfe_preview, render_unnumbered_danfe_preview
from tests.unit.test_nfe_danfe import NS, PROTOCOL, authorized_xml

N = f"{{{NS}}}"
TAXES = """
<IBSCBS><CST>000</CST><cClassTrib>000001</cClassTrib><gIBSCBS><vBC>326831.08</vBC>
<gIBSUF><pIBSUF>0.1000</pIBSUF><vIBSUF>326.83</vIBSUF></gIBSUF>
<gIBSMun><pIBSMun>0.0000</pIBSMun><vIBSMun>0.00</vIBSMun></gIBSMun>
<gCBS><pCBS>0.9000</pCBS><vCBS>2941.48</vCBS></gCBS></gIBSCBS></IBSCBS>"""
TOTALS = """
<IBSCBSTot><vBCIBSCBS>326831.08</vBCIBSCBS><gIBS><gIBSUF><vIBSUF>326.83</vIBSUF></gIBSUF>
<gIBSMun><vIBSMun>0.00</vIBSMun></gIBSMun></gIBS><gCBS><vCBS>2941.48</vCBS></gCBS>
</IBSCBSTot><vNFTot>363582.23</vNFTot>"""


def sample(*, items=1):
    return (authorized_xml(items=items)
            .replace("</emit>", "<CRT>3</CRT></emit>")
            .replace("</imposto>", TAXES + "</imposto>")
            .replace("<vNF>100.00</vNF>", "<vNF>489801.06</vNF>")
            .replace("</total>", TOTALS + "</total>"))


def render_pdf(xml, mode):
    if mode == "authorized":
        pdf = render_authorized_danfe(xml)
    else:
        nfe = ET.fromstring(xml).find(N + "NFe")
        if mode == "unnumbered":
            inf = nfe.find(N + "infNFe")
            del inf.attrib["Id"]
            ide = inf.find(N + "ide")
            ide.remove(ide.find(N + "nNF"))
        renderer = render_danfe_preview if mode == "numbered" else render_unnumbered_danfe_preview
        pdf = renderer(ET.tostring(nfe, encoding="unicode"))
    return pdf


def render(xml, mode):
    return [p.extract_text() for p in PdfReader(BytesIO(render_pdf(xml, mode))).pages]


@pytest.mark.parametrize("mode", ["authorized", "numbered", "unnumbered"])
def test_portrait_summary_and_item_agree_with_their_own_xml_groups(mode):
    text, = render(sample(), mode)
    assert "3 - Regime Normal" in text
    assert "TIPO DE REGIME DE APURAÇÃO DO IBS E DA CBS" in text
    assert "489.801,06" in text and "363.582,23" not in text
    summary = text.split("TOTAL DO IBS / CBS / IS")[1].split("DEMAIS TRIBUTOS")[0]
    for label, value in (("VALOR DA CBS", "2.941,48"), ("VALOR DO IBS UF", "326,83"),
                         ("VALOR DO IBS MUNICÍPIO", "0,00")):
        assert f"{label}\n{value}" in summary
    assert not summary.split("IMPOSTO SELETIVO")[1].strip()
    item = text.split("DADOS DOS PRODUTOS / SERVIÇOS")[1]
    for field in ("[cClassTrib 000001]", "IBS/CBS 326.831,08", "CBS 0,90%", "CBS 2.941,48",
                  "IBS UF 0,10%", "IBS UF 326,83", "IBS MUN 0,00%", "IBS MUN 0,00"):
        assert field in item
    assert (PROTOCOL in text) == (mode == "authorized")
    assert ("SEM VALOR FISCAL" in text) == (mode != "authorized")
    assert ("CHAVE NÃO GERADA" in text) == (mode == "unnumbered")


def test_item_details_stay_attached_across_pages_and_are_not_used_as_totals():
    xml = sample(items=24)
    # Distinct tags for repeated products near the end; total must still come from W.
    before, _, after = xml.rpartition(TAXES)
    modified = TAXES.replace("000001", "200047").replace("2941.48", "6789.12").replace(
        "<pCBS>0.9000</pCBS>", "<pCBS>0.9000</pCBS><gRed><pAliqEfet>0.1234</pAliqEfet></gRed>")
    pages = render(before + modified + after, "unnumbered")
    assert len(pages) > 1
    assert "2.941,48" in pages[0].split("DEMAIS TRIBUTOS")[0]
    assert "TOTAL DO IBS / CBS / IS" not in pages[-1]
    assert all("CHAVE NÃO GERADA" in p and "SEM VALOR FISCAL" in p for p in pages)
    last_item = pages[-1].split("Produto 24")[1]
    assert "[cClassTrib 200047]" in last_item and "CBS 6.789,12" in last_item
    assert "CBS 0,1234%" in last_item and "CBS 0,90%" not in last_item


def test_legacy_item_does_not_acquire_rtc_values():
    text, = render(authorized_xml(), "authorized")
    summary = text.split("TOTAL DO IBS / CBS / IS")[1].split("DEMAIS TRIBUTOS")[0]
    assert "0,00" not in summary
    item = text.split("DADOS DOS PRODUTOS / SERVIÇOS")[1]
    assert "cClassTrib" not in item and "IBS/CBS" not in item


def test_long_item_moves_past_first_page_footer_and_preserves_its_continuation():
    # Under 500 characters, but with enough explicit line breaks for more than a page.
    lines = "\n".join(f"L{i:02}" for i in range(100))
    xml = sample().replace("</prod>", f"</prod><infAdProd>{lines}</infAdProd>")
    pages = render(xml, "unnumbered")
    assert len(pages) > 2
    assert "L00" not in pages[0] and "DADOS ADICIONAIS" in pages[0]
    text = "".join(pages)
    # A fragment can break within one word at the page boundary.
    assert "L00" in pages[1] and "L99" in pages[-1]
    assert text.count("CBS 2.941,48") == 1
    assert all("SEM VALOR FISCAL" in p for p in pages)


@pytest.mark.parametrize("mode", ["authorized", "numbered", "unnumbered"])
def test_danfe_prints_explicit_reference_once_and_keeps_distinct_codes(mode):
    xml = (sample(items=2)
           .replace("<cProd>1</cProd>", "<cProd>AZ-321</cProd>")
           .replace("Produto 1", "Copo - AZ-321 Inox 650 ml")
           .replace("<cProd>2</cProd>", "<cProd>AZ-322</cProd>")
           .replace("Produto 2", "Copo - AZ-322B Azul"))
    text = " ".join(" ".join(render(xml, mode)).split())
    assert text.count("AZ-321") == 1
    assert "Inox 650 ml" in text
    assert "AZ-322 - Copo - AZ-322B Azul" in text
