"""Read a Word file as text with the clause numbers Word displays. Standard library only.

Contracts usually number clauses through paragraph styles, so the numbers are not in the text.
playbook-as-code, legal-extraction-skill and word-redline carry the same file; keep them in step.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _roman(n):
    out = ""
    for v, sym in (
        (1000, "m"),
        (900, "cm"),
        (500, "d"),
        (400, "cd"),
        (100, "c"),
        (90, "xc"),
        (50, "l"),
        (40, "xl"),
        (10, "x"),
        (9, "ix"),
        (5, "v"),
        (4, "iv"),
        (1, "i"),
    ):
        while n >= v:
            out, n = out + sym, n - v
    return out


def _count_label(n, fmt):
    if fmt in ("lowerLetter", "upperLetter"):  # z is followed by aa, bb, ...
        s = chr(97 + (n - 1) % 26) * ((n - 1) // 26 + 1) if n > 0 else ""
    elif fmt in ("lowerRoman", "upperRoman"):
        s = _roman(n)
    else:
        return f"{n:02d}" if fmt == "decimalZero" else str(n)
    return s.upper() if fmt.startswith("upper") else s


class _Numbering:
    """Works out the number Word shows beside each paragraph, from styles.xml and numbering.xml.

    Contract templates usually attach numbering to the clause styles, not to each paragraph, so
    both have to be read. Without numbering.xml the levels are assumed to be 1, 1.1, 1.1.1.
    """

    def __init__(self, z):
        names = set(z.namelist())

        def part(n):
            return ET.fromstring(z.read(n)) if n in names else ET.Element("none")

        q, val = self._q, self._val
        self.styles, self.abstract, self.nums = {}, {}, {}
        for st in part("word/styles.xml").iter(q("style")):
            num_pr = st.find(f"{q('pPr')}/{q('numPr')}")
            self.styles[st.get(q("styleId"))] = (
                val(st, "basedOn"),
                val(num_pr, "numId"),
                val(num_pr, "ilvl"),
            )
            if st.get(q("default")) == "1" and st.get(q("type")) == "paragraph":
                self.default_style = st.get(q("styleId"))
        root, style_links = part("word/numbering.xml"), {}
        for ab in root.iter(q("abstractNum")):
            aid = ab.get(q("abstractNumId"))
            self.abstract[aid] = {
                "link": val(ab, "numStyleLink"),
                "levels": {int(lv.get(q("ilvl"))): self._level(lv) for lv in ab.findall(q("lvl"))},
            }
            if val(ab, "styleLink"):
                style_links[val(ab, "styleLink")] = aid
        for num in root.iter(q("num")):
            aid, starts, levels = val(num, "abstractNumId"), {}, {}
            aid = style_links.get(self.abstract.get(aid, {}).get("link"), aid)
            for ov in num.findall(q("lvlOverride")):
                i = int(ov.get(q("ilvl")))
                if val(ov, "startOverride"):
                    starts[i] = int(val(ov, "startOverride"))
                if ov.find(q("lvl")) is not None:
                    levels[i] = self._level(ov.find(q("lvl")))
            self.nums[num.get(q("numId"))] = (aid, starts, levels)
        self.counters, self.seen = {}, set()

    default_style = None

    @staticmethod
    def _q(tag):
        return f"{{{W}}}{tag}"

    @classmethod
    def _val(cls, el, tag):
        child = el.find(cls._q(tag)) if el is not None else None
        return child.get(cls._q("val")) if child is not None else None

    def _level(self, lv):
        q, val = self._q, self._val
        return {
            "start": int(val(lv, "start") or 0),
            "fmt": val(lv, "numFmt") or "decimal",
            "text": val(lv, "lvlText") or "",
            "style": val(lv, "pStyle"),
            "legal": lv.find(q("isLgl")) is not None,
            "restart": val(lv, "lvlRestart"),
        }

    def _style_numbering(self, style):
        """(numId, ilvl, style that sets it), following basedOn."""
        num_id = ilvl = owner = None
        seen = set()
        while style in self.styles and style not in seen:
            seen.add(style)
            parent, n, i = self.styles[style]
            if ilvl is None:
                ilvl = i
            if n is not None:
                num_id, owner = n, style
                break
            style = parent
        return num_id, ilvl, owner

    def label(self, p):
        """The number for paragraph p, without surrounding full stops: "3", "3.1", "(a)", or ""."""
        ppr = p.find(self._q("pPr"))
        num_pr = ppr.find(self._q("numPr")) if ppr is not None else None
        style = self._val(ppr, "pStyle") or self.default_style
        num_id, ilvl = self._val(num_pr, "numId"), self._val(num_pr, "ilvl")
        s_num, s_lvl, owner = self._style_numbering(style)
        if num_id is None:
            num_id = s_num
        if ilvl is None:
            ilvl = s_lvl
        if num_id in (None, "0"):
            return ""
        aid, starts, overrides = self.nums.get(num_id, (f"num{num_id}", {}, {}))
        levels = {**self.abstract.get(aid, {}).get("levels", {}), **overrides}
        if ilvl is None:  # a style can leave its level to numbering.xml, which names the style
            ilvl = next((i for i, lv in levels.items() if owner and lv["style"] == owner), 0)
        lvl = int(ilvl)

        def start(i):
            return levels.get(i, {"start": 1})["start"]

        c = self.counters.setdefault(aid, {})
        if num_id not in self.seen:
            self.seen.add(num_id)
            for i, n in starts.items():
                c[i] = n - 1
        for i in range(lvl):
            c.setdefault(i, start(i))
        c[lvl] = c.get(lvl, start(lvl) - 1) + 1
        for deeper in [i for i in c if i > lvl and levels.get(i, {}).get("restart") != "0"]:
            del c[deeper]
        lv = levels.get(lvl)
        if lv is None:
            return ".".join(str(c[i]) for i in range(lvl + 1))
        if lv["fmt"] in ("bullet", "none"):
            return ""

        def shown(m):
            i = int(m.group(1)) - 1
            fmt = "decimal" if lv["legal"] else levels.get(i, lv)["fmt"]
            return _count_label(c.get(i, 1), fmt)

        return re.sub(r"%(\d)", shown, lv["text"]).strip().strip(".").strip()


_NOT_READ = {
    "footnotes": "footnotes", "endnotes": "endnotes", "header": "headers", "footer": "footers",
    "comments": "comments",
}


def _open(path):
    try:
        z = zipfile.ZipFile(Path(path))
        return z, ET.fromstring(z.read("word/document.xml"))
    except (zipfile.BadZipFile, KeyError, ET.ParseError) as exc:
        raise ValueError(f"{path} is not a readable Word (.docx) file") from exc


def _inside(el, stop=None):
    """Descendants in order, skipping duplicate fallback content, moved-away text and `stop`."""
    for child in el:
        tag = child.tag.rsplit("}", 1)[-1]
        if tag in ("Fallback", "moveFrom"):
            continue
        yield child, tag
        if tag != stop:
            yield from _inside(child, stop)


def _mark_removed(p):
    mark = p.find(f"{{{W}}}pPr/{{{W}}}rPr")
    return mark is not None and any(
        mark.find(f"{{{W}}}{tag}") is not None for tag in ("del", "moveFrom"))


def docx_text(path) -> str:
    """One line per paragraph, "7.2 The Supplier's liability ...", tables included.

    Tracked insertions are kept and tracked deletions left out. A paragraph whose end is deleted
    joins the next one and takes no number, as in Word. The table of contents is left
    out because its lines repeat the clause numbers and headings.
    """
    z, root = _open(path)
    numbering, lines, joined = _Numbering(z), [], ""
    for p, kind in _inside(root):
        if kind != "p" or not p.tag.startswith(f"{{{W}}}"):
            continue
        style = p.find(f"{{{W}}}pPr/{{{W}}}pStyle")
        if style is not None and re.match(r"TOC\d", style.get(f"{{{W}}}val", ""), re.I):
            continue
        text, joined = joined, ""
        for el, tag in _inside(p, stop="p"):
            if tag == "t" and el.tag.startswith(f"{{{W}}}"):
                text += el.text or ""
            elif tag in ("tab", "br", "cr"):
                text += " "
            elif tag == "noBreakHyphen":
                text += "-"
        if _mark_removed(p):
            joined = text
            continue
        lines.append(f"{numbering.label(p)} {text.strip()}".strip())
    if joined.strip():
        lines.append(joined.strip())
    return "\n".join(lines) + "\n"


def docx_not_read(path) -> list[str]:
    """What `docx_text` leaves out or decides for the reader, so that it can be reported."""
    z, root = _open(path)
    found = set()
    for name in z.namelist():
        m = re.fullmatch(r"word/([a-z]+)\d*\.xml", name)
        if m and m.group(1) in _NOT_READ:
            text = "".join(t.text or "" for t in ET.fromstring(z.read(name)).iter(f"{{{W}}}t"))
            if text.strip():
                found.add(_NOT_READ[m.group(1)])
    if any(n.startswith("word/media/") for n in z.namelist()):
        found.add("images")
    out = ["Not read: " + ", ".join(sorted(found)) + "."] if found else []
    if any(tag in ("ins", "del", "moveFrom") for _, tag in _inside(root)) or any(
            True for _ in root.iter(f"{{{W}}}moveFrom")):
        out.append("The file has tracked changes; it was read as if they were all accepted.")
    return out
