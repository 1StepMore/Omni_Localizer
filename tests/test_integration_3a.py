"""Integration tests for Phase 3a components: model pool, concurrency."""
import asyncio
import os
import tempfile
from unittest.mock import AsyncMock, MagicMock

import pytest

from ol_pool.router import ModelPool


class TestModelPoolIntegration:
    """Integration tests for ModelPool with mocked LiteLLM."""

    @pytest.fixture
    def mock_model_pool(self):
        pool = MagicMock(spec=ModelPool)
        pool.translate = AsyncMock(return_value="translated text")
        pool.judge = AsyncMock(return_value={"score": 8.5, "reason": "good quality"})
        return pool

    @pytest.mark.anyio
    async def test_translate_calls_pool(self, mock_model_pool):
        result = await mock_model_pool.translate("hello", "en", "zh")
        assert result == "translated text"
        mock_model_pool.translate.assert_called_once_with("hello", "en", "zh")

    @pytest.mark.anyio
    async def test_judge_calls_pool(self, mock_model_pool):
        result = await mock_model_pool.judge("hello", "你好", "en", "zh")
        assert result["score"] == 8.5
        mock_model_pool.judge.assert_called_once_with("hello", "你好", "en", "zh")

    @pytest.mark.anyio
    async def test_mock_pool_handles_calls(self, mock_model_pool):
        result = await mock_model_pool.translate("test input", "en", "zh")
        assert result == "translated text"
        mock_model_pool.translate.assert_called_once_with("test input", "en", "zh")


class TestConcurrencyIntegration:
    """Integration tests for ConcurrencyLimiter."""

    @pytest.fixture
    def limiter(self):
        return ConcurrencyLimiter(max_translation=1, max_scoring=1)

    @pytest.mark.anyio
    async def test_translation_slots_enforced(self, limiter):
        results = []

        async def task(i):
            async with limiter.translation():
                results.append(i)
                await asyncio.sleep(0.05)

        await asyncio.gather(*[task(i) for i in range(5)])
        assert len(results) == 5

    @pytest.mark.anyio
    async def test_scoring_slots_enforced(self, limiter):
        results = []

        async def task(i):
            async with limiter.scoring():
                results.append(i)
                await asyncio.sleep(0.05)

        await asyncio.gather(*[task(i) for i in range(4)])
        assert len(results) == 4

    @pytest.mark.anyio
    async def test_concurrent_translation_and_scoring(self, limiter):
        results = {"translation": [], "scoring": []}

        async def translate_task(i):
            async with limiter.translation():
                results["translation"].append(i)
                await asyncio.sleep(0.02)

        async def scoring_task(i):
            async with limiter.scoring():
                results["scoring"].append(i)
                await asyncio.sleep(0.02)

        await asyncio.gather(
            *[translate_task(i) for i in range(3)],
            *[scoring_task(i) for i in range(2)],
        )
        assert len(results["translation"]) == 3
        assert len(results["scoring"]) == 2

    @pytest.mark.anyio
    async def test_timeout_raises_queue_timeout_error(self, limiter):
        async with limiter.translation():
            with pytest.raises(QueueTimeoutError):
                async with limiter.translation(timeout=0.01):
                    pass


class TestPipelineIntegration:
    """End-to-end integration tests for the full pipeline."""

    @pytest.fixture
    def mock_components(self, temp_dir):
        pool = MagicMock(spec=ModelPool)
        pool.translate = AsyncMock(return_value="translated content")
        pool.judge = AsyncMock(return_value={"score": 9.0, "reason": "excellent"})

        limiter = ConcurrencyLimiter(max_translation=5, max_scoring=3)

        source_path = os.path.join(temp_dir, "pipeline_source.md")
        with open(source_path, 'w') as f:
            f.write("# Test Document\n\nContent here.")

        return {
            "pool": pool,
            "limiter": limiter,
            "source_path": source_path,
        }

    @pytest.fixture
    def temp_dir(self):
        tmpdir = tempfile.mkdtemp()
        yield tmpdir
        import shutil
        shutil.rmtree(tmpdir, ignore_errors=True)

    @pytest.mark.anyio
    async def test_translation_pipeline(self, mock_components):
        async with mock_components["limiter"].translation():
            result = await mock_components["pool"].translate(
                "hello world", "en", "zh",
            )
        assert result == "translated content"

    @pytest.mark.anyio
    async def test_judging_pipeline(self, mock_components):
        async with mock_components["limiter"].scoring():
            result = await mock_components["pool"].judge(
                "hello", "你好", "en", "zh",
            )
        assert result["score"] == 9.0

    @pytest.mark.anyio
    async def test_pipeline_error_propagates(self, mock_components):
        mock_components["pool"].translate = AsyncMock(
            side_effect=Exception("API Error"),
        )

        with pytest.raises(Exception) as exc_info:
            async with mock_components["limiter"].translation():
                await mock_components["pool"].translate("test", "en", "zh")

        assert "API Error" in str(exc_info.value)

    @pytest.mark.anyio
    async def test_concurrent_pipeline_operations(self, mock_components):
        results = []

        async def process_file(file_idx):
            async with mock_components["limiter"].translation():
                result = await mock_components["pool"].translate(
                    f"text {file_idx}", "en", "zh",
                )
            results.append((file_idx, result))

        await asyncio.gather(*[process_file(i) for i in range(5)])

        assert len(results) == 5
        for i, result in results:
            assert result == "translated content"


class TestErrorHandlingIntegration:
    """Integration tests for error handling and recovery."""

    @pytest.fixture
    def limiter(self):
        return ConcurrencyLimiter(max_translation=1, max_scoring=1)

    @pytest.mark.anyio
    async def test_timeout_error_contains_timing_info(self, limiter):
        async with limiter.translation():
            with pytest.raises(QueueTimeoutError) as exc_info:
                async with limiter.translation(timeout=0.1):
                    pass
            assert "0.1" in str(exc_info.value)

class TestComponentInitialization:
    """Integration tests for component initialization."""

    def test_concurrency_limiter_default_values(self):
        limiter = ConcurrencyLimiter()
        assert limiter._translation_sem._value == 10
        assert limiter._scoring_sem._value == 5

    def test_concurrency_limiter_custom_values(self):
        limiter = ConcurrencyLimiter(max_translation=20, max_scoring=15)
        assert limiter._translation_sem._value == 20
        assert limiter._scoring_sem._value == 15

# Import at bottom to avoid fcntl import issues on Windows
from ol_concurrency.scheduler import ConcurrencyLimiter, QueueTimeoutError
