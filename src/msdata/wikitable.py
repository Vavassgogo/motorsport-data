"""Turn Wikipedia's rendered HTML tables into plain 2-D grids.

rowspan/colspan are expanded, so cell [r][c] is always the visible cell at
that row and column, which is what makes the standings matrices easy to read.
"""
from __future__ import annotations

import html as htmlmod
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser


@dataclass
class Cell:
    text: str
    header: bool
    style: str = ""
    links: list[tuple[str, str]] = field(default_factory=list)   # (href, title)
    lines: list[str] = field(default_factory=list)               # text split on <br>


class _TableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tables: list[list[list[tuple[Cell, int, int]]]] = []
        self._stack: list[list[list[tuple[Cell, int, int]]]] = []
        self._cell: Cell | None = None
        self._span = (1, 1)
        self._buf: list[str] = []
        self._skip = 0      # inside <sup class="reference"> or <style>
        self._outer: list[tuple[Cell, tuple[int, int], list[str]]] = []   # cells holding a nested table

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "table":
            # A table inside a cell (a team name beside its flag): set the cell aside, or
            # the nested cells would overwrite it and the row would come out one cell short.
            if self._stack:
                self._outer.append((self._cell, self._span, self._buf))
                self._cell = None
            self._stack.append([])
        elif not self._stack:
            return
        elif tag == "tr":
            self._stack[-1].append([])
        elif tag in ("td", "th") and self._stack[-1]:
            self._cell = Cell("", tag == "th", a.get("style", "") or "")
            self._span = (int(re.sub(r"\D", "", a.get("rowspan", "1")) or 1),
                          int(re.sub(r"\D", "", a.get("colspan", "1")) or 1))
            self._buf = []
        elif self._cell is not None:
            if tag in ("sup",) and "reference" in (a.get("class") or ""):
                self._skip += 1
            elif tag == "sup":
                # Superscripts (qualifying position, fastest lap) must not glue onto the
                # result: "8<sup>2</sup>" is 8th, not 82nd.
                self._buf.append(" ")
            elif tag in ("style", "script"):
                self._skip += 1
            elif tag == "br":
                self._buf.append("\n")
            elif tag == "a" and a.get("href"):
                self._cell.links.append((a["href"], a.get("title", "")))

    def handle_endtag(self, tag):
        if not self._stack:
            return
        if tag == "table":
            t = self._stack.pop()
            self.tables.append(t)
            if self._stack and self._outer:
                self._cell, self._span, self._buf = self._outer.pop()
                if self._cell is not None:
                    # the nested table's text belongs to the cell that holds it
                    self._buf.append("\n".join(c.text for row in t for c, _, _ in row if c.text))
        elif tag in ("td", "th") and self._cell is not None:
            raw = "".join(self._buf)
            self._cell.lines = [re.sub(r"\s+", " ", x).strip() for x in raw.split("\n") if x.strip()]
            self._cell.text = " ".join(self._cell.lines)
            if self._stack[-1]:
                self._stack[-1][-1].append((self._cell, *self._span))
            self._cell = None
        elif self._cell is not None and self._skip and tag in ("sup", "style", "script"):
            self._skip -= 1

    def handle_data(self, data):
        if self._cell is not None and not self._skip:
            self._buf.append(data)


def _expand(rows: list[list[tuple[Cell, int, int]]]) -> list[list[Cell]]:
    grid: list[list[Cell | None]] = []
    pending: dict[tuple[int, int], Cell] = {}
    for r, row in enumerate(rows):
        out: list[Cell | None] = []
        c = 0
        it = iter(row)
        while True:
            while (r, c) in pending:
                out.append(pending.pop((r, c)))
                c += 1
            nxt = next(it, None)
            if nxt is None:
                break
            cell, rs, cs = nxt
            for dc in range(cs):
                out.append(cell)
                for dr in range(1, rs):
                    pending[(r + dr, c + dc)] = cell
            c += cs
        # flush spans that extend past the explicit cells of this row
        while (r, c) in pending:
            out.append(pending.pop((r, c)))
            c += 1
        grid.append(out)
    return [[x for x in row if x is not None] for row in grid]


def tables(html: str) -> list[list[list[Cell]]]:
    p = _TableParser()
    p.feed(html)
    return [_expand(t) for t in p.tables if t]


def sections(html: str) -> list[tuple[int, str, str, int]]:
    """(level, anchor id, heading text, char offset) for every h2-h4."""
    out = []
    for m in re.finditer(r'<h([234])[^>]*id="([^"]+)"[^>]*>(.*?)</h\1>', html, re.S):
        out.append((int(m.group(1)), htmlmod.unescape(m.group(2)),
                    re.sub(r"<[^>]+>", "", m.group(3)).strip(), m.start()))
    return out


def tables_with_context(html: str) -> list[tuple[list[str], list[list[Cell]]]]:
    """Each top-level table with the heading path above it (e.g. ['Results and standings',
    'Drivers' championships', 'Hypercar'])."""
    heads = sections(html)
    out = []
    # find top-level <table> start offsets by scanning nesting depth
    depth, starts = 0, []
    for m in re.finditer(r"<(/?)table\b", html):
        if not m.group(1):
            if depth == 0:
                starts.append(m.start())
            depth += 1
        else:
            depth -= 1
    parsed = []
    for s in starts:
        end, depth = s, 0
        for m in re.finditer(r"<(/?)table\b", html[s:]):
            depth += -1 if m.group(1) else 1
            if depth == 0:
                end = s + html[s:].find(">", m.end()) + 1
                break
        parsed.append((s, html[s:end]))
    for s, chunk in parsed:
        path: dict[int, str] = {}
        for lvl, _id, text, off in heads:
            if off > s:
                break
            path[lvl] = text
            for deeper in [k for k in path if k > lvl]:
                del path[deeper]
        ts = tables(chunk)
        if ts:
            # Standings matrices are often nested inside a one-row layout table
            # (next to the colour legend): keep the biggest table in the chunk.
            # A standings table wins over a longer legend beside it ("Race key").
            def weight(t):
                head = t[0] if t else []
                return (len(head) >= 4 and head[0].text.lower().startswith("pos"), len(t))
            out.append(([path[k] for k in sorted(path)], max(ts, key=weight)))
    return out
