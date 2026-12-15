"""Regression: torn cache entries and empty translated output (Issue #283).

Concurrent ``translate-md`` runs share one content-addressed cache. The old
write path copied straight onto the final cache filename, so a reader could
observe a zero-byte/partial file and copy it out as a "cache hit". The old
read path also trusted ``cache_file.exists()``, so a zero-byte entry was a
hit forever. Finally, a pipeline that produced an empty file still exited
successfully and cached the empty bytes.

These tests pin the three guards:

* a zero-byte cache entry is a miss (and is dropped);
* a concurrent reader never observes a torn entry;
* an empty translated output fails closed (non-zero exit, no cache write).
"""
from __future__ import annotations

import threading
from pathlib import Path
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from cli._shared import ExitCode
from ol_cli import app

runner = CliRunner()


@pytest.fixture
def fake_cache_dir(tmp_path, monkeypatch):
    cache_root = tmp_path / "omni_cache"
    monkeypatch.setenv("OMNI_CACHE_DIR", str(cache_root))
    yield cache_root


@pytest.fixture
def sample_md(tmp_path):
    f = tmp_path / "in.md"
    f.write_text("# Title\n\nHello world.\n", encoding="utf-8")
    return f


def _cache_entries(cache_dir: Path) -> list[Path]:
    root = cache_dir / "ol"
    if not root.exists():
        return []
    return [p for p in root.iterdir() if p.is_file()]


def test_zero_byte_cache_entry_is_not_a_hit(fake_cache_dir, sample_md, tmp_path):
    """A 0-byte cache file must be a miss, never copied out as a translation."""
    from cli.cache import _cache_key, _cache_root, _check_cache

    cache_file = _cache_root() / f"{_cache_key(sample_md, None)}.md"
    cache_file.write_bytes(b"")
    assert cache_file.exists() and cache_file.stat().st_size == 0

    out_dir = tmp_path / "out"
    hit = _check_cache(sample_md, out_dir, None)

    assert hit is False, "0-byte cache entry must not count as a hit"
    produced = out_dir / sample_md.name
    assert not produced.exists() or produced.stat().st_size > 0, (
        "a 0-byte artifact must never be copied into the output directory"
    )
    assert not cache_file.exists(), "the empty cache entry should be dropped"


def test_concurrent_write_and_read_never_yields_empty_hit(
    fake_cache_dir, sample_md, tmp_path
):
    """8 threads x 30 rounds of overlapping write/read: every hit is non-empty."""
    from cli.cache import _check_cache, _write_cache

    produced_dir = tmp_path / "produced"
    produced_dir.mkdir()
    (produced_dir / sample_md.name).write_text(
        "translated body\n" * 5000, encoding="utf-8",
    )

    n_threads = 8
    rounds = 30
    barrier = threading.Barrier(n_threads)
    hit_sizes: list[int] = []
    failures: list[BaseException] = []

    def worker(idx: int) -> None:
        try:
            for round_no in range(rounds):
                barrier.wait(timeout=30)
                if idx % 2 == 0:
                    _write_cache(sample_md, produced_dir, None)
                else:
                    out_dir = tmp_path / f"out-{idx}-{round_no}"
                    if _check_cache(sample_md, out_dir, None):
                        hit_sizes.append(
                            (out_dir / sample_md.name).stat().st_size
                        )
        except BaseException as exc:  # pragma: no cover - surfaced below
            failures.append(exc)

    threads = [
        threading.Thread(target=worker, args=(i,)) for i in range(n_threads)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert not any(t.is_alive() for t in threads), "worker deadlocked"
    assert not failures, failures
    assert hit_sizes, "expected at least one cache hit across the race"
    assert all(size > 0 for size in hit_sizes), hit_sizes


def test_partial_cache_write_is_never_observable(
    fake_cache_dir, sample_md, tmp_path, monkeypatch
):
    """Deterministic race: a writer paused mid-write must not expose 0 bytes.

    ``shutil.copy`` is hooked so that a writer copying *onto the final cache
    path* first publishes an empty file and holds it until a reader has
    looked. An atomic writer (temp file + ``os.replace``) never touches the
    final path before the bytes are complete, so the hook stays idle there.
    """
    from cli import cache as cache_mod

    produced_dir = tmp_path / "produced"
    produced_dir.mkdir()
    (produced_dir / sample_md.name).write_text(
        "COMPLETE TRANSLATION\n" * 1000, encoding="utf-8",
    )
    cache_file = (
        cache_mod._cache_root() / f"{cache_mod._cache_key(sample_md, None)}.md"
    )
    real_copy = cache_mod.shutil.copy

    condition = threading.Condition()
    state = {"partial": False, "writers_done": 0, "observed": []}

    def hooked_copy(src, dst, *args, **kwargs):
        if Path(dst) == cache_file:
            with condition:
                cache_file.write_bytes(b"")
                state["partial"] = True
                condition.notify_all()
                while state["partial"]:
                    condition.wait(timeout=10)
        return real_copy(src, dst, *args, **kwargs)

    monkeypatch.setattr(cache_mod.shutil, "copy", hooked_copy)

    n_writers = 4
    barrier = threading.Barrier(n_writers * 2)

    def writer() -> None:
        barrier.wait(timeout=30)
        try:
            cache_mod._write_cache(sample_md, produced_dir, None)
        finally:
            with condition:
                state["writers_done"] += 1
                condition.notify_all()

    def reader(idx: int) -> None:
        out_dir = tmp_path / f"out-{idx}"
        barrier.wait(timeout=30)
        with condition:
            while (
                not state["partial"]
                and state["writers_done"] < n_writers
            ):
                condition.wait(timeout=10)
            saw_partial = state["partial"]
        if cache_mod._check_cache(sample_md, out_dir, None):
            state["observed"].append(
                (out_dir / sample_md.name).stat().st_size
            )
        if saw_partial:
            with condition:
                state["partial"] = False
                condition.notify_all()

    threads = [threading.Thread(target=writer) for _ in range(n_writers)]
    threads += [
        threading.Thread(target=reader, args=(i,)) for i in range(n_writers)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert not any(t.is_alive() for t in threads), "worker deadlocked"
    assert state["observed"], "expected at least one cache hit"
    assert all(size > 0 for size in state["observed"]), state["observed"]


def test_empty_translation_output_fails_closed(
    fake_cache_dir, sample_md, tmp_path
):
    """An empty pipeline output exits non-zero and writes no cache entry."""
    calls = {"n": 0}

    async def fake_translate_md_async(
        input_path, output_path, *args, **kwargs
    ):
        calls["n"] += 1
        output_path.mkdir(parents=True, exist_ok=True)
        output_file = output_path / input_path.name
        output_file.write_text("", encoding="utf-8")
        return str(output_file)

    with patch(
        "cli.translate_md._translate_md_async",
        side_effect=fake_translate_md_async,
    ):
        result = runner.invoke(
            app,
            [
                "translate-md", str(sample_md), "-s", "en", "-t", "zh",
                "-o", str(tmp_path / "out"), "--no-restoration",
            ],
        )

    assert calls["n"] == 1
    assert result.exit_code == ExitCode.PIPELINE_ERROR, (
        f"empty output must fail closed, got rc={result.exit_code} "
        f"output={result.output!r}"
    )
    assert _cache_entries(fake_cache_dir) == [], (
        "an empty output must never be cached"
    )
