"""Agent's Word helper (agent/python/hapilot_docx.py): filling and editing keep the template's fonts and sizes, and
the check catches text that lost them. Synthetic documents only."""

from __future__ import annotations

import sys
from pathlib import Path

import docx
import pytest
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt
from lxml import etree

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "agent" / "python"))
import hapilot_docx as h  # noqa: E402

_V = "urn:schemas-microsoft-com:vml"


def _run(p, text, font="Arial", size=9):
    r = p.add_run(text)
    r.font.name = font
    r.font.size = Pt(size)
    return r


def _text_box(p, text):
    """A VML text box in ``p`` holding one Arial 9 paragraph (as older Word forms have)."""
    r = OxmlElement("w:r")
    pict = OxmlElement("w:pict")
    shape = etree.SubElement(pict, f"{{{_V}}}shape")
    box = etree.SubElement(shape, f"{{{_V}}}textbox")
    content = OxmlElement("w:txbxContent")
    inner = OxmlElement("w:p")
    content.append(inner)
    box.append(content)
    r.append(pict)
    p._p.append(r)
    _run(docx.text.paragraph.Paragraph(inner, p._parent), text)


@pytest.fixture()
def template(tmp_path):
    d = docx.Document()  # its defaults: Cambria 11 (theme) — what text without its own formatting falls back to
    p = d.add_paragraph()
    _run(p, "Nazwisko: [NAZ")
    _run(p, "WIS")
    _run(p, "KO], data {{data}}.")
    _run(d.add_paragraph(), "Uwagi: brak")
    t = d.add_table(rows=2, cols=2)
    for (row, col), text in {(0, 0): "Imię", (0, 1): "....", (1, 0): "Stanowisko", (1, 1): "...."}.items():
        _run(t.cell(row, col).paragraphs[0], text)
    _run(d.sections[0].header.paragraphs[0], "Wniosek nr [NR]")
    _text_box(d.add_paragraph(), "Pieczęć: [PIECZEC]")
    empty = d.add_paragraph()  # an empty form line: its font is only on the paragraph mark
    mark = OxmlElement("w:rPr")
    fonts = OxmlElement("w:rFonts")
    fonts.set(qn("w:ascii"), "Arial")
    fonts.set(qn("w:hAnsi"), "Arial")
    size = OxmlElement("w:sz")
    size.set(qn("w:val"), "18")
    mark.extend([fonts, size])
    empty._p.get_or_add_pPr().append(mark)
    path = tmp_path / "wzor.docx"
    d.save(path)
    return path


def _sizes(path):
    return {key for key in h._usage(path)[0]}


def test_fill_split_placeholders_headers_and_text_boxes_keep_the_font(template, tmp_path, capsys):
    out = tmp_path / "wynik.docx"
    counts = h.fill(template, out, {"[NAZWISKO]": "Kowalska", "{{data}}": "4.12.2026", "[NR]": "17/2026",
                                    "[PIECZEC]": "tak", "[BRAK]": "x"})
    assert counts == {"[NAZWISKO]": 1, "{{data}}": 1, "[NR]": 1, "[PIECZEC]": 1, "[BRAK]": 0}
    assert "Nie znaleziono: '[BRAK]'" in capsys.readouterr().out
    texts = [p.text for p in h.paragraphs(h.open_docx(out))]
    assert "Nazwisko: Kowalska, data 4.12.2026." in texts
    assert "Wniosek nr 17/2026" in texts and "Pieczęć: tak" in texts
    assert _sizes(out) == {("Arial", 9.0)}
    assert h.check(template, out).startswith("OK")


def test_text_box_text_is_not_counted_twice(template):
    doc = h.open_docx(template)
    outer = [p for p in h.paragraphs(doc) if p._p.find(".//" + qn("w:txbxContent")) is not None][0]
    assert h._own_texts(outer._p) == []
    assert sum(1 for p in h.paragraphs(doc) if p.text == "Pieczęć: [PIECZEC]") == 1


def test_naive_cell_text_is_reported_and_set_text_is_not(template, tmp_path):
    doc = h.open_docx(template)
    doc.tables[0].cell(0, 1).text = "Anna"  # python-docx: a new run without formatting
    bad = tmp_path / "naiwny.docx"
    doc.save(bad)
    report = h.check(template, bad)
    assert report.startswith("UWAGA") and "Cambria 11 pt" in report and "„Anna”" in report

    doc = h.open_docx(template)
    h.set_text(doc.tables[0].cell(0, 1), "Anna")
    good = tmp_path / "dobry.docx"
    doc.save(good)
    assert h.check(template, good).startswith("OK")
    assert h.open_docx(good).tables[0].cell(0, 1).text == "Anna"


def test_cli_exit_codes(template, tmp_path, capsys):
    doc = h.open_docx(template)
    doc.add_paragraph("bez formatowania")
    bad = tmp_path / "zly.docx"
    doc.save(bad)
    assert h._main(["check", str(template), str(template)]) == 0
    assert h._main(["check", str(template), str(bad)]) == 1
    assert h._main(["fonts", str(template)]) == 0
    assert "Arial 9 pt" in capsys.readouterr().out
    assert h._main([]) == 2


def test_set_text_cell_keeps_one_paragraph_and_breaks_lines_in_the_same_run(template, tmp_path):
    doc = h.open_docx(template)
    cell = doc.tables[0].cell(1, 1)
    cell.add_paragraph("drugi akapit")
    h.set_text(cell, "Inżynier\nds. jakości\tA")
    assert len(cell.paragraphs) == 1
    runs = cell.paragraphs[0]._p.findall(qn("w:r"))
    assert len(runs) == 1
    assert [child.tag.split("}")[1] for child in runs[0]] == ["rPr", "t", "br", "t", "tab", "t"]
    assert cell.text == "Inżynier\nds. jakości\tA"
    out = tmp_path / "wynik.docx"
    doc.save(out)
    assert h.check(template, out).startswith("OK")


def test_set_text_on_an_empty_line_takes_the_paragraph_mark_font(template, tmp_path):
    doc = h.open_docx(template)
    empty = [p for p in doc.paragraphs if not p.text and p._p.find(qn("w:pPr") + "/" + qn("w:rPr")) is not None][0]
    h.set_text(empty, "Dopisany tekst")
    out = tmp_path / "wynik.docx"
    doc.save(out)
    assert ("Arial", 9.0) in _sizes(out) and h.check(template, out).startswith("OK")


def test_replace_in_document_cell_and_paragraph(template, tmp_path):
    doc = h.open_docx(template)
    assert h.replace(doc, "....", "—") == 2
    assert h.replace(doc.tables[0].cell(0, 0), "Imię", "Imię i nazwisko") == 1
    assert h.replace(doc.paragraphs[1], "brak", "brak, brak") == 1
    assert h.replace(doc.paragraphs[1], "brak", "brak!") == 2  # the new text is not searched again
    assert doc.paragraphs[1].text == "Uwagi: brak!, brak!"
    assert h.replace(doc, "", "x") == 0


def test_insert_paragraph_after_copies_formatting_but_not_the_section_break(template, tmp_path):
    doc = h.open_docx(template)
    last = doc.paragraphs[1]
    sect = OxmlElement("w:sectPr")
    last._p.get_or_add_pPr().append(sect)
    new = h.insert_paragraph_after(last, "Kolejna uwaga")
    assert new._p.getprevious() is last._p
    assert new._p.find(qn("w:pPr") + "/" + qn("w:sectPr")) is None
    assert last._p.find(qn("w:pPr") + "/" + qn("w:sectPr")) is not None
    out = tmp_path / "wynik.docx"
    doc.save(out)
    assert h.check(template, out).startswith("OK")


def test_copy_row_and_copy_format(template, tmp_path):
    doc = h.open_docx(template)
    table = doc.tables[0]
    row = h.copy_row(table, 1, ["Dział", "Jakość", "nadmiarowa wartość"])
    assert len(table.rows) == 3 and table.rows[2]._tr is row._tr
    assert [c.text for c in table.rows[2].cells] == ["Dział", "Jakość"]
    plain = doc.add_paragraph().add_run("dopisek")
    h.copy_format(doc.paragraphs[0].runs[0], plain)
    out = tmp_path / "wynik.docx"
    doc.save(out)
    assert h.check(template, out).startswith("OK")


def test_fonts_follow_styles_and_theme(tmp_path):
    d = docx.Document()
    base = d.styles.add_style("Baza", docx.enum.style.WD_STYLE_TYPE.PARAGRAPH)
    base.font.name = "Verdana"
    child = d.styles.add_style("Pochodny", docx.enum.style.WD_STYLE_TYPE.PARAGRAPH)
    child.base_style = base
    child.font.size = Pt(8)
    d.add_paragraph("styl dziedziczony", style="Pochodny")
    d.add_paragraph("domyślny")
    path = tmp_path / "style.docx"
    d.save(path)
    report = h.fonts(path)
    assert "Verdana 8 pt: 17 znaków" in report
    assert "Cambria 11 pt: 8 znaków" in report  # python-docx's template: theme body font, 11 pt default
    empty = tmp_path / "pusty.docx"
    docx.Document().save(empty)
    assert h.fonts(empty) == "Dokument nie zawiera tekstu."
