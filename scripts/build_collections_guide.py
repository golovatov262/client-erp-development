"""Build the web manual from the published Word manual (standard library only)."""

from html import escape
from pathlib import Path
import re
from xml.etree import ElementTree as ET
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "public/downloads/collections-user-guide.docx"
OUTPUT = ROOT / "public/help/collections.html"
NS = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}


def text(node):
    return "".join(n.text or "" for n in node.findall(".//w:t", NS))


def paragraph(node):
    value = text(node)
    if not value:
        return ""
    return "<p>" + escape(value) + "</p>"


with ZipFile(SOURCE) as archive:
    body = ET.fromstring(archive.read("word/document.xml")).find("w:body", NS)
sections = [{"id": "start", "title": "Начало работы", "html": []}]
for node in body:
    if node.tag.endswith("}p"):
        style = node.find("w:pPr/w:pStyle", NS)
        style = style.get("{%s}val" % NS["w"], "") if style is not None else ""
        value = text(node)
        if style == "Title":
            continue
        if style == "Heading1" and re.match(r"^\d+\.", value):
            number = value.split(".", 1)[0]
            sections.append({"id": "section-" + number, "title": value, "html": []})
        elif style in ("Heading1", "Heading2"):
            sections[-1]["html"].append("<h3>" + escape(value) + "</h3>")
        elif style == "ListBullet":
            sections[-1]["html"].append("<ul><li>" + escape(value) + "</li></ul>")
        else:
            sections[-1]["html"].append(paragraph(node))
    elif node.tag.endswith("}tbl"):
        rows = node.findall("w:tr", NS)
        out = '<div class="table-scroll" tabindex="0" role="region" aria-label="Справочная таблица"><table>'
        for index, row in enumerate(rows):
            tag = "th" if index == 0 else "td"
            out += (
                "<tr>"
                + "".join(
                    "<"
                    + tag
                    + (' scope="col"' if index == 0 else "")
                    + ">"
                    + escape(text(cell))
                    + "</"
                    + tag
                    + ">"
                    for cell in row.findall("w:tc", NS)
                )
                + "</tr>"
            )
        sections[-1]["html"].append(out + "</table></div>")

links = "".join(
    '<a href="#%s">%s</a>' % (s["id"], escape(s["title"])) for s in sections
)
content = ""
for i, section in enumerate(sections):
    navigation = '<nav class="section-nav" aria-label="Переходы между разделами">'
    if i:
        navigation += '<a href="#%s">← Предыдущий раздел</a>' % sections[i - 1]["id"]
    navigation += '<a href="#contents">Оглавление ↑</a>'
    if i + 1 < len(sections):
        navigation += '<a href="#%s">Следующий раздел →</a>' % sections[i + 1]["id"]
    navigation += "</nav>"
    content += (
        '<section id="%s" aria-labelledby="%s-title"><h2 id="%s-title">%s</h2>%s%s</section>'
        % (
            section["id"],
            section["id"],
            section["id"],
            escape(section["title"]),
            "".join(section["html"]),
            navigation,
        )
    )

HTML = """<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Взыскание — инструкция пользователя CRM</title>
<meta name="description" content="Пошаговая инструкция: дела взыскания, суд, исполнение, банкротство, соглашения, документы и БКИ.">
<style>
:root{font-family:system-ui,-apple-system,"Segoe UI",sans-serif;color:#1e293b;background:#f8fafc;line-height:1.65;scroll-padding-top:100px}
*{box-sizing:border-box}body{margin:0}a{color:#1d4ed8;text-underline-offset:3px}a:focus-visible,summary:focus-visible,[tabindex]:focus-visible{outline:3px solid #2563eb;outline-offset:4px}
.skip{position:absolute;top:-100px}.skip:focus{top:10px;z-index:20;background:white;padding:10px}
header{position:sticky;top:0;z-index:5;background:#fff;border-bottom:1px solid #dbe3ec}header .bar{max-width:1320px;margin:auto;padding:14px 24px;display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
.brand{font-weight:650;color:#334155}header nav{display:flex;gap:10px;flex-wrap:wrap}.button{display:inline-block;border:1px solid #cbd5e1;border-radius:6px;padding:7px 13px;text-decoration:none;background:#fff;font-size:14px}.primary{background:#1e40af;color:white;border-color:#1e40af}
.layout{max-width:1320px;margin:auto;padding:32px 24px;display:grid;grid-template-columns:285px minmax(0,1fr);gap:44px}aside{position:sticky;top:90px;align-self:start;max-height:calc(100dvh - 110px);overflow:auto;padding-right:10px}summary{cursor:pointer;font-weight:650;margin-bottom:12px}#contents{scroll-margin-top:100px}#contents nav{display:flex;flex-direction:column;gap:3px}#contents nav a{font-size:14px;color:#475569;text-decoration:none;padding:7px 10px;border-left:2px solid transparent}#contents nav a:hover,#contents nav a[aria-current]{color:#1d4ed8;border-color:#2563eb;background:#eff6ff}
main{min-width:0;max-width:870px}.eyebrow{font-size:13px;color:#64748b;margin:0}h1{font-size:36px;line-height:1.2;margin:10px 0 14px}h2{font-size:25px;line-height:1.35;margin:0 0 22px}h3{font-size:19px;line-height:1.4;margin:28px 0 12px}p{margin:12px 0}section{padding:30px 0;border-bottom:1px solid #dbe3ec;scroll-margin-top:10px}li{padding-left:4px}ul{padding-left:22px;margin:8px 0}.intro{color:#475569}.table-scroll{overflow-x:auto;margin:20px 0}table{border-collapse:collapse;width:100%;font-size:15px}th,td{text-align:left;vertical-align:top;border-bottom:1px solid #dbe3ec;padding:12px}th{background:#eaf0f7;color:#334155}td:first-child{font-weight:550;width:30%}.section-nav{display:flex;gap:15px;justify-content:space-between;flex-wrap:wrap;font-size:13px;margin-top:26px}.print{font:inherit;cursor:pointer}footer{color:#64748b;font-size:13px;padding:24px 0}
@media(max-width:900px){.layout{grid-template-columns:1fr;gap:20px;padding:24px 18px}aside{position:static;max-height:none;padding:0}#contents{padding:16px;background:#fff;border:1px solid #dbe3ec;border-radius:6px}h1{font-size:30px}h2{font-size:23px}header .bar{padding:12px 18px}.brand{font-size:14px}header nav{gap:6px}.button{font-size:13px}section{padding:24px 0}}
@media print{header,aside,.section-nav,.skip{display:none}.layout{display:block;padding:0}body{background:white;color:black}main{max-width:none}h2,h3{break-after:avoid}tr{break-inside:avoid}section{border:0}a{color:inherit}}
</style></head><body>
<a class="skip" href="#main">Перейти к инструкции</a>
<header><div class="bar"><span class="brand">CRM КПК · Взыскание</span><nav aria-label="Действия"><a class="button primary" href="/office/collections" target="collections-crm" rel="noopener">Открыть CRM ↗</a><a class="button" href="/downloads/collections-user-guide.docx" download>Скачать Word</a><button class="button print" type="button" onclick="window.print()">Печать</button></nav></div></header>
<div class="layout"><aside><details id="contents" open><summary>Оглавление</summary><nav aria-label="Оглавление">__LINKS__</nav></details></aside>
<main id="main"><p class="eyebrow">РУКОВОДСТВО ДЛЯ СОТРУДНИКОВ</p><h1>Как работать с взысканием</h1><p class="intro">От первого контакта до завершения дела. Инструкция открывается отдельно — карточка CRM остается в вашей вкладке.</p>__CONTENT__<footer>Веб-версия и Word содержат одну и ту же инструкцию.</footer></main></div>
<script>
const contents=document.getElementById('contents');
if(matchMedia('(max-width:900px)').matches) contents.open=false;
document.querySelectorAll('a[href="#contents"]').forEach(a=>a.addEventListener('click',()=>{contents.open=true;contents.querySelector('summary').focus();}));
const links=[...document.querySelectorAll('#contents nav a')];
const observer=new IntersectionObserver(entries=>{for(const entry of entries){if(entry.isIntersecting){links.forEach(a=>{if(a.hash==='#'+entry.target.id)a.setAttribute('aria-current','location');else a.removeAttribute('aria-current');});}}},{rootMargin:'-10% 0px -65% 0px',threshold:0});
document.querySelectorAll('main section').forEach(s=>observer.observe(s));
</script></body></html>"""
OUTPUT.parent.mkdir(parents=True, exist_ok=True)
OUTPUT.write_text(
    HTML.replace("__LINKS__", links).replace("__CONTENT__", content), encoding="utf-8"
)
print("Built", OUTPUT.relative_to(ROOT), "—", len(sections), "sections")
