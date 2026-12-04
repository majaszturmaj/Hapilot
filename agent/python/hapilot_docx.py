"""Fill and edit Word (.docx) files without losing their fonts and sizes (python-docx 1.2), and check the result.

In the agent's container (``import hapilot_docx`` works from any folder):

    from hapilot_docx import fill, open_docx, paragraphs, set_text, replace, insert_paragraph_after, copy_row, check

    fill("/praca/zalaczniki/wzor.docx", "/praca/wyniki/wniosek.docx", {"[NAZWISKO]": "Kowalski", "{{data}}": "4.12.2026"})

    doc = open_docx("/praca/zalaczniki/wzor.docx")
    for i, p in enumerate(paragraphs(doc)):           # body, tables, headers, footers, text boxes
        print(i, repr(p.text))
    set_text(doc.tables[0].cell(1, 1), "Jan Kowalski")  # the cell keeps its font and size
    doc.save("/praca/wyniki/wniosek.docx")

    print(check("/praca/zalaczniki/wzor.docx", "/praca/wyniki/wniosek.docx"))

or from the shell: ``python3 -m hapilot_docx check ORYGINAL WYNIK`` and ``python3 -m hapilot_docx fonts PLIK``.

Why: ``paragraph.text = …``, ``cell.text = …`` and ``add_run(…)`` without copying the formatting create runs with no
font or size of their own, which Word shows in the file's default (often Calibri 11) instead of the template's.
Everything here writes text into the existing runs, or copies the formatting of the run it replaces.
"""

from __future__ import annotations

import copy
import sys
from collections import Counter, defaultdict
from typing import Iterator, Optional

from docx import Document
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.text.paragraph import Paragraph
from lxml import etree

__all__ = ["open_docx", "paragraphs", "fill", "replace", "set_text", "insert_paragraph_after", "copy_row",
           "copy_format", "fonts", "check"]

_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_NOT_IN_RUN = {qn("w:ins"), qn("w:del"), qn("w:moveFrom"), qn("w:moveTo")}  # paragraph-mark revisions only


def open_docx(path):
    return Document(str(path))


# --------------------------------------------------------------------------- where the text is

def _parts(doc):
    """The document body, then its headers, footers, footnotes and endnotes (each once)."""
    yield doc.part.element
    seen = set()
    for rel in doc.part.rels.values():
        if rel.is_external or rel.reltype not in (RT.HEADER, RT.FOOTER, RT.FOOTNOTES, RT.ENDNOTES):
            continue
        element = getattr(rel.target_part, "element", None)
        if element is not None and id(element) not in seen:
            seen.add(id(element))
            yield element


def paragraphs(doc) -> Iterator[Paragraph]:
    """Every paragraph: body, tables (nested too), text boxes, headers, footers, footnotes."""
    for element in _parts(doc):
        for p in element.iter(qn("w:p")):
            yield Paragraph(p, None)


def _own_texts(p) -> list:
    """The paragraph's w:t elements, not those of a text box inside it (that box has paragraphs of its own)."""
    return [t for t in p.iter(qn("w:t")) if next(t.iterancestors(qn("w:p")), None) is p]


def _p(target):
    return target._p if hasattr(target, "_p") else target


# --------------------------------------------------------------------------- writing text

def _put(t, value: str) -> None:
    """Text into one w:t; new lines become line breaks and tabs tabs, in the same run (same formatting)."""
    parts = value.split("\n")
    pieces = [part.split("\t") for part in parts]
    t.text = pieces[0][0]
    t.set(qn("xml:space"), "preserve")
    anchor = t
    for li, line in enumerate(pieces):
        for ci, chunk in enumerate(line):
            if li == 0 and ci == 0:
                continue
            anchor.addnext(OxmlElement("w:tab" if ci else "w:br"))
            anchor = anchor.getnext()
            new_t = OxmlElement("w:t")
            new_t.text = chunk
            new_t.set(qn("xml:space"), "preserve")
            anchor.addnext(new_t)
            anchor = new_t


def _replace_in(p, old: str, new: str) -> int:
    """Replace ``old`` with ``new`` in one paragraph, also where Word split ``old`` over several runs; the new text
    takes the formatting of the run where ``old`` starts. Returns how many times."""
    if not old:
        return 0
    count, start = 0, 0
    while True:
        ts = _own_texts(p)
        texts = [t.text or "" for t in ts]
        full = "".join(texts)
        i = full.find(old, start)
        if i < 0:
            return count
        end = i + len(old)  # exclusive
        pos, first, last = 0, None, None
        for k, text in enumerate(texts):
            lo, hi = pos, pos + len(text)
            if first is None and lo <= i < hi:
                first = (k, i - lo)
            if lo < end <= hi:
                last = (k, end - lo)
                break
            pos = hi
        (fk, foff), (lk, loff) = first, last
        tail = texts[lk][loff:]
        if fk == lk:
            _put(ts[fk], texts[fk][:foff] + new + tail)
        else:
            _put(ts[fk], texts[fk][:foff] + new)
            for k in range(fk + 1, lk):
                ts[k].text = ""
            ts[lk].text = tail
            ts[lk].set(qn("xml:space"), "preserve")
        count += 1
        start = i + len(new)


def replace(target, old: str, new: str) -> int:
    """Replace text in a paragraph, a table cell, a table or the whole document, keeping the formatting."""
    if hasattr(target, "part") and hasattr(target, "tables") and hasattr(target, "sections"):  # a Document
        return sum(_replace_in(p._p, old, new) for p in paragraphs(target))
    element = getattr(target, "_tc", None)
    if element is None:
        element = getattr(target, "_tbl", None)
    if element is not None:
        return sum(_replace_in(p, old, new) for p in element.iter(qn("w:p")))
    return _replace_in(_p(target), old, new)


def fill(source, target, values: dict, *, quiet: bool = False) -> dict:
    """Open ``source``, replace every key of ``values`` by its value everywhere (keeping the formatting), save as
    ``target``. Returns {key: how many times}; prints keys that were not found."""
    doc = open_docx(source)
    counts = {key: 0 for key in values}
    all_paragraphs = list(paragraphs(doc))
    for key, value in values.items():
        for p in all_paragraphs:
            counts[key] += _replace_in(p._p, str(key), "" if value is None else str(value))
    doc.save(str(target))
    if not quiet:
        missing = [k for k, n in counts.items() if n == 0]
        print(f"Wypełniono {sum(1 for n in counts.values() if n)} z {len(counts)} pól w {target}."
              + (f" Nie znaleziono: {', '.join(repr(k) for k in missing)}" if missing else ""))
    return counts


def _first_rpr(p):
    """The formatting to keep: the first run with text, else any run, else the paragraph mark's (empty form fields
    usually carry their font only there)."""
    runs = [r for r in p.iter(qn("w:r")) if next(r.iterancestors(qn("w:p")), None) is p]
    for r in runs:
        if r.find(qn("w:t")) is not None and (r.findtext(qn("w:t")) or "").strip() and r.find(qn("w:rPr")) is not None:
            return copy.deepcopy(r.find(qn("w:rPr")))
    for r in runs:
        if r.find(qn("w:rPr")) is not None:
            return copy.deepcopy(r.find(qn("w:rPr")))
    mark = p.find(qn("w:pPr") + "/" + qn("w:rPr"))
    if mark is None:
        return None
    rpr = copy.deepcopy(mark)
    for child in list(rpr):
        if child.tag in _NOT_IN_RUN:
            rpr.remove(child)
    return rpr


def _add_run(p, rpr, text: str):
    r = OxmlElement("w:r")
    if rpr is not None:
        r.append(copy.deepcopy(rpr))
    t = OxmlElement("w:t")
    r.append(t)
    p.append(r)
    _put(t, text)
    return r


def set_text(target, text: str) -> None:
    """The whole text of a paragraph or a table cell becomes ``text``, in the formatting of its first run (or of
    the paragraph mark). A cell keeps its first paragraph only. ``\\n`` = line break, ``\\t`` = tab."""
    if hasattr(target, "_tc"):  # a table cell
        ps = target._tc.findall(qn("w:p"))
        for extra in ps[1:]:
            target._tc.remove(extra)
        target = ps[0]
    p = _p(target)
    rpr = _first_rpr(p)
    for child in list(p):
        if child.tag != qn("w:pPr"):
            p.remove(child)
    if text:
        _add_run(p, rpr, text)


def insert_paragraph_after(paragraph, text: str = "", like=None) -> Paragraph:
    """A new paragraph after ``paragraph`` with the paragraph and run formatting of ``like`` (default: the same
    paragraph) — e.g. one more item of a list or one more line of a section."""
    ref = _p(like if like is not None else paragraph)
    new_p = OxmlElement("w:p")
    ppr = ref.find(qn("w:pPr"))
    if ppr is not None:
        ppr = copy.deepcopy(ppr)
        for sect in ppr.findall(qn("w:sectPr")):  # the section break stays where it was
            ppr.remove(sect)
        new_p.append(ppr)
    _p(paragraph).addnext(new_p)
    if text:
        _add_run(new_p, _first_rpr(ref), text)
    return Paragraph(new_p, getattr(paragraph, "_parent", None))


def copy_row(table, index: int = -1, values: Optional[list] = None):
    """A copy of row ``index`` inserted right after it (same borders, fonts, sizes); ``values`` fill its cells with
    ``set_text``. Returns the new row."""
    tr = table.rows[index]._tr
    new = copy.deepcopy(tr)
    tr.addnext(new)
    row = table.rows[list(table._tbl.tr_lst).index(new)]
    for cell, value in zip(row.cells, values or []):
        if value is not None:
            set_text(cell, str(value))
    return row


def copy_format(source_run, target_run) -> None:
    """``target_run`` gets the formatting (font, size, bold, …) of ``source_run``."""
    src, dst = source_run._r, target_run._r
    old = dst.find(qn("w:rPr"))
    if old is not None:
        dst.remove(old)
    rpr = src.find(qn("w:rPr"))
    if rpr is not None:
        dst.insert(0, copy.deepcopy(rpr))


# --------------------------------------------------------------------------- fonts as Word shows them

class _Resolver:
    """Font name and size of a run as Word resolves them: run, character style, paragraph style (with the styles
    they are based on), document defaults, theme fonts."""

    def __init__(self, doc):
        self.theme = {}
        for rel in doc.part.rels.values():
            if not rel.is_external and rel.reltype == RT.THEME:
                root = etree.fromstring(rel.target_part.blob)
                for kind in ("minor", "major"):
                    latin = root.find(f".//{_A}{kind}Font/{_A}latin")
                    if latin is not None:
                        self.theme[kind] = latin.get("typeface")
        styles = doc.styles.element
        self.styles = {s.get(qn("w:styleId")): s for s in styles.findall(qn("w:style"))}
        self.default_paragraph = next((sid for sid, s in self.styles.items() if s.get(qn("w:type")) == "paragraph"
                                       and s.get(qn("w:default")) in ("1", "true", "on")), None)
        self.defaults = styles.find(f"{qn('w:docDefaults')}/{qn('w:rPrDefault')}/{qn('w:rPr')}")
        self.cache = {}

    def _own(self, rpr):
        if rpr is None:
            return None, None
        name = None
        f = rpr.find(qn("w:rFonts"))
        if f is not None:
            name = f.get(qn("w:ascii")) or f.get(qn("w:hAnsi"))
            theme = f.get(qn("w:asciiTheme")) or f.get(qn("w:hAnsiTheme"))
            if not name and theme:
                name = self.theme.get("major" if theme.startswith("major") else "minor")
        sz = rpr.find(qn("w:sz"))
        size = int(sz.get(qn("w:val"))) / 2 if sz is not None and (sz.get(qn("w:val")) or "").isdigit() else None
        return name, size

    def _chain(self, style_id):
        seen = set()
        while style_id and style_id not in seen and style_id in self.styles:
            seen.add(style_id)
            style = self.styles[style_id]
            yield style.find(qn("w:rPr"))
            based = style.find(qn("w:basedOn"))
            style_id = based.get(qn("w:val")) if based is not None else None

    def of(self, r, p):
        rpr = r.find(qn("w:rPr"))
        rstyle = rpr.find(qn("w:rStyle")) if rpr is not None else None
        pstyle = p.find(f"{qn('w:pPr')}/{qn('w:pStyle')}")
        key = (etree.tostring(rpr) if rpr is not None else b"",
               rstyle.get(qn("w:val")) if rstyle is not None else None,
               pstyle.get(qn("w:val")) if pstyle is not None else self.default_paragraph)
        if key not in self.cache:
            name, size = None, None
            layers = [rpr, *self._chain(key[1]), *self._chain(key[2]), self.defaults]
            for layer in layers:
                n, s = self._own(layer)
                name, size = name or n, size or s
            self.cache[key] = (name or "Times New Roman", size or 10.0)  # Word's own defaults
        return self.cache[key]


def _usage(path):
    """{(font, size): characters} and {(font, size): [example paragraphs]} of a document's visible text."""
    doc = open_docx(path)
    res = _Resolver(doc)
    chars, examples = Counter(), defaultdict(list)
    for element in _parts(doc):
        for p in element.iter(qn("w:p")):
            for r in p.iter(qn("w:r")):
                if next(r.iterancestors(qn("w:p")), None) is not p:
                    continue
                text = "".join(t.text or "" for t in r.findall(qn("w:t")))
                if not text.strip():
                    continue
                key = res.of(r, p)
                chars[key] += len(text)
                snippet = "".join(t.text or "" for t in _own_texts(p)).strip()
                if len(examples[key]) < 3 and snippet[:70] not in examples[key]:
                    examples[key].append(snippet[:70])
    return chars, examples


def _label(key) -> str:
    name, size = key
    return f"{name} {size:g} pt"


def fonts(path) -> str:
    """Which fonts and sizes the text of a document uses (as Word shows them), most used first."""
    chars, _ = _usage(path)
    if not chars:
        return "Dokument nie zawiera tekstu."
    return "; ".join(f"{_label(k)}: {n} znaków" for k, n in chars.most_common())


def check(original, result) -> str:
    """Compare the fonts and sizes of ``result`` with ``original``: every piece of text in the result should use a
    font and size that the original uses. The report starts with "OK" or "UWAGA"."""
    src, _ = _usage(original)
    dst, examples = _usage(result)
    lines = [f"Oryginał: {fonts(original)}", f"Wynik: {fonts(result)}"]
    foreign = [(k, n) for k, n in dst.most_common() if k not in src]
    if not foreign:
        return "OK: każdy fragment tekstu w wyniku ma czcionkę i rozmiar, które występują w oryginale.\n" + "\n".join(lines)
    head = ["UWAGA: część tekstu w wyniku ma czcionkę lub rozmiar, których nie ma w oryginale:"]
    for key, n in foreign:
        sample = "; ".join(f"„{e}”" for e in examples[key][:3])
        head.append(f"- {_label(key)}: {n} znaków, np. {sample}")
    head.append("Popraw to: wpisuj tekst do istniejących runów (fill, replace, set_text) albo skopiuj formatowanie "
                "sąsiedniego runu (copy_format), zamiast paragraph.text / cell.text / add_run bez formatowania.")
    return "\n".join(head + lines)


def _main(argv) -> int:
    if len(argv) == 3 and argv[0] == "check":
        report = check(argv[1], argv[2])
        print(report)
        return 0 if report.startswith("OK") else 1
    if len(argv) == 2 and argv[0] == "fonts":
        print(fonts(argv[1]))
        return 0
    print("użycie: python3 -m hapilot_docx check ORYGINAL.docx WYNIK.docx | fonts PLIK.docx", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
