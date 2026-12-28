"""OL#332: §1.6 fix_hint / retryable on every error exit envelope."""

from __future__ import annotations

import json

from ol_mcp._errors import (
    DECLARED_ERROR_CODES,
    FIX_HINTS,
    RETRYABLE,
    _error_payload,
    fix_hint_for,
)
from ol_mcp.auth import auth_failure_response
from ol_mcp.rate_limiter import rate_limit_failure_response
from ol_mcp.status import get_translation_status
from ol_mcp.tools import _error_response


def test_error_payload_has_fix_hint_and_retryable() -> None:
    payload = _error_payload(FileNotFoundError())
    err = payload["error"]
    assert isinstance(err["fix_hint"], str) and err["fix_hint"]
    assert isinstance(err["retryable"], bool)
    assert err["code"] == "OL_FILE_NOT_FOUND"
    assert "recovery" in payload
    assert payload["error_code"] == "OL_FILE_NOT_FOUND"


def test_error_response_has_fix_hint() -> None:
    resp = _error_response("OL_INVALID_INPUT", "bad input")
    err = resp["error"]
    assert err["fix_hint"] and isinstance(err["fix_hint"], str)
    assert isinstance(err["retryable"], bool)
    assert err["code"] == "OL_INVALID_INPUT"
    assert err["message"] == "bad input"


def test_auth_failure_response_has_fix_hint() -> None:
    resp = auth_failure_response()
    err = resp["error"]
    assert err["fix_hint"] and isinstance(err["fix_hint"], str)
    assert isinstance(err["retryable"], bool)
    assert err["code"] == "AUTH_FAILED"


def test_rate_limit_failure_response_has_fix_hint() -> None:
    resp = rate_limit_failure_response()
    err = resp["error"]
    assert err["fix_hint"] and isinstance(err["fix_hint"], str)
    assert isinstance(err["retryable"], bool)
    assert err["code"] == "RATE_LIMITED"
    assert err["retryable"] is True


class _EmptyTracker:
    def get_task(self, request_id: str):
        return None


def test_status_not_found_has_fix_hint() -> None:
    data = json.loads(get_translation_status("missing", _EmptyTracker()))
    err = data["error"]
    assert err["code"] == "NOT_FOUND"
    assert err["fix_hint"] and isinstance(err["fix_hint"], str)
    assert isinstance(err["retryable"], bool)


def test_unknown_code_fallback_is_non_empty() -> None:
    hint, retryable = fix_hint_for("SOME_UNKNOWN_CODE_XYZ")
    assert isinstance(hint, str) and hint
    assert isinstance(retryable, bool)
    assert retryable is False


def test_all_declared_codes_covered() -> None:
    for code in DECLARED_ERROR_CODES:
        hint, retryable = fix_hint_for(code)
        assert code in FIX_HINTS
        assert code in RETRYABLE
        assert hint and isinstance(retryable, bool)
