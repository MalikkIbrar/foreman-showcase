"""Classify model-API failures so the supervisor can tell RATE_LIMITED from broken."""

from __future__ import annotations

import re
import time
from email.utils import parsedate_to_datetime
from typing import Optional

DEFAULT_BACKOFF_S = 60.0

_RATE_PATTERNS = (
    "429", "rate limit", "rate_limit", "ratelimit", "too many requests", "quota",
    "insufficient balance", "insufficient_quota", "no balance", "out of credits", "exceeded your current",
)


class RateLimited(Exception):
    """Raise from a job handler when the model API says 'slow down / out of quota'."""

    def __init__(self, message: str = "rate limited", reset_at: Optional[float] = None):
        super().__init__(message)
        self.reset_at = reset_at or time.time() + DEFAULT_BACKOFF_S


def parse_reset_seconds(text: str) -> Optional[float]:
    """Best-effort 'retry after' extraction: 'try again in 20s', 'retry-after: 12', '1m30s', '2 minutes'."""
    t = text.lower()
    m = re.search(r"retry[- ]after\W{0,3}(\d+(?:\.\d+)?)", t)
    if m:
        return float(m.group(1))
    m = re.search(r"(?:try again|retry|reset)[^0-9]{0,20}(?:(\d+)\s*m(?:in\w*)?)?\s*(\d+(?:\.\d+)?)\s*s", t)
    if m:
        return float(m.group(1) or 0) * 60 + float(m.group(2))
    m = re.search(r"(?:try again|retry|reset)[^0-9]{0,20}(\d+(?:\.\d+)?)\s*m(?:in\w*)?\b", t)
    if m:
        return float(m.group(1)) * 60
    m = re.search(r"retry[- ]after:?\s*([A-Za-z]{3},[^\n]+gmt)", text, re.I)
    if m:
        try:
            return max(0.0, parsedate_to_datetime(m.group(1)).timestamp() - time.time())
        except (TypeError, ValueError):
            return None
    return None


def classify_exception(exc: BaseException) -> Optional[RateLimited]:
    """Return a RateLimited if ``exc`` looks like 429/quota/no-balance, else None."""
    if isinstance(exc, RateLimited):
        return exc
    status = getattr(exc, "status_code", None) or getattr(getattr(exc, "response", None), "status_code", None)
    text = f"{type(exc).__name__}: {exc}"
    if status == 429 or any(p in text.lower() for p in _RATE_PATTERNS) or status == 402:
        headers = getattr(getattr(exc, "response", None), "headers", None) or {}
        wait = parse_reset_seconds(f"retry-after: {headers['retry-after']}") if "retry-after" in headers else None
        wait = wait if wait is not None else parse_reset_seconds(text)
        # "no balance"/quota usually does not reset by itself soon: back off longer
        default = 300.0 if any(p in text.lower() for p in ("balance", "quota", "credits")) else DEFAULT_BACKOFF_S
        return RateLimited(text[:300], time.time() + (wait if wait is not None else default))
    return None
