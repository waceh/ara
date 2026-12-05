"""Convert Atlassian rich text into Markdown for indexing.

- Jira Cloud (REST v3): Atlassian Document Format (ADF, JSON tree)
- Jira Server/DC (REST v2): wiki markup string
- Confluence: storage format (XHTML with ac:/ri: macros)

The goal is searchable, readable text — headings, lists, tables and code blocks survive (code
blocks are where identifiers and stack traces live); styling is dropped.
"""

from __future__ import annotations

import re
from html import unescape
from html.parser import HTMLParser


# ----------------------------------------------------------------------------- ADF (Jira Cloud)

def adf_to_md(node) -> str:
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    out = _adf(node, 0).strip()
    return re.sub(r"\n{3,}", "\n\n", out)


def _adf_children(node, depth: int, sep: str = "") -> str:
    return sep.join(_adf(c, depth) for c in node.get("content", []) or [])


def _adf(node: dict, depth: int) -> str:
    t = node.get("type")
    attrs = node.get("attrs") or {}
    if t == "text":
        text = node.get("text", "")
        if any(m.get("type") == "code" for m in node.get("marks", []) or []):
            return f"`{text}`"
        return text
    if t in ("doc", "blockquote", "panel", "expand", "nestedExpand", "layoutSection", "layoutColumn"):
        title = f"**{attrs['title']}**\n\n" if attrs.get("title") else ""
        return title + _adf_children(node, depth)
    if t == "paragraph":
        return _adf_children(node, depth) + "\n\n"
    if t == "heading":
        return "#" * int(attrs.get("level", 2)) + " " + _adf_children(node, depth) + "\n\n"
    if t in ("bulletList", "orderedList"):
        items = []
        for i, li in enumerate(node.get("content", []) or [], 1):
            body = _adf_children(li, depth + 1).strip().replace("\n\n", "\n")
            mark = f"{i}." if t == "orderedList" else "-"
            items.append("  " * depth + f"{mark} {body}")
        return "\n".join(items) + "\n\n"
    if t == "taskList":
        return "\n".join("- [" + ("x" if (c.get("attrs") or {}).get("state") == "DONE" else " ") + "] "
                         + _adf_children(c, depth).strip() for c in node.get("content", []) or []) + "\n\n"
    if t == "codeBlock":
        return f"```{attrs.get('language') or ''}\n" + _adf_children(node, depth) + "\n```\n\n"
    if t == "hardBreak":
        return "\n"
    if t == "rule":
        return "\n---\n\n"
    if t == "table":
        rows = []
        for r_i, row in enumerate(node.get("content", []) or []):
            cells = [_adf_children(c, depth).strip().replace("\n", " ") for c in row.get("content", []) or []]
            rows.append("| " + " | ".join(cells) + " |")
            if r_i == 0:
                rows.append("|" + "---|" * len(cells))
        return "\n".join(rows) + "\n\n"
    if t == "mention":
        return attrs.get("text") or "@user"
    if t in ("inlineCard", "blockCard", "embedCard"):
        return attrs.get("url", "")
    if t in ("emoji",):
        return attrs.get("text") or attrs.get("shortName", "")
    if t in ("status",):
        return f"[{attrs.get('text', '')}]"
    if t in ("date",):
        return str(attrs.get("timestamp", ""))
    if t in ("mediaSingle", "mediaGroup", "media"):
        return ""
    return _adf_children(node, depth)


# ----------------------------------------------------------------------------- Jira wiki markup (Server/DC)

_WIKI_CODE = re.compile(r"\{(code|noformat)(?::([^}]*))?\}(.*?)\{\1\}", re.S)


def jira_wiki_to_md(text: str | None) -> str:
    if not text:
        return ""

    def code(m: re.Match) -> str:
        lang = ""
        if m.group(2):
            first = m.group(2).split("|")[0]
            lang = first if "=" not in first else ""
        return f"```{lang}\n{m.group(3).strip(chr(10))}\n```"

    text = _WIKI_CODE.sub(code, text)
    # lists first: after heading conversion "## " would look like a numbered list
    text = re.sub(r"(?m)^(\*+|#+)\s", lambda m: "  " * (len(m.group(1)) - 1) + ("- " if m.group(1)[0] == "*" else "1. "), text)
    text = re.sub(r"(?m)^h([1-6])\.\s*", lambda m: "#" * int(m.group(1)) + " ", text)
    text = re.sub(r"\{\{(.+?)\}\}", r"`\1`", text)
    text = re.sub(r"\[([^|\]]+)\|([^\]]+)\]", r"\1 (\2)", text)
    return text


# ----------------------------------------------------------------------------- Confluence storage format

class _Storage(HTMLParser):
    BLOCK = {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table", "ul", "ol", "pre",
             "blockquote"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.lists: list[str] = []
        self.macro: list[dict] = []
        self.param: str | None = None
        self.in_pre = False
        self.row: list[str] | None = None
        self.cell: list[str] | None = None
        self.rows_in_table = 0
        self.skip = 0

    def _emit(self, s: str) -> None:
        if self.cell is not None:
            self.cell.append(s)
        else:
            self.out.append(s)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if self.skip:
            self.skip += 1
            return
        if tag == "ac:image":
            self.skip = 1
            return
        if tag == "ac:structured-macro":
            self.macro.append({"name": a.get("ac:name", ""), "params": {}})
            return
        if tag == "ac:parameter":
            self.param = a.get("ac:name", "")
            return
        if tag == "ri:page":
            self._emit(a.get("ri:content-title", ""))
            return
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self._emit("\n\n" + "#" * int(tag[1]) + " ")
        elif tag in ("p", "div", "blockquote"):
            self._emit("\n\n")
        elif tag == "br":
            self._emit("\n")
        elif tag in ("ul", "ol"):
            self.lists.append(tag)
            self._emit("\n")
        elif tag == "li":
            depth = max(0, len(self.lists) - 1)
            self._emit("\n" + "  " * depth + ("1. " if self.lists and self.lists[-1] == "ol" else "- "))
        elif tag == "pre":
            self.in_pre = True
            self._emit("\n\n```\n")
        elif tag == "code" and not self.in_pre:
            self._emit("`")
        elif tag == "table":
            self.rows_in_table = 0
            self.out.append("\n\n")
        elif tag == "tr":
            self.row = []
        elif tag in ("td", "th"):
            self.cell = []

    def handle_endtag(self, tag):
        if self.skip:
            self.skip -= 1
            return
        if tag == "ac:structured-macro":
            if self.macro:
                self.macro.pop()
            return
        if tag == "ac:parameter":
            self.param = None
            return
        if tag in ("ul", "ol") and self.lists:
            self.lists.pop()
            self._emit("\n")
        elif tag == "pre":
            self.in_pre = False
            self._emit("\n```\n\n")
        elif tag == "code" and not self.in_pre:
            self._emit("`")
        elif tag in ("td", "th") and self.cell is not None and self.row is not None:
            self.row.append(re.sub(r"\s+", " ", "".join(self.cell)).strip())
            self.cell = None
        elif tag == "tr" and self.row is not None:
            self.out.append("| " + " | ".join(self.row) + " |\n")
            if self.rows_in_table == 0:
                self.out.append("|" + "---|" * len(self.row) + "\n")
            self.rows_in_table += 1
            self.row = None
        elif tag == "table":
            self.out.append("\n")

    def handle_data(self, data):
        if self.skip:
            return
        if self.param is not None and self.macro:
            self.macro[-1]["params"][self.param] = data
            return
        self._emit(data)

    def unknown_decl(self, data):
        # <![CDATA[ … ]]> inside <ac:plain-text-body> of code / noformat macros
        if data.startswith("CDATA["):
            body = data[len("CDATA["):]
            macro = self.macro[-1] if self.macro else {"name": "", "params": {}}
            lang = macro["params"].get("language", "")
            self._emit(f"\n\n```{lang}\n{body.strip(chr(10))}\n```\n\n")


def storage_to_md(xhtml: str | None) -> str:
    if not xhtml:
        return ""
    p = _Storage()
    p.feed(xhtml)
    p.close()
    text = unescape("".join(p.out))
    text = re.sub(r"[ \t]+\n", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()
