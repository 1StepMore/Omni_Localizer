"""OL#286: machine tokens survive translation via the shield channel.

Timecodes, version numbers, IPv4 addresses and issue/PR ids are not
natural language. Handed to the LLM they get "translated" into shapes
downstream parsers reject (a real en→zh run turned ``00:01:23,450`` into
``00：01：23，450``). They are shielded as ``[OL:TOKEN:NNNN]`` and restored
verbatim by ``unshield_markdown``.
"""

import pytest

from ol_md.shield import (
    ShieldIntegrityError,
    _key_to_marker,
    shield_markdown,
    unshield_markdown,
)

ROUNDTRIPS = [
    ("Timecode 00:01:23,450 here.", "00:01:23,450"),
    ("Timecode 00:01:23.450 here.", "00:01:23.450"),
    ("Version v1.2.3 shipped.", "v1.2.3"),
    ("Host 192.168.0.1 online.", "192.168.0.1"),
    ("Fixed in #1234.", "#1234"),
    ("Fixed in PR-567.", "PR-567"),
]

NOT_MACHINE_TOKENS = [
    "Ratio 3:2 is not a timecode.",
    "Year 2026.",
    "Decimal 1.2 has only two segments.",
    "Hash #a is not an issue id.",
]


@pytest.mark.parametrize(("text", "token"), ROUNDTRIPS)
def test_machine_token_roundtrip(text, token):
    shielded, shield_map = shield_markdown(text)
    assert token in shield_map.values(), (
        f"{token!r} was not shielded. map={shield_map!r}"
    )
    assert unshield_markdown(shielded, shield_map) == text


@pytest.mark.parametrize("text", NOT_MACHINE_TOKENS)
def test_non_machine_tokens_are_not_shielded(text):
    _, shield_map = shield_markdown(text)
    assert shield_map == {}, f"unexpected markers for {text!r}: {shield_map!r}"


def test_key_to_marker_uses_token_type():
    assert _key_to_marker("token_0007") == "[OL:TOKEN:0007]"


def test_ipv4_is_not_consumed_as_version():
    text = "Host 192.168.0.1 online."
    shielded, shield_map = shield_markdown(text)
    assert shield_map == {"token_0000": "192.168.0.1"}
    assert unshield_markdown(shielded, shield_map) == text


def test_self_check_rejects_dropped_token_marker():
    text = "Timecode 00:01:23,450 here."
    shielded, shield_map = shield_markdown(text)
    dropped = shielded.replace("[OL:TOKEN:0000]", "")
    with pytest.raises(ShieldIntegrityError):
        unshield_markdown(dropped, shield_map)


def test_self_check_rejects_duplicated_token_marker():
    text = "Timecode 00:01:23,450 here."
    shielded, shield_map = shield_markdown(text)
    duplicated = shielded.replace(
        "[OL:TOKEN:0000]", "[OL:TOKEN:0000] [OL:TOKEN:0000]",
    )
    with pytest.raises(ShieldIntegrityError):
        unshield_markdown(duplicated, shield_map)
