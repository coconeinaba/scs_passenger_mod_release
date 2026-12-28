"""One content source for the offline HTML and the complete Japanese PDF."""
from __future__ import annotations

import html
import json
from importlib.metadata import version
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (SimpleDocTemplate, Paragraph, Spacer, PageBreak, Image,
                               Table, TableStyle, KeepTogether)

ROOT = Path(__file__).resolve().parent.parent


def verify_pdf_dependencies():
    requirements = (ROOT / "packaging/requirements-build.txt").read_text(encoding="utf-8")
    pins = dict(row.strip().split("==", 1) for row in requirements.splitlines() if "==" in row)
    actual = {name: version(name) for name in ("reportlab", "Pillow")}
    for name, installed in actual.items():
        if installed != pins[name]:
            raise RuntimeError(f"PDF生成の固定版と不一致: {name} {installed} (必要 {pins[name]})")
    return actual


def main():
    # 不一致の環境で既存マニュアルを変更しない。
    versions = verify_pdf_dependencies()
    for font in ("C:/Windows/Fonts/meiryo.ttc", "C:/Windows/Fonts/meiryob.ttc"):
        if not Path(font).is_file():
            raise RuntimeError("PDF生成用のメイリオがありません: " + font)
    content = json.loads((ROOT / "docs/manual_content.json").read_text(encoding="utf-8"))
    esc = html.escape
    css = """body{margin:0;background:#f4f7f9;color:#203342;font:17px/1.8 'Yu Gothic UI',Meiryo,sans-serif}
header{background:#073d4b;color:white;padding:42px max(24px,calc((100% - 1040px)/2))}
main{max-width:1040px;margin:auto;padding:24px}section{background:white;border-radius:12px;padding:26px;margin:24px 0}
h1{font-size:36px;margin:0}h2{color:#075365;font-size:26px}nav a{display:inline-block;padding:6px 10px}
a{color:#006c82}li{margin:12px 0}.note{border-left:5px solid #e89335;background:#fff4e6;padding:18px}
table{border-collapse:collapse;width:100%;font-size:16px}th,td{border:1px solid #ccd8df;padding:10px;text-align:left}
th{background:#e4f0f3}img{display:block;width:100%;max-width:780px;margin:auto}figcaption{color:#526573;font-size:15px}
@media print{nav{display:none}section{break-before:page}body{background:white;font-size:11pt}}"""
    body = [f'<!doctype html><html lang="ja"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{esc(content["title"])} 使い方</title><style>{css}</style>',
            f'<header><h1>{esc(content["title"])}</h1><p>{esc(content["subtitle"])}<br>{esc(content["version"])} / 配布候補</p></header><main><nav aria-label="目次">']
    for chapter in content["chapters"]:
        body.append(f'<a href="#{chapter["id"]}">{esc(chapter["title"])}</a>')
    body.append('</nav><p><a href="manual.pdf">同じ内容のPDFを開く</a></p>')
    for chapter in content["chapters"]:
        body.append(f'<section id="{chapter["id"]}"><h2>{esc(chapter["title"])}</h2>')
        if chapter.get("image"):
            body.append(f'<figure><img src="{chapter["image"]}" alt="{esc(chapter["caption"])}"><figcaption>{esc(chapter["caption"])}</figcaption></figure>')
        if chapter.get("steps"):
            body.append("<ol>" + "".join("<li>"+esc(s)+"</li>" for s in chapter["steps"]) + "</ol>")
        if chapter.get("table"):
            body.append("<table>")
            for index, row in enumerate(chapter["table"]):
                tag = "th" if index == 0 else "td"
                body.append("<tr>" + "".join(f"<{tag}>{esc(s)}</{tag}>" for s in row) + "</tr>")
            body.append("</table>")
        for paragraph in chapter.get("paragraphs", []):
            body.append("<p>" + esc(paragraph) + "</p>")
        if chapter.get("callout"):
            body.append('<p class="note">' + esc(chapter["callout"]) + "</p>")
        body.append("</section>")
    body.append("</main></html>")
    (ROOT / "docs/manual.html").write_text("\n".join(body), encoding="utf-8")
    pdfmetrics.registerFont(TTFont("MeiryoManual", "C:/Windows/Fonts/meiryo.ttc", subfontIndex=0))
    pdfmetrics.registerFont(TTFont("MeiryoManualBold", "C:/Windows/Fonts/meiryob.ttc", subfontIndex=0))
    base = ParagraphStyle("Body", fontName="MeiryoManual", fontSize=9.4, leading=15,
                          wordWrap="CJK", spaceAfter=9, textColor=colors.HexColor("#203342"))
    heading = ParagraphStyle("Heading", parent=base, fontName="MeiryoManualBold", fontSize=18,
                             leading=25, spaceAfter=18, textColor=colors.HexColor("#075365"))
    small = ParagraphStyle("Small", parent=base, fontSize=8, leading=12)
    cell = ParagraphStyle("Cell", parent=base, fontSize=8.7, leading=13, spaceAfter=0)
    note = ParagraphStyle("Note", parent=base, backColor=colors.HexColor("#fff4e6"), borderPadding=10,
                          borderColor=colors.HexColor("#e89335"), borderWidth=1, spaceBefore=8)
    story = []
    for n, chapter in enumerate(content["chapters"]):
        if n:
            story.append(PageBreak())
        else:
            story.append(Paragraph(esc(content["title"]), heading))
            story.append(Paragraph(esc(content["subtitle"]) + "<br/>" + esc(content["version"]), base))
            story.append(Spacer(1, 12))
        story.append(Paragraph(esc(chapter["title"]), heading))
        if chapter.get("image"):
            image = Image(str(ROOT / "docs" / chapter["image"]))
            image.drawWidth, image.drawHeight = ((336, 252) if chapter["id"] == "controls" else (420, 315))
            story += [image, Paragraph(esc(chapter["caption"]), small), Spacer(1, 8)]
        for step, text in enumerate(chapter.get("steps", []), 1):
            story.append(Paragraph(str(step) + ". " + esc(text), base))
        if chapter.get("table"):
            rows = [[Paragraph(esc(s), cell) for s in row] for row in chapter["table"]]
            table = Table(rows, colWidths=[162, 337], repeatRows=1, hAlign="LEFT")
            table.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),colors.HexColor("#e4f0f3")),
                                       ("GRID",(0,0),(-1,-1),.4,colors.HexColor("#ccd8df")),
                                       ("VALIGN",(0,0),(-1,-1),"TOP"),
                                       ("LEFTPADDING",(0,0),(-1,-1),8),("RIGHTPADDING",(0,0),(-1,-1),8),
                                       ("TOPPADDING",(0,0),(-1,-1),7),("BOTTOMPADDING",(0,0),(-1,-1),7)]))
            story += [table, Spacer(1, 12)]
        for text in chapter.get("paragraphs", []):
            story.append(Paragraph(esc(text), base))
        if chapter.get("callout"):
            story.append(Paragraph(esc(chapter["callout"]), note))
    def footer(canvas, doc):
        canvas.setFont("MeiryoManual", 7.5)
        canvas.setFillColor(colors.HexColor("#526573"))
        canvas.drawString(48, 26, "Passenger MOD Builder " + content["version"])
        canvas.drawRightString(A4[0]-48, 26, str(doc.page))
    document = SimpleDocTemplate(str(ROOT / "docs/manual.pdf"), pagesize=A4,
                                 leftMargin=48, rightMargin=48, topMargin=38, bottomMargin=45,
                                 title=content["subtitle"], author="Passenger MOD Builder project")
    document.build(story, onFirstPage=footer, onLaterPages=footer)
    print("docs/manual.html, docs/manual.pdf:", versions)


if __name__ == "__main__":
    main()
