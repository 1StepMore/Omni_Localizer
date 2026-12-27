"""OL#328 defect 3: bare ``#NN`` reference anchors must not reach the product.

OPP emits ``#46``-style anchors where a figure/paragraph belongs. They are
shielded by ``ol_md.shield.ISSUE_PATTERN`` as machine tokens and restored
verbatim by ``unshield_markdown``, so they showed up in the product (the
``#46``–``#63`` run in ``.goal5_samples/ol02-haier.txt``).

The CLI and MCP MD paths now drop anchors that were standalone lines in the
source, via ``ol_post.cleanup.strip_reference_placeholders`` — after unshield,
against the unshielded source. A genuine in-prose reference
(``Fixed in #1234.``) is untouched.
"""

import asyncio

from ol_md.pipeline import MDRepairPipeline


def _run_cli_translate(tmp_path, content: str) -> str:
    from ol_cli import _translate_md_async

    input_path = tmp_path / "in.md"
    input_path.write_text(content, encoding="utf-8")
    output_dir = tmp_path / "out"
    output_dir.mkdir()
    asyncio.run(_translate_md_async(input_path, output_dir, None, "zh", "en"))
    return (output_dir / "in.md").read_text(encoding="utf-8")


def test_cli_path_drops_standalone_anchor(tmp_path):
    text = _run_cli_translate(
        tmp_path, "para one\n#46\npara two\n#47\npara three\n",
    )
    assert "#46" not in text
    assert "#47" not in text
    assert "para one" in text and "para two" in text and "para three" in text


def test_repair_pipeline_does_not_touch_in_prose_issue_reference():
    source = "Fixed in #1234."
    assert MDRepairPipeline().repair("Fixed in #1234.", source, {}) == "Fixed in #1234."


def test_helper_removes_standalone_anchor():
    from ol_post.cleanup import strip_reference_placeholders

    source = "para one\n#46\npara two\n#47\npara three"
    translated = "para one\n#46\npara two\n#47\npara three"
    out = strip_reference_placeholders(translated, source)
    assert "#46" not in out
    assert "#47" not in out


def test_helper_keeps_in_prose_issue_reference():
    from ol_post.cleanup import strip_reference_placeholders

    assert strip_reference_placeholders(
        "Fixed in #1234.", "Fixed in #1234.",
    ) == "Fixed in #1234."


def test_helper_removes_longer_anchor_before_shorter_prefix():
    from ol_post.cleanup import strip_reference_placeholders

    out = strip_reference_placeholders("#46\n#460", "#46\n#460")
    # ``#460`` must be removed whole before ``#46``; no stray ``0`` survives.
    assert out.strip() == ""
