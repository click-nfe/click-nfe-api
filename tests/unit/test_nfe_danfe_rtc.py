"""Regression cases for RTC, the detachable receipt and A4 pagination."""
import re
from io import BytesIO

import pytest
from pypdf import PdfReader

from tests.unit.test_nfe_danfe import PROTOCOL, authorized_xml
from tests.unit.test_nfe_danfe_portrait import render_pdf, sample


def rtc_example(orientation, *, government=False):
    # Synthetic XML fragments exercise printing, not a tax calculation.
    xml = (authorized_xml(items=2)
           .replace("<tpImp>1", f"<tpImp>{orientation}")
           .replace("<mod>55</mod>", "<mod>55</mod><tpNF>0</tpNF><dhEmi>2026-12-06T09:00:00-03:00</dhEmi>")
           .replace("</prod>", "<uTrib>UN</uTrib><qTrib>1.0000</qTrib><vUnTrib>100.00</vUnTrib></prod>")
           .replace("</emit>", "<CRT>3</CRT></emit>")
           .replace("<xNome>Emissor", "<xNome>Emitente de demonstração")
           .replace("DUIMP 123", "Exemplo de impressão com valores fictícios.")
           .replace("<total><ICMSTot><vProd>100.00</vProd><vNF>100.00</vNF>",
                    "<total><ICMSTot><vBC>200.00</vBC><vICMS>24.00</vICMS><vProd>200.00</vProd><vNF>200.00</vNF>"))
    if government:
        xml = xml.replace("</ide>", "<gCompraGov><tpEnteGov>1</tpEnteGov><pRedutor>10.0000</pRedutor>"
                          "<tpOperGov>1</tpOperGov></gCompraGov></ide>")
    def red(percent, effective):
        return f"<gRed><pRedAliq>{percent}</pRedAliq><pAliqEfet>{effective}</pAliqEfet></gRed>"

    item = f"""<IS><CSTIS>000</CSTIS><cClassTribIS>000001</cClassTribIS><vBCIS>100.00</vBCIS>
<pIS>2.5500</pIS><vIS>2.55</vIS></IS>
<IBSCBS><CST>200</CST><cClassTrib>200001</cClassTrib><gIBSCBS><vBC>100.00</vBC>
<gIBSUF><pIBSUF>0.5000</pIBSUF>{red("50.0000", "0.2500")}<vIBSUF>0.25</vIBSUF></gIBSUF>
<gIBSMun><pIBSMun>0.2000</pIBSMun>{red("100.0000", "0.0000") if government else ""}<vIBSMun>{"0.00" if government else "0.20"}</vIBSMun></gIBSMun>
<vIBS>{"0.25" if government else "0.45"}</vIBS>
<gCBS><pCBS>1.0000</pCBS>{red("87.6600", "0.1234")}<vCBS>0.12</vCBS></gCBS>
</gIBSCBS></IBSCBS>"""
    if government:
        item = item.replace("</gIBSCBS>", "<gTribCompraGov><pAliqIBSUF>0.3100</pAliqIBSUF><vTribIBSUF>0.31</vTribIBSUF>"
                            "<pAliqIBSMun>0.3200</pAliqIBSMun><vTribIBSMun>0.32</vTribIBSMun>"
                            "<pAliqCBS>0.3300</pAliqCBS><vTribCBS>0.33</vTribCBS></gTribCompraGov></gIBSCBS>")
    mono_item = """<IBSCBS><CST>620</CST><cClassTrib>620001</cClassTrib><gIBSCBSMono>
<gMonoPadrao><qBCMono>1.0000</qBCMono><adRemIBS>1.2300</adRemIBS><adRemCBS>4.5600</adRemCBS>
<vIBSMono>1.23</vIBSMono><vCBSMono>4.56</vCBSMono></gMonoPadrao>
<gMonoReten><qBCMonoReten>1.0000</qBCMonoReten><adRemIBSReten>7.8900</adRemIBSReten>
<adRemCBSReten>9.8700</adRemCBSReten><vIBSMonoReten>7.89</vIBSMonoReten><vCBSMonoReten>9.87</vCBSMonoReten></gMonoReten>
<vTotIBSMonoItem>9.12</vTotIBSMonoItem><vTotCBSMonoItem>14.43</vTotCBSMonoItem>
</gIBSCBSMono></IBSCBS>"""
    start, middle, end = xml.split("</imposto>")
    xml = start + item + "</imposto>" + middle + mono_item + "</imposto>" + end
    return xml.replace("</total>", f"""<ISTot><vIS>2.55</vIS></ISTot><IBSCBSTot><vBCIBSCBS>100.00</vBCIBSCBS>
<gIBS><gIBSUF><vIBSUF>0.25</vIBSUF></gIBSUF><gIBSMun><vIBSMun>{"0.00" if government else "0.20"}</vIBSMun></gIBSMun></gIBS>
<gCBS><vCBS>0.12</vCBS></gCBS><gMono><vIBSMono>1.23</vIBSMono><vCBSMono>4.56</vCBSMono>
<vIBSMonoReten>7.89</vIBSMonoReten><vCBSMonoReten>9.87</vCBSMonoReten>
<vIBSMonoRet>0.00</vIBSMonoRet><vCBSMonoRet>0.00</vCBSMonoRet></gMono></IBSCBSTot></total>""")


@pytest.mark.parametrize("orientation", ["1", "2"])
@pytest.mark.parametrize("government", [False, True], ids=["reducao", "compra-governamental"])
def test_selective_tax_monophase_and_effective_rates_in_pdf(orientation, government):
    xml = rtc_example(orientation, government=government)
    pages = PdfReader(BytesIO(render_pdf(xml, "unnumbered"))).pages
    text = " ".join(" ".join(p.extract_text().split()) for p in pages)
    totals = text.split("TOTAL DO IBS / CBS / IS")[1].split("DEMAIS TRIBUTOS")[0]
    for label, value in (("IMPOSTO SELETIVO", "2,55"), ("IBS MONOFÁSICO", "1,23"),
                         ("CBS MONOFÁSICA", "4,56"), ("IBS MONOFÁSICO POR RETENÇÃO", "7,89"),
                         ("CBS MONOFÁSICA POR RETENÇÃO", "9,87")):
        assert f"{label} {value}" in totals
    detail = text.split("Produto 1")[1].split("Produto 2")[0]
    for field in ("[cClassTrib 200001]", "IS 100,00", "IS 2,55%", "IS 2,55",
                  "CBS 0,1234%", "IBS UF 0,25%", "IBS MUN 0,00%" if government else "IBS MUN 0,20%"):
        assert field in detail
    assert "CBS 1,00%" not in detail and "IBS UF 0,50%" not in detail
    assert re.search(r"\bIS 2,55(?![%\d])", detail)
    if government:
        assert not any(other in detail for other in ("0,31%", "0,32%", "0,33%"))
    assert "[cClassTrib 620001]" in text.split("Produto 2")[1]


@pytest.mark.parametrize("mode", ["authorized", "numbered", "unnumbered"])
def test_landscape_identity_and_items_on_every_page(mode):
    pdf = render_pdf(sample(items=25).replace("<tpImp>1", "<tpImp>2"), mode)
    pages = PdfReader(BytesIO(pdf)).pages
    assert len(pages) > 1
    texts = []
    for i, page in enumerate(pages, 1):
        assert page.mediabox.width == pytest.approx(841.89, abs=0.1)
        assert page.mediabox.height == pytest.approx(595.28, abs=0.1)
        text = " ".join(page.extract_text().split())
        texts.append(text)
        assert f"FOLHA {i}/{len(pages)}" in text
        assert ("SEM VALOR FISCAL" in text) == (mode != "authorized")
        assert ("CHAVE NÃO GERADA" in text) == (mode == "unnumbered")
        assert (PROTOCOL in text) == (mode == "authorized")
    all_text = " ".join(texts)
    assert [int(n) for n in re.findall(r"Produto (\d+)\b", all_text)] == list(range(1, 26))
    if mode == "unnumbered":
        assert "NOTA FISCAL SEM NÚMERO" in texts[0]
        assert not re.search(r"Nº\s*0\b|(?:0000 ){10}0000", all_text)
    else:
        assert "NOTA FISCAL Nº 123" in texts[0]
