"""Omni-Localizer LQA (B3 freeze boundary, #310).

The default translate path runs only the deterministic layer: the eight
pure-function gates in :mod:`ol_lqa.quality_gates` (inline tags, terminology
consistency, length ratio, locale conventions, source copy, source script
fragments, protocol artifacts, invented tokens) plus the terminology
verifier audit wired as Gate 2b.

The LLM self-evaluation modules (judge, multi_judge, calibration, comet)
were removed on 2026-12-23. Quality is enforced by the deterministic gates
only.
"""
from ol_lqa.scorer import ScorerService

__all__ = ["ScorerService"]
