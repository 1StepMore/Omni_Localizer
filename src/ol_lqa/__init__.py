"""Omni-Localizer LQA (B3 freeze boundary, #310).

The default translate path runs only the deterministic layer: the eight
pure-function gates in :mod:`ol_lqa.quality_gates` (inline tags, terminology
consistency, length ratio, locale conventions, source copy, source script
fragments, protocol artifacts, invented tokens) plus the terminology
verifier audit wired as Gate 2b.

LLM self-evaluation lives in :mod:`ol_lqa.judge`,
:mod:`ol_lqa.multi_judge`, :mod:`ol_lqa.calibration` and
:mod:`ol_lqa.comet`. It stays available but is opt-in (``enable_lqa`` /
``--scorer``) and is never constructed by default, so the frozen deterministic
surface can evolve without pulling LLM calls into the default path.
"""
from ol_lqa.comet import COMETService
from ol_lqa.scorer import ScorerService

__all__ = ["COMETService", "ScorerService"]
