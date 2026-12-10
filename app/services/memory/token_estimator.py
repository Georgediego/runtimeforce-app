"""Language-aware token estimate (replaces len(text) // 4).

BPE tokenizers spend far more tokens per character on Cyrillic, digits,
punctuation and code than on English prose. The weights below are calibrated
against the cl100k/o200k tokenizers on mixed English/Russian/code samples
(see tests/test_token_estimator.py) and a safety margin is added on top.
"""
from __future__ import annotations

import re
from typing import Any

SAFETY_MARGIN = 1.12
_LATIN = re.compile(r"[A-Za-z]")
_CYRILLIC = re.compile(r"[Ѐ-ӿ]")
_DIGIT = re.compile(r"[0-9]")
_SPACE = re.compile(r"\s")


def estimate_tokens(text: Any, margin: float = SAFETY_MARGIN) -> int:
    text = str(text or "")
    if not text:
        return 0
    latin = len(_LATIN.findall(text))
    cyrillic = len(_CYRILLIC.findall(text))
    digits = len(_DIGIT.findall(text))
    spaces = len(_SPACE.findall(text))
    other = len(text) - latin - cyrillic - digits - spaces
    ascii_other = sum(1 for ch in text if ord(ch) < 128) - latin - digits - spaces
    non_ascii_other = max(0, other - ascii_other)
    raw = (latin / 4.2 + cyrillic / 2.9 + digits / 2.2 + ascii_other * 0.75
           + non_ascii_other / 1.3 + spaces * 0.04)
    return max(1, int(raw * margin + 0.999))
