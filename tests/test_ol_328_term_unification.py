"""OL#328 defect 4: glossary terms must be unified after translation.

The real zh→en/en→zh runs mixed renderings of one term: ``Meridian Robotics``
and ``子午线机器人公司``, ``千克`` and ``公斤``, and ``触达`` where the glossary
term was ``可达范围``. Injecting the glossary into the prompt is not enough;
``ol_terminology.unification.unify_glossary_terms`` rewrites every
non-canonical form (variants and the untranslated source term) to the
canonical (first) target.
"""

from ol_terminology.glossary_class import Glossary
from ol_terminology.unification import unify_glossary_terms


def test_unifies_latin_and_cjk_renderings_of_a_brand():
    glossary = {"Meridian Robotics": ["子午线机器人公司"]}
    text = "Meridian Robotics 与 子午线机器人公司 是同一家。"
    out = unify_glossary_terms(text, glossary)
    assert "Meridian Robotics" not in out
    assert out == "子午线机器人公司 与 子午线机器人公司 是同一家。"


def test_unifies_measure_unit_variants():
    glossary = {"kg": ["千克", "公斤"]}
    out = unify_glossary_terms("载荷 3 公斤，另一台 10 千克。", glossary)
    assert "公斤" not in out
    assert out.count("千克") == 2


def test_unifies_wrong_term_variant():
    glossary = {"reach": ["可达范围", "触达"]}
    out = unify_glossary_terms("触达 500 毫米", glossary)
    assert "触达" not in out
    assert "可达范围" in out


def test_dataclass_glossary_supported():
    glossary = Glossary(terms={"Meridian Robotics": ["子午线机器人公司"]})
    out = unify_glossary_terms("Meridian Robotics", glossary)
    assert out == "子午线机器人公司"


def test_legacy_variants_supported():
    glossary = {
        "kg": {"translation": "千克", "variants": {"公斤": "公斤"}, "confidence": 1.0},
    }
    out = unify_glossary_terms("3 公斤", glossary)
    assert out == "3 千克"


def test_latin_term_uses_word_boundaries():
    # ``API`` must not eat the ``api`` inside ``rapid``.
    glossary = {"API": ["应用程序接口"]}
    out = unify_glossary_terms("rapid API change", glossary)
    assert out == "rapid 应用程序接口 change"


def test_empty_glossary_is_noop():
    assert unify_glossary_terms("unchanged", None) == "unchanged"
    assert unify_glossary_terms("unchanged", {}) == "unchanged"


def test_fenced_code_is_not_rewritten():
    glossary = {"API": ["应用程序接口"]}
    text = "Use the API.\n\n```python\nAPI = 1\n```\n"
    out = unify_glossary_terms(text, glossary)
    assert "Use the 应用程序接口." in out
    assert "```python\nAPI = 1\n```" in out
