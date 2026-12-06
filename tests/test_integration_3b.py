"""Integration tests for Phase 3b components: LQA, Retry, TM flow."""
import os
import tempfile
from unittest.mock import MagicMock

import pytest

from ol_tm.service import TMService, TMMatch


class TestLQARetryIntegration:
    """Integration tests for LQA scoring triggering retry."""

    @pytest.fixture
    def mock_judge_low_score(self):
        async def judge(source, target, unit_id):
            return MagicMock(
                judge_overall_score=5.0,
                judge_scores={"adequacy": 5.0, "fluency": 5.0},
            )
        return judge

    @pytest.fixture
    def mock_judge_high_score(self):
        async def judge(source, target, unit_id):
            return MagicMock(
                judge_overall_score=8.0,
                judge_scores={"adequacy": 8.0, "fluency": 8.0},
            )
        return judge

    @pytest.mark.asyncio
    async def test_low_score_triggers_retry(self, mock_judge_low_score):

        mgr = RetryManager(max_retries=2, pass_threshold=7.0)
        call_count = 0

        async def translate():
            nonlocal call_count
            call_count += 1
            return f"translation_attempt_{call_count}"

        result = await mgr.execute_with_retry("u1", "hello", translate, mock_judge_low_score)

        assert result.attempts == 3
        assert result.final_score == 5.0
        assert "OL_WARN" in result.warning
        assert len(result.attempt_history) == 3

    @pytest.mark.asyncio
    async def test_high_score_no_retry(self, mock_judge_high_score):

        mgr = RetryManager(max_retries=2, pass_threshold=7.0)

        async def translate():
            return "good_translation"

        result = await mgr.execute_with_retry("u1", "hello", translate, mock_judge_high_score)

        assert result.attempts == 1
        assert result.final_score == 8.0
        assert result.warning is None

    @pytest.mark.asyncio
    async def test_retry_then_pass(self):

        mgr = RetryManager(max_retries=2, pass_threshold=7.0)
        call_count = 0

        async def translate():
            nonlocal call_count
            call_count += 1
            return f"attempt_{call_count}"

        async def judge(source, target, unit_id):
            if "attempt_1" in target:
                return MagicMock(judge_overall_score=5.0, judge_scores={})
            return MagicMock(judge_overall_score=8.0, judge_scores={})

        result = await mgr.execute_with_retry("u1", "hello", translate, judge)

        assert result.attempts == 2
        assert result.final_score == 8.0


class TestTMServiceIntegration:
    """Integration tests for TM service with fuzzy matching."""

    @pytest.fixture
    def temp_dir(self):
        tmpdir = tempfile.mkdtemp()
        yield tmpdir
        import shutil
        shutil.rmtree(tmpdir, ignore_errors=True)

    def test_tm_search_finds_match_above_threshold(self, temp_dir):

        tmx_path = os.path.join(temp_dir, "test.tmx")
        svc = TMService(tmx_path)

        svc._entries = [
            TMMatch(source="hello world", target="hola mundo", similarity=0.92, language_pair="en-es"),
            TMMatch(source="good morning", target="buenos dias", similarity=0.88, language_pair="en-es"),
            TMMatch(source="thank you", target="gracias", similarity=0.75, language_pair="en-es"),
        ]

        # Query must NOT equal any entry's source verbatim: an exact source
        # hit short-circuits to similarity 1.0 before the model loads
        # (e2e-test-suite#230). "hello" exercises the semantic path, where
        # the conftest _FakeSTModel puts "hello world" and "good morning"
        # in the same embedding group (cos=1.0) and "thank you" orthogonal.
        results = svc.search("hello", threshold=0.85, src_lang="en", tgt_lang="es")

        assert len(results) == 2
        assert results[0].source == "hello world"
        assert results[1].source == "good morning"

    def test_tm_add_and_search(self, temp_dir):

        tmx_path = os.path.join(temp_dir, "test_add.tmx")
        svc = TMService(tmx_path)

        svc.add("welcome", "bienvenido", "en", "es")
        assert len(svc._entries) == 1
        assert svc._entries[0].source == "welcome"
        assert svc._entries[0].target == "bienvenido"


class TestFullPipeline3B:
    """End-to-end integration tests for Phase 3b pipeline."""

    @pytest.fixture
    def temp_dir(self):
        tmpdir = tempfile.mkdtemp()
        yield tmpdir
        import shutil
        shutil.rmtree(tmpdir, ignore_errors=True)

    @pytest.mark.asyncio
    async def test_tm_in_pipeline_flow(self, temp_dir):

        tmx_path = os.path.join(temp_dir, "pipeline.tmx")
        svc = TMService(tmx_path)

        svc._entries = [
            TMMatch(source="hello", target="hola", similarity=0.95, language_pair="en-es"),
            TMMatch(source="world", target="mundo", similarity=0.90, language_pair="en-es"),
        ]

        matches = svc.search("hello", threshold=0.85, src_lang="en", tgt_lang="es")
        assert len(matches) == 1
        assert matches[0].target == "hola"

        svc.add("test", "prueba", "en", "es")
        assert len(svc._entries) == 3

    @pytest.mark.asyncio
    async def test_low_score_retry_with_mock_pool(self):
        call_count = 0

        async def translate_fn():
            nonlocal call_count
            call_count += 1
            return f"attempt_{call_count}"

        async def judge_fn(source, target, unit_id):
            if "attempt_1" in target:
                return MagicMock(judge_overall_score=5.0, judge_scores={})
            return MagicMock(judge_overall_score=8.0, judge_scores={})

        retry_mgr = RetryManager(max_retries=2, pass_threshold=7.0)
        result = await retry_mgr.execute_with_retry("u1", "source_text", translate_fn, judge_fn)

        assert result.attempts == 2
        assert result.final_score == 8.0


class TestErrorRecoveryIntegration:
    """Integration tests for error handling across components."""

    @pytest.fixture
    def temp_dir(self):
        tmpdir = tempfile.mkdtemp()
        yield tmpdir
        import shutil
        shutil.rmtree(tmpdir, ignore_errors=True)

    @pytest.mark.asyncio
    async def test_retry_exhausted_all_attempts(self, temp_dir):

        mgr = RetryManager(max_retries=2, pass_threshold=7.0)

        async def translate():
            return "bad_translation"

        async def judge(source, target, unit_id):
            return MagicMock(judge_overall_score=4.0, judge_scores={})

        result = await mgr.execute_with_retry("u1", "hello", translate, judge)

        assert result.attempts == 3
        assert result.final_score == 4.0
        assert result.warning == "OL_WARN: Low_Score"
        assert len(result.attempt_history) == 3

    def test_tm_search_empty_entries(self, temp_dir):

        tmx_path = os.path.join(temp_dir, "empty.tmx")
        svc = TMService(tmx_path)

        results = svc.search("hello", threshold=0.85, src_lang="en", tgt_lang="es")
        assert results == []


# Import at bottom to avoid import issues
from ol_retry.retry import RetryManager
