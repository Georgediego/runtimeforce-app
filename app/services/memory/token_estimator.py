"""Token estimate for budgets (replaces len(text) // 4).

Primary path: the cl100k BPE tokenizer bundled with LiteLLM (works offline).
cl100k counts Cyrillic more densely than o200k, Llama 3 or Gemini tokenizers,
so it is the conservative reference; a 10% margin is added on top.
Fallback when the tokenizer cannot load: a character-class heuristic fitted
to cl100k (Cyrillic, digits and punctuation cost more tokens per character
than English letters), with a 15% margin.
"""
from __future__ import annotations

import logging
import re
import threading
from typing import Any, Optional

logger = logging.getLogger("runtimeforce.service.memory.tokens")

SAFETY_MARGIN = 1.10
HEURISTIC_MARGIN = 1.15
_LATIN = re.compile(r"[A-Za-z]")
_CYRILLIC = re.compile(r"[Ѐ-ӿ]")
_DIGIT = re.compile(r"[0-9]")
_DIGIT_RUN = re.compile(r"[0-9]+")
_SPACE_BEFORE_DIGIT = re.compile(r" (?=[0-9])")
_SPACE = re.compile(r"\s")
_encoder: Optional[Any] = None
_encoder_failed = False
_lock = threading.Lock()


def _get_encoder():
    global _encoder, _encoder_failed
    if _encoder is not None or _encoder_failed:
        return _encoder
    with _lock:
        if _encoder is None and not _encoder_failed:
            try:
                import litellm  # noqa: F401  (points tiktoken at LiteLLM's bundled offline vocabularies)
                import tiktoken
                _encoder = tiktoken.get_encoding("cl100k_base")
            except Exception as exc:
                _encoder_failed = True
                logger.warning("Tokenizer unavailable, using the heuristic estimate: %s", exc)
    return _encoder


def heuristic_tokens(text: str) -> float:
    latin = len(_LATIN.findall(text))
    cyrillic = len(_CYRILLIC.findall(text))
    digits = len(_DIGIT.findall(text))
    spaces = len(_SPACE.findall(text))
    ascii_other = sum(1 for ch in text if ord(ch) < 128) - latin - digits - spaces
    non_ascii_other = max(0, len(text) - latin - cyrillic - digits - spaces - ascii_other)
    digit_tokens = sum((len(run) + 2) // 3 for run in _DIGIT_RUN.findall(text))  # BPE splits numbers in 3s
    digit_tokens += len(_SPACE_BEFORE_DIGIT.findall(text))  # cl100k keeps " " before a number as its own token
    return (latin / 4.3 + cyrillic / 2.15 + digit_tokens + ascii_other * 0.72
            + non_ascii_other / 1.3 + spaces * 0.05)


def count_tokens(text: Any) -> int:
    """Exact cl100k count when available, else the heuristic (no margin)."""
    text = str(text or "")
    if not text:
        return 0
    encoder = _get_encoder()
    if encoder is not None:
        try:
            return len(encoder.encode(text, disallowed_special=()))
        except Exception:
            pass
    return max(1, int(heuristic_tokens(text) + 0.999))


def estimate_tokens(text: Any, margin: Optional[float] = None) -> int:
    """Conservative estimate for budgeting: count plus a safety margin."""
    text = str(text or "")
    if not text:
        return 0
    if margin is None:
        margin = SAFETY_MARGIN if _get_encoder() is not None else HEURISTIC_MARGIN
    return max(1, int(count_tokens(text) * margin + 0.999))
