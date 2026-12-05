"""Source-file analysis: AST symbols, chunks, complexity, calls and endpoints (P0 §6.1).

The extractor is deliberately generic: per-language tables name the node types that act as
containers (class-like) and functions; everything else (names, callee names) is found with
field lookups and identifier-leaf heuristics that work across tree-sitter grammars.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .languages import parser_for

CLASS_TYPES = {
    "java": {"class_declaration", "interface_declaration", "enum_declaration", "record_declaration",
             "annotation_type_declaration"},
    "kotlin": {"class_declaration", "object_declaration"},
    "python": {"class_definition"},
    "typescript": {"class_declaration", "abstract_class_declaration", "interface_declaration"},
    "tsx": {"class_declaration", "abstract_class_declaration", "interface_declaration"},
    "javascript": {"class_declaration"},
    "go": {"type_spec"},
    "rust": {"struct_item", "enum_item", "trait_item", "impl_item", "mod_item"},
    "php": {"class_declaration", "interface_declaration", "trait_declaration", "enum_declaration"},
    "ruby": {"class", "module"},
    "cpp": {"class_specifier", "struct_specifier", "namespace_definition"},
    "csharp": {"class_declaration", "interface_declaration", "struct_declaration", "record_declaration",
               "enum_declaration"},
    "scala": {"class_definition", "object_definition", "trait_definition"},
    "swift": {"class_declaration", "protocol_declaration"},
}
FUNC_TYPES = {
    "java": {"method_declaration", "constructor_declaration"},
    "kotlin": {"function_declaration"},
    "python": {"function_definition"},
    "typescript": {"function_declaration", "method_definition", "generator_function_declaration"},
    "tsx": {"function_declaration", "method_definition", "generator_function_declaration"},
    "javascript": {"function_declaration", "method_definition", "generator_function_declaration"},
    "go": {"function_declaration", "method_declaration"},
    "rust": {"function_item"},
    "php": {"method_declaration", "function_definition"},
    "ruby": {"method", "singleton_method"},
    "c": {"function_definition"},
    "cpp": {"function_definition"},
    "csharp": {"method_declaration", "constructor_declaration", "local_function_statement"},
    "scala": {"function_definition"},
    "swift": {"function_declaration"},
}
CALL_TYPES = {
    "java": {"method_invocation", "object_creation_expression"},
    "kotlin": {"call_expression"},
    "python": {"call"},
    "typescript": {"call_expression", "new_expression"},
    "tsx": {"call_expression", "new_expression"},
    "javascript": {"call_expression", "new_expression"},
    "go": {"call_expression"},
    "rust": {"call_expression", "macro_invocation"},
    "php": {"function_call_expression", "member_call_expression", "scoped_call_expression",
            "object_creation_expression"},
    "ruby": {"call"},
    "c": {"call_expression"},
    "cpp": {"call_expression"},
    "csharp": {"invocation_expression", "object_creation_expression"},
    "scala": {"call_expression"},
    "swift": {"call_expression"},
}
JS_LIKE = {"typescript", "tsx", "javascript"}
FUNC_VALUE_TYPES = {"arrow_function", "function_expression", "function"}
IDENT_TYPES = {"identifier", "simple_identifier", "type_identifier", "property_identifier",
               "field_identifier", "constant", "name"}

_THROW_RE = re.compile(r"\b(?:throw\s+new|raise)\s+([A-Z][A-Za-z0-9_]*)")
_SPRING_ROUTE_RE = re.compile(
    r"@(Get|Post|Put|Delete|Patch|Request)Mapping\s*\(\s*(?:(?:value|path)\s*=\s*)?\{?\s*\"([^\"]*)\"")
_PY_ROUTE_RE = re.compile(r"@\w+(?:\.\w+)*\.(get|post|put|delete|patch|route|api_route)\(\s*[rf]?[\"']([^\"']+)")
_EXPRESS_ROUTE_RE = re.compile(r"\b(?:app|router|server)\.(get|post|put|delete|patch|all)\(\s*[\"'`]([^\"'`]+)")
_STRING_RE = re.compile(r"\"((?:[^\"\\\n]|\\.)*)\"|'((?:[^'\\\n]|\\.)*)'|`([^`]*)`")
_PATHLIKE_RE = re.compile(r"^/[A-Za-z0-9_\-{}:$<>.]+(?:/[A-Za-z0-9_\-{}:$<>.]*)+$")
_SQL_TABLE_RE = re.compile(r"(?i)\b(?:from|join|into|update|table)\s+([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)?)")
_SQL_HINT_RE = re.compile(r"(?i)\b(select|insert|update|delete|merge)\b")
_PATH_PARAM_RE = re.compile(r"\{[^}/]*\}|:[A-Za-z_][A-Za-z0-9_]*|<[^>/]*>|\$\{[^}]*\}")
_DECISION_RE = re.compile(r"\b(if|for|while|case|catch|elif|except|when)\b|&&|\|\||\?\s")
_JAVA_PKG_RE = re.compile(r"^\s*package\s+([A-Za-z0-9_.]+)", re.M)


@dataclass
class SymbolInfo:
    kind: str                      # class | method | function
    name: str
    qualified_name: str
    start_line: int
    end_line: int
    parent: int | None = None      # index into the symbols list
    ccn: int | None = None
    nloc: int | None = None
    params: int | None = None
    is_core: bool = False
    is_boilerplate: bool = False
    throws: list[str] = field(default_factory=list)
    calls: list[str] = field(default_factory=list)
    endpoints: list[tuple[str, str]] = field(default_factory=list)   # (kind, value)
    header_end_line: int | None = None                                # classes: last header line


@dataclass
class ChunkInfo:
    start_line: int
    end_line: int
    body: str
    symbol: int | None = None       # index into symbols
    heading: str | None = None


@dataclass
class FileAnalysis:
    language: str | None
    parsed: bool
    symbols: list[SymbolInfo]
    chunks: list[ChunkInfo]


def normalize_route(path: str) -> str | None:
    path = path.split("?", 1)[0].strip()
    if not path.startswith("/"):
        path = "/" + path
    path = _PATH_PARAM_RE.sub("{}", path)
    path = re.sub(r"/{2,}", "/", path).rstrip("/")
    return path or None


def _join_route(prefix: str | None, path: str) -> str | None:
    if prefix:
        return normalize_route(prefix.rstrip("/") + "/" + path.lstrip("/"))
    return normalize_route(path)


_DECLARATOR_NAME_TYPES = {"identifier", "field_identifier", "qualified_identifier", "destructor_name",
                          "operator_name", "type_identifier"}


def _node_name(node) -> str | None:
    if node.type == "function_definition" and node.child_by_field_name("declarator") is not None:
        # C/C++: int Foo::bar(int) -> declarator chain function_declarator -> qualified_identifier
        d = node.child_by_field_name("declarator")
        while d is not None and d.type not in _DECLARATOR_NAME_TYPES:
            d = d.child_by_field_name("declarator")
        if d is not None:
            if d.type == "qualified_identifier":
                n = d.child_by_field_name("name")
                return (n or d).text.decode("utf-8", "replace")
            return d.text.decode("utf-8", "replace")
    if node.type == "impl_item":  # rust: impl Trait for Type / impl Type
        t = node.child_by_field_name("type")
        if t is not None:
            return t.text.decode("utf-8", "replace").split("<", 1)[0]
    n = node.child_by_field_name("name")
    if n is not None:
        return n.text.decode("utf-8", "replace")
    for c in node.named_children:
        if c.type in IDENT_TYPES:
            return c.text.decode("utf-8", "replace")
    return None


def _last_ident(node) -> str | None:
    """Rightmost identifier-like leaf of an expression (callee name heuristic)."""
    stack, last = [node], None
    best_end = -1
    while stack:
        n = stack.pop()
        if n.type in IDENT_TYPES and n.end_byte >= best_end:
            last, best_end = n, n.end_byte
        if n.type in {"arguments", "argument_list", "value_arguments", "call_suffix",
                      "type_arguments", "lambda_literal", "annotated_lambda"}:
            continue
        stack.extend(n.children)
    return last.text.decode("utf-8", "replace") if last is not None else None


def _callee(node, lang: str) -> str | None:
    if lang == "java" and node.type == "method_invocation":
        n = node.child_by_field_name("name")
        return n.text.decode() if n is not None else None
    if node.type in {"object_creation_expression", "new_expression"}:
        t = node.child_by_field_name("type") or node.child_by_field_name("constructor")
        return _last_ident(t) if t is not None else None
    for fname in ("name", "method"):  # php member/scoped calls, ruby calls: receiver.method(...)
        n = node.child_by_field_name(fname)
        if n is not None and n.type in IDENT_TYPES:
            return n.text.decode("utf-8", "replace")
    fn = node.child_by_field_name("function") or node.child_by_field_name("macro")
    if fn is None and node.named_children:
        fn = node.named_children[0]
    return _last_ident(fn) if fn is not None else None


def _leading_comment_row(node) -> int:
    """0-based start row including directly preceding comment siblings (Javadoc, //, #)."""
    row = node.start_point[0]
    prev = node.prev_sibling
    while prev is not None and "comment" in prev.type and prev.end_point[0] >= row - 1:
        row = prev.start_point[0]
        prev = prev.prev_sibling
    return row


def _go_receiver(node) -> str | None:
    recv = node.child_by_field_name("receiver")
    if recv is None:
        return None
    stack = [recv]
    while stack:
        n = stack.pop()
        if n.type == "type_identifier":
            return n.text.decode()
        stack.extend(reversed(n.children))
    return None


def _module_prefix(lang: str | None, path: str, text: str) -> str:
    if lang in {"java", "kotlin"}:
        m = _JAVA_PKG_RE.search(text[:5000])
        if m:
            return m.group(1)
    stem = path.rsplit(".", 1)[0]
    return stem.replace("/", ".")


class CodeAnalyzer:
    def __init__(self, *, core_ccn: int = 10, trivial_ccn: int = 2,
                 boilerplate_class_regex: list[str] | None = None,
                 accessor_regex: list[str] | None = None,
                 fallback_lines: int = 80, overlap_lines: int = 10, max_symbol_lines: int = 200,
                 use_ast: bool = True):
        self.core_ccn = core_ccn
        self.trivial_ccn = trivial_ccn
        self.bp_class = [re.compile(r) for r in (boilerplate_class_regex or [])]
        self.accessor = [re.compile(r) for r in (accessor_regex or [])]
        self.fallback_lines = fallback_lines
        self.overlap = overlap_lines
        self.max_symbol_lines = max_symbol_lines
        self.use_ast = use_ast

    # ------------------------------------------------------------------ public

    def analyze(self, path: str, text: str, language: str | None) -> FileAnalysis:
        lines = text.split("\n")
        parser = parser_for(language) if (language and self.use_ast and language in FUNC_TYPES) else None
        if parser is None:
            return FileAnalysis(language, False, [], self._windows(lines, 1, len(lines)))
        tree = parser.parse(text.encode("utf-8"))
        symbols = self._symbols(tree.root_node, language, path, text)
        self._complexity(path, text, language, symbols)
        self._signals(symbols, lines)
        chunks = self._chunks(symbols, lines)
        return FileAnalysis(language, True, symbols, chunks)

    def windows(self, text: str) -> list[ChunkInfo]:
        lines = text.split("\n")
        return self._windows(lines, 1, len(lines))

    # ------------------------------------------------------------------ AST walk

    def _symbols(self, root, lang: str, path: str, text: str) -> list[SymbolInfo]:
        class_types, func_types = CLASS_TYPES.get(lang, set()), FUNC_TYPES.get(lang, set())
        call_types = CALL_TYPES.get(lang, set())
        module = _module_prefix(lang, path, text)
        symbols: list[SymbolInfo] = []

        def qualify(parent: int | None, name: str, is_func: bool) -> str:
            if parent is None:
                return f"{module}#{name}" if is_func else f"{module}.{name}"
            base = symbols[parent].qualified_name
            return f"{base}#{name}" if is_func else f"{base}.{name}"

        def add(kind: str, name: str, node, parent: int | None, range_node=None) -> int:
            rn = range_node or node
            sym = SymbolInfo(kind=kind, name=name, qualified_name=qualify(parent, name, kind != "class"),
                             start_line=_leading_comment_row(rn) + 1, end_line=rn.end_point[0] + 1,
                             parent=parent)
            symbols.append(sym)
            return len(symbols) - 1

        def visit(node, parent: int | None, func_owner: int | None, range_override=None) -> None:
            t = node.type
            if t == "decorated_definition":  # python: keep decorators inside the symbol range
                inner = node.child_by_field_name("definition")
                for c in node.children:
                    if inner is None or c.id != inner.id:
                        visit(c, parent, func_owner)
                if inner is not None:
                    visit(inner, parent, func_owner, range_override=node)
                return
            if t in class_types:
                name = _node_name(node)
                if name:
                    idx = add("class", name, node, parent, range_override)
                    body = node.child_by_field_name("body")
                    if body is None:
                        for c in node.named_children:
                            if c.type.endswith("body"):
                                body = c
                                break
                    first_member = None
                    if body is not None:
                        for c in body.named_children:
                            if c.type in func_types or c.type in class_types or c.type == "decorated_definition":
                                first_member = c
                                break
                    symbols[idx].header_end_line = (_leading_comment_row(first_member) if first_member is not None
                                                    else symbols[idx].end_line)
                    for c in node.children:
                        visit(c, idx, None)
                    return
            if t in func_types:
                name = _node_name(node)
                owner = parent
                if lang == "go" and t == "method_declaration":
                    recv = _go_receiver(node)
                    if recv:
                        name = f"{recv}.{name}"
                if name:
                    kind = "method" if (owner is not None and symbols[owner].kind == "class") or t in {
                        "method_declaration", "method_definition", "constructor_declaration"} else "function"
                    idx = add(kind, name, node, owner, range_override)
                    for c in node.children:
                        visit(c, owner, idx)
                    return
            if lang in JS_LIKE and t == "variable_declarator":
                value = node.child_by_field_name("value")
                if value is not None and value.type in FUNC_VALUE_TYPES:
                    name = _node_name(node)
                    if name:
                        decl = node.parent if node.parent is not None else node
                        if decl.parent is not None and decl.parent.type == "export_statement":
                            decl = decl.parent
                        idx = add("function", name, node, parent, range_override or decl)
                        for c in value.children:
                            visit(c, parent, idx)
                        return
            if t in call_types and func_owner is not None:
                callee = _callee(node, lang)
                if callee and callee not in symbols[func_owner].calls:
                    symbols[func_owner].calls.append(callee)
            for c in node.children:
                visit(c, parent, func_owner)

        visit(root, None, None)
        return symbols

    # ------------------------------------------------------------------ metrics

    def _complexity(self, path: str, text: str, lang: str, symbols: list[SymbolInfo]) -> None:
        funcs = [s for s in symbols if s.kind != "class"]
        if not funcs:
            return
        found = []
        try:
            import lizard

            found = lizard.analyze_file.analyze_source_code(path, text).function_list
        except Exception:
            found = []
        by_line: dict[int, list] = {}
        for f in found:
            by_line.setdefault(f.start_line, []).append(f)
        for s in funcs:
            match = None
            short = s.name.split(".")[-1]
            for line in range(s.start_line, min(s.end_line, s.start_line + 15) + 1):
                for f in by_line.get(line, []):
                    if f.name.split("::")[-1].split(".")[-1] == short:
                        match = f
                        break
                if match:
                    break
            if match is not None:
                s.ccn, s.nloc, s.params = match.cyclomatic_complexity, match.nloc, len(match.parameters)

    def _signals(self, symbols: list[SymbolInfo], lines: list[str]) -> None:
        class_prefix: dict[int, str] = {}
        for i, s in enumerate(symbols):
            body = "\n".join(lines[s.start_line - 1:s.end_line])
            if s.kind == "class":
                s.is_boilerplate = any(r.search(s.name) for r in self.bp_class)
                header = "\n".join(lines[s.start_line - 1:(s.header_end_line or s.start_line)])
                m = _SPRING_ROUTE_RE.search(header)
                if m:
                    class_prefix[i] = m.group(2)
                continue
            if s.ccn is None:
                s.ccn = 1 + len(_DECISION_RE.findall(body))
                s.nloc = sum(1 for ln in body.split("\n") if ln.strip())
            s.is_core = s.ccn >= self.core_ccn
            short = s.name.split(".")[-1]
            owner_bp = s.parent is not None and symbols[s.parent].is_boilerplate
            is_accessor = any(r.match(short) for r in self.accessor) and (s.ccn or 1) <= self.trivial_ccn
            s.is_boilerplate = owner_bp or (is_accessor and (s.nloc or 0) <= 8)
            s.throws = sorted(set(_THROW_RE.findall(body)))
            self._endpoints(s, body, class_prefix.get(s.parent) if s.parent is not None else None)

    def _endpoints(self, s: SymbolInfo, body: str, prefix: str | None) -> None:
        routes, raw_routes = set(), set()
        for rx in (_SPRING_ROUTE_RE, _PY_ROUTE_RE, _EXPRESS_ROUTE_RE):
            for m in rx.finditer(body):
                raw_routes.add(m.group(2))
                r = _join_route(prefix, m.group(2))
                if r:
                    routes.add(r)
        for r in sorted(routes):
            s.endpoints.append(("http_route", r))
        seen = set(routes)
        tables = set()
        for m in _STRING_RE.finditer(body):
            lit = next(g for g in m.groups() if g is not None)
            if lit in raw_routes:
                continue
            if _PATHLIKE_RE.match(lit) and not lit.startswith("//"):
                r = normalize_route(lit)
                if r and r not in seen:
                    seen.add(r)
                    s.endpoints.append(("http_client", r))
            elif _SQL_HINT_RE.search(lit):
                for t in _SQL_TABLE_RE.findall(lit):
                    tables.add(t.lower())
        for t in sorted(tables):
            s.endpoints.append(("db_table", t))

    # ------------------------------------------------------------------ chunks

    def _windows(self, lines: list[str], start: int, end: int, symbol: int | None = None,
                 size: int | None = None) -> list[ChunkInfo]:
        size = size or self.fallback_lines
        step = max(1, size - self.overlap)
        out = []
        line = start
        while line <= end:
            stop = min(end, line + size - 1)
            body = "\n".join(lines[line - 1:stop])
            if body.strip():
                out.append(ChunkInfo(line, stop, body, symbol))
            if stop >= end:
                break
            line += step
        return out

    def _chunks(self, symbols: list[SymbolInfo], lines: list[str]) -> list[ChunkInfo]:
        chunks: list[ChunkInfo] = []
        covered = bytearray(len(lines) + 2)
        for i, s in enumerate(symbols):
            if s.kind == "class":
                has_members = (s.header_end_line or s.end_line) < s.end_line
                end = min(s.header_end_line or s.end_line, s.start_line + self.fallback_lines - 1) \
                    if has_members else s.end_line
                end = max(end, s.start_line)
                chunks.extend(self._windows(lines, s.start_line, end, i, self.max_symbol_lines))
                for ln in range(s.start_line, end + 1):
                    covered[ln] = 1
                if not has_members:
                    for ln in range(s.start_line, s.end_line + 1):
                        covered[ln] = 1
            else:
                chunks.extend(self._windows(lines, s.start_line, s.end_line, i, self.max_symbol_lines))
                for ln in range(s.start_line, s.end_line + 1):
                    covered[ln] = 1
        # also mark the bodies of classes with members as covered by their member chunks/headers
        for s in symbols:
            if s.kind == "class":
                body_lines = [ln for ln in range(s.start_line, s.end_line + 1) if not covered[ln]]
                if all(not lines[ln - 1].strip() or lines[ln - 1].strip() in {"}", "};", "end"}
                       for ln in body_lines):
                    for ln in body_lines:
                        covered[ln] = 1
        # leftover top-level regions (constants, config objects, scripts)
        start = None
        for ln in range(1, len(lines) + 2):
            free = ln <= len(lines) and not covered[ln]
            if free and start is None:
                start = ln
            elif not free and start is not None:
                region = lines[start - 1:ln - 1]
                meaningful = [x for x in region if x.strip() and not x.strip().startswith(("import ", "from ", "package ", "#include", "using "))]
                if len(meaningful) >= 3:
                    chunks.extend(self._windows(lines, start, ln - 1))
                start = None
        chunks.sort(key=lambda c: (c.start_line, c.end_line))
        return chunks
