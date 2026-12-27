"""OL#328 defect 2: a brand partly translated mid-token must stay in source form.

The real zh→en output contained ``Three翼鸟 (Three-wing Bird)`` — the model
translated the first character of the brand ``三翼鸟`` and left the rest in
Chinese. ``MDRepairPipeline.repair`` now reverts such a mixed-script token to
the source CJK form (``三翼鸟``) via ``ol_post.cleanup.repair_mixed_script_tokens``.

Legitimate mixed tokens (``AI技术``, ``MR系列``) must be left untouched: they
occur in the source, or their CJK portion is a whole source run.
"""

from ol_md.pipeline import MDRepairPipeline


def test_repair_pipeline_reverts_partly_translated_brand():
    out = MDRepairPipeline().repair(
        "To empower Three翼鸟 (Three-wing Bird) to grow.",
        "为赋能三翼鸟始终专注于构建",
        {},
    )
    assert "Three翼鸟" not in out
    assert "三翼鸟" in out


def test_repair_pipeline_keeps_legitimate_mixed_token_present_in_source():
    # ``AI技术`` occurs in the source verbatim -> not a partial translation.
    assert MDRepairPipeline().repair("AI技术应用", "AI技术应用", {}) == "AI技术应用"


def test_repair_pipeline_keeps_legitimate_mixed_token_with_whole_run():
    # ``MR系列``'s CJK portion ``系列`` is the whole source run -> left alone.
    assert MDRepairPipeline().repair("MR系列产品", "MR 系列产品", {}) == "MR系列产品"


def test_mixed_token_absent_from_source_is_left_alone():
    # No CJK in the (English) source: nothing to revert to.
    assert MDRepairPipeline().repair(
        "Quality平台", "AI-Quality platform", {},
    ) == "Quality平台"
