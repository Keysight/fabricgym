"""S1 deeper end-to-end: generate a real report with a crafted topology
name and parse the resulting HTML to confirm no executable attribute
was injected. Upstream test uses substring assertions; this one parses.
"""

from __future__ import annotations

import html.parser

import plotly.graph_objects as go
import pytest

from fabricgym._reporting._common import fig_to_html


class _AttrCollector(html.parser.HTMLParser):
    """Collect all (tag, attr_name, attr_value) triples from an HTML blob."""

    def __init__(self) -> None:
        super().__init__()
        self.attrs: list[tuple[str, str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for k, v in attrs:
            self.attrs.append((tag, k, v or ""))


_FAKE_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01"
    b"\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde\x00"
    b"\x00\x00\x0cIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00"
    b"\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82"
)


@pytest.mark.unit
class TestReportXSSParsed:
    ATTR_BREAK_ATTACK = '" onmouseover="alert(1)'
    TAG_INJECTION_ATTACK = "<script>alert(1)</script>"
    SVG_ATTACK = "<svg onload=alert(1)>"

    @pytest.fixture(autouse=True)
    def _stub_to_image(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # Kaleido v1 requires Chrome which may not be available in CI.
        monkeypatch.setattr(go.Figure, "to_image", lambda self, **kw: _FAKE_PNG)

    @pytest.mark.parametrize(
        "evil_name",
        [ATTR_BREAK_ATTACK, TAG_INJECTION_ATTACK, SVG_ATTACK],
    )
    def test_crafted_name_produces_no_executable_attributes(self, evil_name: str) -> None:
        # Pass the crafted string as both name (div_id/alt) and title (h4)
        # to exercise both escaping paths in the shared fig_to_html.
        html_blob = fig_to_html(evil_name, evil_name, go.Figure(), interactive=False)

        # Parse and inspect every attribute in the emitted HTML.
        collector = _AttrCollector()
        collector.feed(html_blob)

        # No event-handler attribute (onmouseover, onclick, onload, etc.)
        # must appear on any tag. The pre-fix code would create
        # <img ... alt="" onmouseover="alert(1)"> which would parse as a
        # real onmouseover attribute.
        event_attrs = [
            (tag, name, val) for (tag, name, val) in collector.attrs if name.startswith("on")
        ]
        assert not event_attrs, (
            f"report contains executable event-handler attribute(s): {event_attrs}\n"
            f"html snippet: {html_blob[:500]}"
        )

    def test_script_tag_does_not_appear_as_element(self) -> None:
        """<script> in the name must render as text, not open a new element."""
        html_blob = fig_to_html(
            self.TAG_INJECTION_ATTACK, self.TAG_INJECTION_ATTACK, go.Figure(), interactive=False
        )

        seen_tags: list[str] = []

        class _TagCollector(html.parser.HTMLParser):
            def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
                seen_tags.append(tag)

        _TagCollector().feed(html_blob)
        # Only legitimate tags: div, h4, img. No script.
        assert "script" not in seen_tags
