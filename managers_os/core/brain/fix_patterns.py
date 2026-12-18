"""FixPatternsStore — persistent memory of what actually fixed past errors.

Unlike StrategyLearner (which records which healing *level* worked),
FixPatternsStore records the *actual fix description and code pattern*
that resolved an error. This enables:

1. Proactive prevention: inject known pitfalls into CoderWorker BEFORE it starts
2. Faster healing: at Level 3+, inject similar past fixes into the healing prompt
   instead of asking the LLM to figure it out from scratch

Storage: managers_os/memory/fix_patterns.json
Max: 500 patterns, LRU eviction beyond that
Decay: patterns with success_rate < 0.3 after 5+ attempts are removed
"""

import json
import hashlib
import logging
import time
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# Where patterns are stored — shared across all projects
_STORE_PATH = Path(__file__).parent.parent.parent / "memory" / "fix_patterns.json"
_MAX_PATTERNS = 500
_DECAY_MIN_ATTEMPTS = 5
_DECAY_THRESHOLD = 0.3


@dataclass
class FixPattern:
    """A single recorded fix pattern."""
    error_hash: str          # first 200 chars of error, normalized, hashed
    error_snippet: str       # first 200 chars of error (human-readable)
    file_type: str           # e.g. "router", "service", "main", "cli", "model", "test"
    project_type: str        # e.g. "fastapi", "cli", "django", "react"
    actual_fix: str          # concise description of what fixed it
    fix_code_pattern: str    # key code snippet that fixed it (may be empty)
    times_seen: int = 1
    times_fixed: int = 0
    first_seen: float = 0.0
    last_seen: float = 0.0

    @property
    def success_rate(self) -> float:
        return self.times_fixed / self.times_seen if self.times_seen > 0 else 0.0


def _normalize_error(error_message: str) -> str:
    """Strip file paths, line numbers, and project-specific names from error.

    Why: Two errors like 'SyntaxError in /home/user/project_abc/routes.py line 12'
    and 'SyntaxError in /tmp/project_xyz/routes.py line 7' are the same pattern.
    Normalizing lets us match them as identical.
    """
    import re
    # Remove absolute file paths
    text = re.sub(r'/[^\s"\']+\.py', '<file>', error_message)
    # Remove line numbers like "line 42" or ":42:"
    text = re.sub(r'\bline\s+\d+\b', 'line N', text)
    text = re.sub(r':\d+:', ':N:', text)
    # Remove UUIDs and project IDs
    text = re.sub(r'project_\w+', 'project_X', text)
    return text[:200].strip()


def _error_hash(error_message: str) -> str:
    """Stable hash of normalized error for dict keying."""
    normalized = _normalize_error(error_message)
    return hashlib.md5(normalized.encode()).hexdigest()[:12]


class FixPatternsStore:
    """Persistent store of error→fix patterns with TF-IDF similarity search.

    Usage:
        store = FixPatternsStore()
        # At task start — inject pitfalls proactively:
        pitfalls = store.get_pitfalls(file_type="router", project_type="fastapi")
        # At Level 3+ healing — find similar past fixes:
        similar = store.search_similar_fixes(error_message, file_type="router")
        # After successful healing — record what worked:
        store.record_fix(error, file_type, project_type, fix_desc, fix_code, success=True)
    """

    def __init__(self, store_path: Optional[Path] = None):
        self._path = store_path or _STORE_PATH
        self._patterns: dict[str, FixPattern] = {}  # error_hash → FixPattern
        self._load()

    # ── Public API ────────────────────────────────────────────────────────────

    def record_fix(
        self,
        error_message: str,
        file_type: str,
        project_type: str,
        actual_fix: str,
        fix_code_pattern: str = "",
        success: bool = True,
    ) -> None:
        """Record the outcome of a fix attempt.

        Call this after every healing attempt (success or failure).
        Over time, patterns with high success_rate float to the top.
        """
        h = _error_hash(error_message)
        now = time.time()

        if h in self._patterns:
            p = self._patterns[h]
            p.times_seen += 1
            if success:
                p.times_fixed += 1
                # Update fix description if this attempt succeeded
                p.actual_fix = actual_fix
                if fix_code_pattern:
                    p.fix_code_pattern = fix_code_pattern
            p.last_seen = now
        else:
            self._patterns[h] = FixPattern(
                error_hash=h,
                error_snippet=_normalize_error(error_message),
                file_type=file_type,
                project_type=project_type,
                actual_fix=actual_fix,
                fix_code_pattern=fix_code_pattern,
                times_seen=1,
                times_fixed=1 if success else 0,
                first_seen=now,
                last_seen=now,
            )

        self._decay_and_evict()
        self._save()
        logger.info(
            f"[fix-patterns] Recorded {'✓' if success else '✗'} fix for {file_type}/{project_type}: "
            f"{actual_fix[:60]}"
        )

    def search_similar_fixes(
        self,
        error_message: str,
        file_type: str = "",
        top_n: int = 3,
    ) -> list[dict]:
        """Find the most similar past fixes using TF-IDF cosine similarity.

        Why TF-IDF here instead of exact hash match: two errors may describe
        the same root cause with slightly different wording. TF-IDF catches
        "ModuleNotFoundError: No module named 'fastapi'" and
        "ImportError: cannot import name 'FastAPI'" as similar.

        Returns list of dicts: {error_snippet, actual_fix, fix_code_pattern,
                                 success_rate, times_seen, file_type}
        Sorted by similarity * success_rate (most useful first).
        """
        if not self._patterns:
            return []

        patterns = list(self._patterns.values())
        # Prefer same file_type if specified
        if file_type:
            same_type = [p for p in patterns if p.file_type == file_type]
            if same_type:
                patterns = same_type + [p for p in patterns if p.file_type != file_type]

        # Build corpus for TF-IDF
        corpus = [f"{p.error_snippet} {p.actual_fix}" for p in patterns]
        query = _normalize_error(error_message)

        try:
            from sklearn.feature_extraction.text import TfidfVectorizer
            from sklearn.metrics.pairwise import cosine_similarity
            import numpy as np

            vectorizer = TfidfVectorizer(min_df=1, stop_words="english")
            # Need at least 2 docs for TF-IDF to work
            if len(corpus) < 2:
                corpus_fit = corpus + [query]
            else:
                corpus_fit = corpus

            matrix = vectorizer.fit_transform(corpus_fit)
            query_vec = vectorizer.transform([query])
            sims = cosine_similarity(query_vec, matrix[:len(corpus)]).flatten()

            # Score = similarity * success_rate (only return patterns that actually worked)
            scored = [
                (sims[i] * patterns[i].success_rate, patterns[i])
                for i in range(len(patterns))
                if patterns[i].success_rate > 0
            ]
            scored.sort(key=lambda x: x[0], reverse=True)

            results = []
            for score, p in scored[:top_n]:
                if score < 0.05:  # below noise floor
                    continue
                results.append({
                    "error_snippet": p.error_snippet,
                    "actual_fix": p.actual_fix,
                    "fix_code_pattern": p.fix_code_pattern,
                    "success_rate": round(p.success_rate, 2),
                    "times_seen": p.times_seen,
                    "file_type": p.file_type,
                    "similarity_score": round(float(score), 3),
                })
            return results

        except ImportError:
            logger.warning("[fix-patterns] sklearn not available — returning exact hash match only")
            h = _error_hash(error_message)
            if h in self._patterns:
                p = self._patterns[h]
                return [{
                    "error_snippet": p.error_snippet,
                    "actual_fix": p.actual_fix,
                    "fix_code_pattern": p.fix_code_pattern,
                    "success_rate": round(p.success_rate, 2),
                    "times_seen": p.times_seen,
                    "file_type": p.file_type,
                    "similarity_score": 1.0,
                }]
            return []

    def get_pitfalls(self, file_type: str, project_type: str, top_n: int = 5) -> list[str]:
        """Return known pitfalls for this file_type + project_type combination.

        Used for proactive prevention: injected into CoderWorker system prompt
        BEFORE the worker starts, so it avoids known mistakes.

        Returns list of human-readable pitfall strings.
        """
        relevant = [
            p for p in self._patterns.values()
            if (p.file_type == file_type or p.project_type == project_type)
            and p.times_seen >= 2  # only patterns seen more than once
            and p.success_rate > 0.5  # only patterns we know how to fix
        ]
        # Sort by times_seen descending (most common pitfalls first)
        relevant.sort(key=lambda p: p.times_seen, reverse=True)

        pitfalls = []
        for p in relevant[:top_n]:
            line = f"- {p.error_snippet[:80]} → Fix: {p.actual_fix[:100]}"
            if p.fix_code_pattern:
                line += f"\n  Pattern: {p.fix_code_pattern[:120]}"
            pitfalls.append(line)
        return pitfalls

    def stats(self) -> dict:
        """Return summary stats for logging/API."""
        return {
            "total_patterns": len(self._patterns),
            "high_confidence": sum(1 for p in self._patterns.values() if p.success_rate >= 0.8),
            "decayed_removed": 0,  # updated by _decay_and_evict
        }

    # ── Private helpers ───────────────────────────────────────────────────────

    def _decay_and_evict(self) -> None:
        """Remove low-quality patterns and enforce max cap.

        Decay: patterns with success_rate < 0.3 after 5+ attempts are noise.
        Evict: if over 500 patterns, remove least recently seen.
        """
        # Decay
        to_remove = [
            h for h, p in self._patterns.items()
            if p.times_seen >= _DECAY_MIN_ATTEMPTS and p.success_rate < _DECAY_THRESHOLD
        ]
        for h in to_remove:
            logger.info(f"[fix-patterns] Decaying low-quality pattern: {self._patterns[h].error_snippet[:50]}")
            del self._patterns[h]

        # Evict LRU if over cap
        if len(self._patterns) > _MAX_PATTERNS:
            sorted_by_age = sorted(self._patterns.items(), key=lambda x: x[1].last_seen)
            evict_count = len(self._patterns) - _MAX_PATTERNS
            for h, _ in sorted_by_age[:evict_count]:
                del self._patterns[h]
            logger.info(f"[fix-patterns] Evicted {evict_count} LRU patterns (cap={_MAX_PATTERNS})")

    def _load(self) -> None:
        """Load patterns from disk. Silently handles missing/corrupt file."""
        if not self._path.exists():
            return
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            for h, d in data.items():
                self._patterns[h] = FixPattern(**d)
            logger.info(f"[fix-patterns] Loaded {len(self._patterns)} patterns from {self._path}")
        except Exception as e:
            logger.warning(f"[fix-patterns] Could not load {self._path}: {e} — starting fresh")
            self._patterns = {}

    def _save(self) -> None:
        """Atomically save patterns to disk."""
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".json.tmp")
            data = {h: asdict(p) for h, p in self._patterns.items()}
            tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
            tmp.replace(self._path)
        except Exception as e:
            logger.error(f"[fix-patterns] Save failed: {e}")


# Module-level singleton — one store shared across the whole process
_store: Optional[FixPatternsStore] = None


def get_fix_patterns_store() -> FixPatternsStore:
    """Get or create the module-level singleton store."""
    global _store
    if _store is None:
        _store = FixPatternsStore()
    return _store
