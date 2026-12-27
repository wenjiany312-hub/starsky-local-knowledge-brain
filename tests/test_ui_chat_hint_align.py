"""AI 整理底部发送边界提示与聊天输入框/消息区居中对齐回归测试。"""
from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
INDEX_HTML = REPO_ROOT / "index.html"


class _DomTreeParser(HTMLParser):
    """Lightweight DOM tree builder for verifying element nesting in index.html."""

    VOID_TAGS = {
        "area", "base", "br", "col", "embed", "hr", "img", "input",
        "link", "meta", "param", "source", "track", "wbr",
    }

    def __init__(self) -> None:
        super().__init__()
        self.root: dict = {"tag": "root", "attrs": {}, "children": [], "parent": None}
        self._stack = [self.root]
        self._skip_text_tag: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._skip_text_tag:
            return
        node = {
            "tag": tag,
            "attrs": {k: (v or "") for k, v in attrs},
            "children": [],
            "parent": self._stack[-1],
        }
        self._stack[-1]["children"].append(node)
        if tag in ("script", "style"):
            self._skip_text_tag = tag
            return
        if tag not in self.VOID_TAGS:
            self._stack.append(node)

    def handle_endtag(self, tag: str) -> None:
        if self._skip_text_tag:
            if tag == self._skip_text_tag:
                self._skip_text_tag = None
            return
        for idx in range(len(self._stack) - 1, 0, -1):
            if self._stack[idx]["tag"] == tag:
                del self._stack[idx:]
                break


def _parse_dom(html_text: str) -> dict:
    parser = _DomTreeParser()
    parser.feed(html_text)
    return parser.root


def _walk(node: dict):
    yield node
    for child in node["children"]:
        yield from _walk(child)


def _classes(node: dict) -> set[str]:
    return set(node["attrs"].get("class", "").split())


def _find_by_id(root: dict, elem_id: str) -> dict | None:
    for node in _walk(root):
        if node["attrs"].get("id") == elem_id:
            return node
    return None


def _find_by_class(root: dict, cls: str) -> list[dict]:
    return [node for node in _walk(root) if cls in _classes(node)]


def _extract_css_blocks(html_text: str) -> list[tuple[str, str]]:
    style_match = re.search(r"<style>(.*?)</style>", html_text, re.DOTALL)
    assert style_match, "<style> block missing in index.html"
    css = re.sub(r"/\*.*?\*/", "", style_match.group(1), flags=re.DOTALL)
    return [(sel.strip(), body.strip()) for sel, body in re.findall(r"([^{}]+)\{([^{}]+)\}", css)]


def test_send_boundary_shares_centered_track_with_ai_composer():
    html_text = INDEX_HTML.read_text(encoding="utf-8")
    root = _parse_dom(html_text)

    send_boundary = _find_by_id(root, "sendBoundary")
    assert send_boundary is not None, "#sendBoundary missing"

    composer_inner = send_boundary["parent"]
    assert composer_inner is not None and "ai-composer-inner" in _classes(composer_inner), (
        "#sendBoundary must be a direct child of .ai-composer-inner"
    )

    composer_wrap = composer_inner["parent"]
    assert composer_wrap is not None and "ai-composer-wrap" in _classes(composer_wrap), (
        ".ai-composer-inner must be placed inside .ai-composer-wrap"
    )

    sibling_composers = [c for c in composer_inner["children"] if "ai-composer" in _classes(c)]
    assert len(sibling_composers) == 1, ".ai-composer must sit inside the same .ai-composer-inner track"

    # #sendBoundary precedes .ai-composer inside the shared container
    child_ids_and_classes = [
        (c["attrs"].get("id", ""), _classes(c)) for c in composer_inner["children"]
    ]
    idx_hint = next(i for i, (eid, _) in enumerate(child_ids_and_classes) if eid == "sendBoundary")
    idx_box = next(i for i, (_, cls) in enumerate(child_ids_and_classes) if "ai-composer" in cls)
    assert idx_hint < idx_box


def test_ai_composer_inner_css_matches_ai_feed_inner_in_all_modes():
    html_text = INDEX_HTML.read_text(encoding="utf-8")
    blocks = _extract_css_blocks(html_text)

    inner_rules = [body for sel, body in blocks if sel == ".ai-composer-inner"]
    assert inner_rules, ".ai-composer-inner CSS rule missing"
    inner_body = "\n".join(inner_rules)
    assert re.search(r"max-width\s*:\s*980px\b", inner_body)
    assert re.search(r"margin\s*:\s*0\s+auto\b", inner_body)

    # .ai-composer itself must expand to fill .ai-composer-inner without a conflicting 980px cap
    composer_rules = [body for sel, body in blocks if sel == ".ai-composer"]
    assert composer_rules, ".ai-composer CSS rule missing"
    composer_body = "\n".join(composer_rules)
    assert not re.search(r"max-width\s*:\s*980px\b", composer_body)

    # Wide-canvas & focus-mode expand both .ai-feed-inner and .ai-composer-inner identically
    wide_blocks = [
        (sel, body)
        for sel, body in blocks
        if ".workspace.wide-canvas .ai-composer-inner" in sel
        and ".workspace.focus-mode .ai-composer-inner" in sel
    ]
    assert wide_blocks, "wide-canvas / focus-mode must expand .ai-composer-inner"
    for sel, body in wide_blocks:
        assert ".workspace.wide-canvas .ai-feed-inner" in sel
        assert ".workspace.focus-mode .ai-feed-inner" in sel
        assert re.search(r"max-width\s*:\s*min\(1440px,\s*96%\)", body)

    # #sendBoundary must not introduce horizontal left offset relative to .ai-composer-inner
    boundary_rules = [body for sel, body in blocks if sel == "#sendBoundary"]
    assert boundary_rules
    assert re.search(r"padding\s*:\s*4px\s+0\b", "\n".join(boundary_rules))


def test_sibling_chat_and_search_hints_stay_inside_shared_tracks():
    html_text = INDEX_HTML.read_text(encoding="utf-8")
    root = _parse_dom(html_text)

    # Fullscreen reader chat status & input share .reader-chat-inner
    reader_info = _find_by_id(root, "readerChatContextInfo")
    assert reader_info is not None
    status_row = reader_info["parent"]
    assert status_row is not None and "reader-chat-status-row" in _classes(status_row)
    reader_inner = status_row["parent"]
    assert reader_inner is not None and "reader-chat-inner" in _classes(reader_inner)
    assert any("reader-chat-input-row" in _classes(c) for c in reader_inner["children"])

    # Local search meta bar & search input share .search-box-wrap
    search_meta = _find_by_class(root, "search-meta-bar")
    assert len(search_meta) == 1
    search_wrap = search_meta[0]["parent"]
    assert search_wrap is not None and "search-box-wrap" in _classes(search_wrap)
    assert any("search-input-bar" in _classes(c) for c in search_wrap["children"])

    # Dual themes keep semantic color tokens intact
    assert 'html[data-theme="dark"]' in html_text
    assert "--ink-secondary:" in html_text
    assert "--bg-canvas:" in html_text
