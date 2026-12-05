from __future__ import annotations

from ara.bench.swe import apply_overlay, parse_overlay

ORIGINAL = "Title\n```js\nfoo()\n```\ntext\n```\nTrace: x\n```\nmore"


def test_overlay_reinserts_code_blocks_and_appends_unreferenced():
    ov = parse_overlay("<!-- note -->\n### a__b-1\n제목\n[[CODE:1]]\n설명\n\n### a__b-2\n다른 건\n")
    assert set(ov) == {"a__b-1", "a__b-2"}
    text = apply_overlay(ORIGINAL, ov["a__b-1"])
    assert "제목\n```js\nfoo()\n```\n설명" in text
    assert text.endswith("```\nTrace: x\n```")          # block 2 was not referenced -> appended
    assert apply_overlay(ORIGINAL, "[[CODE:9]] 없음").startswith(" 없음")
