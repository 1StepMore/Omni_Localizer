"""OL#328 defect 5: a Markdown table flattened by the model must be rebuilt.

The real zh→en run returned the product table as one cell per line with the
``|`` structure lost (``.goal5_samples/ol03-meridian.txt`` lines 19–30)::

    模型 / 有效载荷 / 触达 / MR-3型 / 3 千克 / 500 毫米 ...

markdown-it parses a table as a single inline unit (the table rule is not
enabled), so the model receives the raw table and may flatten it.
``MDRepairPipeline.repair`` now re-applies the source table's row/column
skeleton to the translated cells via
``ol_post.cleanup.restore_flattened_tables``.
"""

from ol_md.pipeline import MDRepairPipeline

SOURCE = (
    "| Model | Payload | Reach |\n"
    "|---|---|---|\n"
    "| MR-3 | 3 kg | 500 mm |\n"
    "| MR-10 | 10 kg | 850 mm |"
)
FLATTENED = "Model\nPayload\nReach\nMR-3\n3 kg\n500 mm\nMR-10\n10 kg\n850 mm"


def test_repair_pipeline_rebuilds_flattened_table():
    out = MDRepairPipeline().repair(FLATTENED, SOURCE, {})
    assert "| Model | Payload | Reach |" in out
    assert "|---|---|---|" in out
    assert "| MR-3 | 3 kg | 500 mm |" in out
    assert "| MR-10 | 10 kg | 850 mm |" in out


def test_intact_table_is_untouched():
    assert MDRepairPipeline().repair(SOURCE, SOURCE, {}) == SOURCE


def test_cell_count_mismatch_is_left_alone():
    # Fewer translated cells than source cells -> never guessed.
    assert MDRepairPipeline().repair("Model\nPayload", SOURCE, {}) == "Model\nPayload"


def test_non_table_source_is_noop():
    assert MDRepairPipeline().repair("Just prose.", "Just prose.", {}) == "Just prose."
