"""OL#308: the FAKE_LLM echo must not corrupt Markdown table rows.

Prefixing a table row before its leading pipe (``[zh] | Alpha Cell | Beta
Cell |``) breaks table parsing downstream and loses cells. The prefix goes
inside the first cell of the first data row (``| [zh] Alpha Cell | Beta Cell
|``) so the row stays valid, and separator rows are left untouched. A
table-only unit must still differ from its source, otherwise OL's
fail-closed untranslated check rejects it.
"""
from __future__ import annotations

import asyncio

from ol_pool.fake import _FakeModelPool


def _translate(source: str, target_lang: str = "zh") -> str:
    pool = _FakeModelPool()
    return asyncio.run(pool.translate(source, source_lang="en", target_lang=target_lang))


class TestFakeEchoTablePreservation:
    def test_table_only_source_prefixes_first_cell_of_first_data_row(self):
        source = "| Alpha Cell | Beta Cell |\n|---|---|\n| Gamma Cell | Delta Cell |"
        assert _translate(source) == (
            "| [zh] Alpha Cell | Beta Cell |\n|---|---|\n| Gamma Cell | Delta Cell |"
        )

    def test_table_only_unit_differs_from_source(self):
        source = "| Alpha Cell | Beta Cell |\n|---|---|"
        assert _translate(source) != source

    def test_separator_row_is_never_prefixed(self):
        source = "|---|---|\n| Alpha Cell | Beta Cell |"
        assert _translate(source) == (
            "|---|---|\n| [zh] Alpha Cell | Beta Cell |"
        )

    def test_prefix_lands_on_heading_not_table_rows(self):
        source = "## Results\n| Alpha Cell | Beta Cell |\n|---|---|"
        assert _translate(source) == (
            "[zh] ## Results\n| Alpha Cell | Beta Cell |\n|---|---|"
        )

    def test_normal_text_still_gets_prefix(self):
        assert _translate("Hello there.") == "[zh] Hello there."
