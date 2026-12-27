import re

from ol_post.cleanup import strip_llm_residue

_INJECTION_RE = re.compile(
    r'^(?:CRITICAL|IMPORTANT|NOTE):\s*Output ONLY the \w+ translation\.\s*',
    re.IGNORECASE,
)


def level1_regex_clean(text: str) -> tuple[str, bool]:
    count = 0

    text, n = _INJECTION_RE.subn('', text, count=1)
    count += n

    # #328: strip LLM reasoning / instruction residue (``Output only
    # translation.``, ``Let me produce final translation.``, ``Wait — …``).
    # Only delimited think blocks were removed before, so this prose leaked.
    residue_stripped = strip_llm_residue(text)
    if residue_stripped != text:
        text = residue_stripped
        count += 1

    stripped = text.strip()
    if stripped != text:
        return stripped, True
    return text, count > 0