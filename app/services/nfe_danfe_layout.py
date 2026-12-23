"""A4 DANFE for both the authorized XML and its non-fiscal previews (NT 2026.010)."""

import re
from decimal import Decimal, InvalidOperation

from brazilfiscalreport.danfe import Danfe
from brazilfiscalreport.danfe.danfe_basic_field import DanfeBasicField
from brazilfiscalreport.danfe.danfe_block import DanfeBlock
from brazilfiscalreport.danfe.danfe_conf import DEFAULT_FIELD_HEIGHT
from brazilfiscalreport.danfe.models import BaseFieldInfo
from fpdf import FontFace

NS = {"": "http://www.portalfiscal.inf.br/nfe"}

CRT_NAMES = {
    "1": "Simples Nacional",
    "2": "Simples Nacional - excesso de sublimite",
    "3": "Regime Normal",
    "4": "Simples Nacional - MEI",
}


def _text(node, path):
    return (node.findtext(path, "", NS) or "").strip() if node is not None else ""


def _number(raw, *, rate=False):
    if not raw:
        return ""  # A group not supplied in the XML is different from an explicit zero.
    try:
        amount = Decimal(raw)
        if not amount.is_finite():
            raise ValueError("Valor fiscal não finito no XML.")
    except InvalidOperation as exc:
        raise ValueError("Valor fiscal inválido no XML.") from exc
    formatted = format(amount, ",.4f" if rate else ",.2f")
    if rate:
        formatted = formatted[:-2] + formatted[-2:].rstrip("0")
    return formatted.translate(str.maketrans(",.", ".,")) + ("%" if rate else "")


def _lines(entries, *, rate=False):
    return "\n".join(f"{label} {_number(raw, rate=rate)}" for label, raw in entries if raw)


def _rate(group, tag):
    if group is None:
        return ""
    if group.find("gRed", NS) is not None:
        return _text(group, "gRed/pAliqEfet")
    return _text(group, tag)


def _product_label(code, description):
    """Suppress only the extra PDF prefix; keep xProd and infAdProd intact."""
    code = (code or "").strip()
    description = (description or "").strip()
    if not code or re.search(
        rf"(?:^|\s+[-–—]\s+|\b[Rr]ef(?:erência)?[.:]?\s+){re.escape(code)}(?=\s|$|[,;:])",
        description,
    ):
        return description
    return f"{code} - {description}"


def _product_row(product, detail):
    taxes = detail.find("imposto", NS)

    def tax(path):
        return _text(taxes, path)

    classification = tax("IBSCBS/cClassTrib")
    codes = [f"[NCM {product.ncm_sh}]"] if product.ncm_sh else []
    if classification:
        codes.append(f"[cClassTrib {classification}]")
    bases = [("ICMS", tax("ICMS/*/vBC")), ("IBS/CBS", tax("IBSCBS/gIBSCBS/vBC")),
             ("IPI", tax("IPI/*/vBC")), ("IS", tax("IS/vBCIS"))]
    rates = [("ICMS", tax("ICMS/*/pICMS")), ("IPI", tax("IPI/*/pIPI"))]
    values = [("ICMS", tax("ICMS/*/vICMS")), ("IPI", tax("IPI/*/vIPI"))]
    for label, group_name, suffix in (
        ("CBS", "gCBS", "CBS"), ("IBS UF", "gIBSUF", "IBSUF"), ("IBS MUN", "gIBSMun", "IBSMun"),
    ):
        group = taxes.find(f"IBSCBS/gIBSCBS/{group_name}", NS) if taxes is not None else None
        rates.append((label, _rate(group, "p" + suffix)))
        values.append((label, _text(group, "v" + suffix)))
    rates.append(("IS", tax("IS/pIS")))
    values.append(("IS", tax("IS/vIS")))
    csosn = tax("ICMS/*/CSOSN")
    code = (tax("ICMS/*/orig") + csosn) if csosn else product.cst
    return (
        f"{_product_label(product.code, product.description)}\n{' '.join(codes)}".rstrip(),
        f"{code}\n{product.cfop}", f"{product.qty}\n{product.unid}", product.unit_price,
        product.total_price, _lines(bases), _lines(rates, rate=True), _lines(values),
    )


class RtcDanfe(Danfe):
    """Keep the engine's identity, watermark and paging; read fiscal values from the XML."""

    def _block(self, title, *rows):
        block = DanfeBlock(pdf=self, description=title, rows_heights=(DEFAULT_FIELD_HEIGHT,) * len(rows))
        block.add_fields(rows)
        block.render()

    def _draw_header(self):
        super()._draw_header()
        crt = f"{self.crt} - {CRT_NAMES[self.crt]}" if self.crt in CRT_NAMES else self.crt
        self._block(None, [
            BaseFieldInfo(0, "CÓDIGO DE REGIME TRIBUTÁRIO (CRT)", crt),
            BaseFieldInfo(0, "TIPO DE REGIME DE APURAÇÃO DO IBS E DA CBS", ""),
        ])

    def _draw_taxes(self):
        def fields(group, pairs):
            return [BaseFieldInfo(0, label, _number(_text(group, path)), "number") for label, path in pairs]

        icms = self.totais.find("ICMSTot", NS)
        self._block("TOTAL DOS PRODUTOS E DA NOTA", fields(icms, (
            ("PRODUTOS", "vProd"), ("FRETE", "vFrete"), ("SEGURO", "vSeg"),
            ("DESCONTO", "vDesc"), ("OUTRAS DESPESAS", "vOutro"), ("VALOR TOTAL DA NOTA", "vNF"),
        )))
        self._block("TOTAL DO ICMS / IPI", fields(icms, (
            ("BASE DE CÁLCULO DO ICMS", "vBC"), ("VALOR DO ICMS", "vICMS"),
            ("BASE DE CÁLCULO ICMS ST", "vBCST"), ("VALOR DO ICMS ST", "vST"), ("VALOR DO IPI", "vIPI"),
        )))
        rtc_rows = [fields(self.totais, (
            ("VALOR DA CBS", "IBSCBSTot/gCBS/vCBS"), ("VALOR DO IBS UF", "IBSCBSTot/gIBS/gIBSUF/vIBSUF"),
            ("VALOR DO IBS MUNICÍPIO", "IBSCBSTot/gIBS/gIBSMun/vIBSMun"), ("IMPOSTO SELETIVO", "ISTot/vIS"),
        ))]
        mono = self.totais.find("IBSCBSTot/gMono", NS)
        if mono is not None:
            rtc_rows.append(fields(mono, (
                ("IBS MONOFÁSICO", "vIBSMono"), ("CBS MONOFÁSICA", "vCBSMono"),
                ("IBS MONOFÁSICO POR RETENÇÃO", "vIBSMonoReten"), ("CBS MONOFÁSICA POR RETENÇÃO", "vCBSMonoReten"),
            )))
        self._block("TOTAL DO IBS / CBS / IS", *rtc_rows)
        import_fields = [("IMPOSTO DE IMPORTAÇÃO (II)", "vII"), ("VALOR DO PIS", "vPIS"), ("VALOR DA COFINS", "vCOFINS")]
        if _text(icms, "vTotTrib"):
            import_fields.append(("VALOR APROX. TRIBUTOS", "vTotTrib"))
        self._block("DEMAIS TRIBUTOS", fields(icms, import_fields))

    def _get_products_info(self):
        return [
            _product_row(product, detail)
            for product, detail in zip(super()._get_products_info(), self.det, strict=True)
        ]

    def _calculate_product_splits(self, products, height_product_table):
        # The base renderer always takes at least one complete row, even if it
        # overlaps the totals/footer. Measure before committing a long item.
        with self._disable_writing():
            header, *rows = self._draw_products(height_product_table, products)[0]
        room = height_product_table - header.height
        for i, row in enumerate(rows):
            if row.height <= room:
                room -= row.height
                continue
            if i or self.page_no() == 1:
                return products[:i], products[i:]
            # Even a full continuation page cannot hold this description. Split
            # its text without repeating quantities or taxes in subsequent rows.
            description, *figures = products[0]
            low, high = 0, len(description)
            while high - low > 1:
                mid = (low + high) // 2
                with self._disable_writing():
                    _, fragment = self._draw_products(
                        height_product_table, [(description[:mid], *figures)]
                    )[0]
                if fragment.height <= room:
                    low = mid
                else:
                    high = mid
            if not low:
                raise ValueError("O item não cabe em uma página do DANFE.")
            return ([(description[:low], *figures)],
                    [("Continuação: " + description[low:], *("" for _ in figures)), *products[1:]])
        return products, []

    def _draw_products(self, height_product_table, products, additional_data=""):
        """Use the same table for the engine's dry run and actual page rendering."""
        DanfeBlock(pdf=self, description="DADOS DOS PRODUTOS / SERVIÇOS").render()
        x, y = self.get_x(), self.get_y()
        self.set_font(self.default_font, "", 7)
        with self.table(width=self.edw, align="RIGHT", col_widths=(50, 12, 18, 17, 18, 30, 25, 30),
                        line_height=3, text_align=("LEFT", "CENTER", *("RIGHT",) * 6),
                        headings_style=FontFace(emphasis="BOLD", size_pt=6), v_align="TOP") as table:
            table.row((
                "DESCRIÇÃO DO PRODUTO / SERVIÇO", "CSOSN / CFOP" if self.crt in ("1", "4") else "CST / CFOP",
                "QTD / UN", "VLR UNIT", "VLR TOTAL", "BASES DE CÁLCULO", "ALÍQUOTAS", "VALOR DOS TRIBUTOS",
            ))
            for product in products:
                table.row(product)
        remaining = max(0, y + height_product_table - self.get_y())
        lines = capacity = None
        if additional_data and remaining > 0:
            field = DanfeBasicField("CONTINUAÇÃO DAS INFORMAÇÕES COMPLEMENTARES", additional_data,
                                    pdf=self, x=x, y=self.get_y(), w=self.edw, h=remaining)
            field.render()
            lines, capacity = field.get_content_lines(), field.get_max_content_lines()
        else:
            self.rect(x, self.get_y(), self.edw, remaining)
            if additional_data:
                lines, capacity = [], 0
        self.set_xy(x, y + height_product_table)
        return list(table._compute_rows_info()), lines, capacity
