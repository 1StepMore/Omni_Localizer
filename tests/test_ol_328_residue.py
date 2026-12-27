"""OL#328 defect 1: LLM reasoning / instruction residue must not reach output.

A real zh→en run (``.goal5_samples/ol02-haier.txt``) leaked the model's
scratchpad straight into the product::

    Wait — brand name: 三翼鸟 is Haier's "Three-Winged Bird" ...
    Let me produce final translation.
    Output only translation.To empower the integrated operation ...

``ol_pool.router._strip_thinking_blocks`` only removes *delimited* think
blocks, and ``ol_md.repair.level1._INJECTION_RE`` only removes the
``CRITICAL: Output ONLY …`` echo. The prose above passed both, so the MD
repair Level 1 now also runs ``ol_post.cleanup.strip_llm_residue``.
"""

from ol_md.repair.level1 import level1_regex_clean


def test_strips_glued_output_only_translation_prefix():
    cleaned, modified = level1_regex_clean(
        "Output only translation.To empower the integrated operation."
    )
    assert cleaned == "To empower the integrated operation."
    assert modified is True


def test_strips_let_me_produce_final_translation_line():
    cleaned, _ = level1_regex_clean(
        "Let me produce final translation.\n\nTo empower the integrated operation."
    )
    assert "Let me" not in cleaned
    assert "To empower the integrated operation." in cleaned


def test_strips_wait_reasoning_paragraph():
    cleaned, _ = level1_regex_clean(
        "Wait — brand name: 三翼鸟 is Haier's brand. Keep simple: \"Sanyiniao\".\n\n"
        "Real translation."
    )
    assert "Wait" not in cleaned
    assert "brand name" not in cleaned
    assert "Real translation." in cleaned


def test_standalone_instruction_line_removed():
    cleaned, _ = level1_regex_clean("Output only the translation.")
    assert cleaned == ""


def test_clean_text_is_untouched():
    text = "Hello world. This is a normal sentence."
    cleaned, modified = level1_regex_clean(text)
    assert cleaned == text
    assert modified is False


def test_legitimate_let_me_sentence_survives():
    text = "Let me know if you have questions."
    cleaned, _ = level1_regex_clean(text)
    assert cleaned == text
