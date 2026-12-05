from ara.parse.code import CodeAnalyzer, normalize_route
from ara.parse.languages import classify
from ara.parse.markdown import sections, split_frontmatter
from tests.conftest import ORDER_API, needs_grammars

A = CodeAnalyzer(boilerplate_class_regex=[r"(Dto|Vo)$"], accessor_regex=[r"^(get|set|is)[A-Z_]"])


def test_normalize_route():
    assert normalize_route("/v1/orders/{id}/cancel/") == "/v1/orders/{}/cancel"
    assert normalize_route("/users/:userId") == "/users/{}"
    assert normalize_route("/a/${x}?q=1") == "/a/{}"


def test_classify():
    assert classify("src/main/java/A.java") == "source"
    assert classify("src/test/java/ATest.java") == "test"
    assert classify("README.md") == "doc"
    assert classify("application.yml") == "config"
    assert classify("dist/app.min.js") == "generated"
    assert classify("image.png") is None


@needs_grammars
def test_java_symbols_routes_and_complexity():
    src = ORDER_API["src/main/java/com/acme/order/OrderCancelController.java"]
    r = A.analyze("OrderCancelController.java", src, "java")
    names = {s.qualified_name: s for s in r.symbols}
    m = names["com.acme.order.OrderCancelController#cancel"]
    assert ("http_route", "/v1/orders/{}/cancel") in m.endpoints
    assert not any(k == "http_client" for k, _ in m.endpoints)
    assert "cancelOrder" in m.calls

    svc = A.analyze("S.java", ORDER_API["src/main/java/com/acme/order/OrderCancelService.java"], "java")
    cancel = next(s for s in svc.symbols if s.name == "cancelOrder")
    assert cancel.ccn >= 8 and cancel.ccn is not None
    assert "OrderNotFoundException" in cancel.throws


@needs_grammars
def test_boilerplate_dto():
    r = A.analyze("OrderDto.java", ORDER_API["src/main/java/com/acme/order/OrderDto.java"], "java")
    assert all(s.is_boilerplate for s in r.symbols)


@needs_grammars
def test_python_decorated_function_once():
    src = '@app.get("/v1/x/{id}")\ndef handler(id):\n    return db.q("select * from tb_x")\n'
    r = A.analyze("m.py", src, "python")
    funcs = [s for s in r.symbols if s.name == "handler"]
    assert len(funcs) == 1 and funcs[0].start_line == 1
    assert ("http_route", "/v1/x/{}") in funcs[0].endpoints
    assert ("db_table", "tb_x") in funcs[0].endpoints


@needs_grammars
def test_ts_arrow_function_and_template_client():
    src = "export const f = (x: number) => g(x);\nclass C { m(id) { return http.get(`/v1/a/${id}`) } }\n"
    r = A.analyze("a.ts", src, "typescript")
    names = {s.name for s in r.symbols}
    assert {"f", "C", "m"} <= names
    m = next(s for s in r.symbols if s.name == "m")
    assert ("http_client", "/v1/a/{}") in m.endpoints


def test_unparsed_language_falls_back_to_windows():
    r = A.analyze("x.hs", "main = print 1\n" * 5, "haskell")
    assert not r.parsed and r.chunks


def test_markdown_sections_and_frontmatter():
    text = "---\ntitle: T\n---\n# A\nintro\n## B\nbody\n```\n# not heading\n```\n"
    meta, body, offset = split_frontmatter(text)
    assert meta["title"] == "T" and offset == 3
    secs = sections(body, line_offset=offset)
    assert [s.heading for s in secs] == ["A", "A > B"]
    assert secs[0].start_line == 4


def test_indexing_never_downloads_grammars(monkeypatch):
    import tree_sitter_language_pack as tslp

    from ara.parse.languages import parser_for

    def boom(*a, **k):
        raise AssertionError("network download attempted during indexing")

    monkeypatch.setattr(tslp, "download", boom)
    monkeypatch.setattr(tslp, "get_language", boom)
    parser_for.cache_clear()
    if "rust" not in tslp.downloaded_languages():
        assert parser_for("rust") is None
    parser_for.cache_clear()


@needs_grammars
def test_more_languages_symbols_and_calls():
    from ara.parse.languages import cached_grammars

    cases = {
        "rust": ("x.rs", "struct S{}\nimpl S { pub fn cancel(&self){ self.find(1); } }\n", "x.S#cancel", "find"),
        "php": ("x.php", "<?php\nclass O { public function cancel($id) { return $this->repo->find($id); } }\n",
                "x.O#cancel", "find"),
        "ruby": ("x.rb", "class A\n  def cancel(id)\n    repo.find(id)\n  end\nend\n", "x.A#cancel", "find"),
        "cpp": ("x.cpp", "class A { public: int cancel(int id) { return find(id); } };\n", "x.A#cancel", "find"),
    }
    for lang, (path, src, qname, callee) in cases.items():
        if lang not in cached_grammars():
            continue
        r = A.analyze(path, src, lang)
        sym = next(s for s in r.symbols if s.qualified_name == qname)
        assert callee in sym.calls, (lang, sym.calls)
