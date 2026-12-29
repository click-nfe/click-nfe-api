"""Printable representation. The signed event and protocol remain in the XML."""

from datetime import datetime
from io import BytesIO

from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen.canvas import Canvas


def render_correction(issue, row):
    if row.status != "registered" or not row.processed_xml:
        raise ValueError("A carta ainda não tem registro confirmado.")
    out = BytesIO()
    pdf = Canvas(out, pagesize=A4)
    pdf.setTitle(f"CC-e {row.sequence} | NF-e {issue.number} série {issue.series}")
    green, ink, gray = map(HexColor, ("#265937", "#15251A", "#506457"))
    pdf.setFillColor(green)
    pdf.rect(0, 830, 596, 12, fill=1, stroke=0)

    def line(x, y, label, size=11, color=ink, bold=False):
        pdf.setFillColor(color)
        pdf.setFont("Helvetica-Bold" if bold else "Helvetica", size)
        pdf.drawString(x, y, label)

    line(42, 780, "CLICK NFE    /    EVENTO 110110", 10, green, True)
    line(42, 739, "Carta de Correção Eletrônica", 25, ink, True)
    line(42, 710, f"NF-e nº {issue.number}    /    Série {issue.series}    /    CC-e nº {row.sequence}", 14)
    line(42, 671, "CHAVE DE ACESSO", 9, gray, True)
    line(42, 650, " ".join(issue.access_key[i:i+4] for i in range(0, 44, 4)), 13)
    line(42, 613, "PROTOCOLO DO EVENTO", 9, gray, True)
    line(42, 592, row.protocol, 12)
    line(300, 613, "DATA DO REGISTRO", 9, gray, True)
    line(300, 592, datetime.fromisoformat(row.registered_at).strftime("%d/%m/%Y às %H:%M:%S (%z)"), 12)
    pdf.setStrokeColor(HexColor("#D6E3D8"))
    pdf.line(42, 566, 553, 566)
    line(42, 535, "Correção registrada", 15, green, True)
    remaining = row.correction
    y = 505
    while remaining:
        end = min(len(remaining), 110)
        while stringWidth(remaining[:end], "Helvetica", 11) > 511:
            end -= 1
        if end < len(remaining) and remaining[end] != " ":
            space = remaining.rfind(" ", 0, end)
            if space >= end // 2:
                end = space
        line(42, y, remaining[:end])
        remaining = remaining[end:].lstrip()
        y -= 16
    pdf.line(42, 118, 553, 118)
    line(42, 94, "135  |  Evento registrado e vinculado à NF-e", 11, green, True)
    line(42, 73, "Representação do evento. Conserve o XML da CC-e junto ao XML autorizado da NF-e.", 10, gray)
    line(42, 56, "Se houver mais de uma carta, consulte a última sequência registrada.", 10, gray)
    pdf.save()
    return out.getvalue()
