"""HybridRetriever — BM25 + TF-IDF context retrieval for self-healing.

Replaces the "dump everything" approach with smart, relevant context retrieval.
Uses two complementary methods:
  A) BM25 keyword search (rank_bm25, k1=1.5, b=0.75)
  B) TF-IDF semantic search (sklearn, in-memory, cosine similarity)

Combined score: BM25_rank * 0.6 + tfidf_rank * 0.4
Returns top 5 most relevant files.

Falls back to alphabetical listing if rank_bm25 is not installed.
"""

import logging
import re
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# ── Hardcoded English stopwords (no nltk download required) ──────────────────
_STOPWORDS = frozenset({
    "a", "an", "the", "and", "or", "but", "in", "on", "at", "to", "for",
    "of", "with", "by", "from", "is", "are", "was", "were", "be", "been",
    "being", "have", "has", "had", "do", "does", "did", "will", "would",
    "could", "should", "may", "might", "shall", "can", "not", "no", "nor",
    "so", "yet", "both", "either", "neither", "each", "few", "more", "most",
    "other", "some", "such", "than", "too", "very", "just", "as", "if",
    "then", "that", "this", "these", "those", "it", "its", "i", "we", "you",
    "he", "she", "they", "me", "him", "her", "us", "them", "my", "your",
    "his", "our", "their", "what", "which", "who", "whom", "when", "where",
    "why", "how", "all", "any", "into", "through", "during", "before",
    "after", "above", "below", "between", "out", "off", "over", "under",
    "again", "further", "once", "here", "there", "up", "down", "about",
    "against", "while", "because", "until", "although", "since", "unless",
    "also", "only", "own", "same", "s", "t", "re", "ll", "ve", "d", "m",
})


def _tokenize(text: str) -> list[str]:
    """Tokenize text: lowercase, split on non-alphanumeric, remove stopwords."""
    tokens = re.findall(r"[a-zA-Z_][a-zA-Z0-9_]*", text.lower())
    return [t for t in tokens if t not in _STOPWORDS and len(t) > 1]


def _read_file_safe(path: Path) -> Optional[str]:
    """Read a file safely, returning None on binary/unreadable files."""
    try:
        return path.read_text(encoding="utf-8", errors="strict")
    except UnicodeDecodeError:
        try:
            return path.read_text(encoding="latin-1", errors="replace")
        except Exception:
            logger.warning(f"[HybridRetriever] Skipping binary/unreadable file: {path}")
            return None
    except Exception as e:
        logger.warning(f"[HybridRetriever] Could not read {path}: {e}")
        return None


class HybridRetriever:
    """BM25 + TF-IDF hybrid context retrieval.

    Usage:
        retriever = HybridRetriever(workspace_code_path)
        files = retriever.get_relevant_files(task_description, error_message, current_file)
    """

    def __init__(self, workspace_code_path: str, registry=None):
        self.workspace_path = Path(workspace_code_path)
        self._registry = registry  # optional: enables LightRAG for large projects
        # TF-IDF cache: path_str → (mtime, vector)
        self._tfidf_cache: dict[str, tuple[float, list[float]]] = {}
        self._tfidf_vectorizer = None
        self._tfidf_matrix = None
        self._tfidf_paths: list[str] = []
        # BM25 index cache
        self._bm25_index = None
        self._bm25_paths: list[str] = []
        self._bm25_corpus: list[list[str]] = []

    def _collect_python_files(self) -> list[Path]:
        """Collect all Python files in the workspace."""
        if not self.workspace_path.exists():
            return []
        try:
            return sorted(
                f for f in self.workspace_path.rglob("*.py")
                if f.is_file() and not f.name.startswith(".")
            )
        except Exception as e:
            logger.warning(f"[HybridRetriever] File collection error: {e}")
            return []

    def _build_bm25_index(self, files: list[Path]) -> tuple[object, list[str], list[list[str]]]:
        """Build BM25 index from file list. Returns (bm25, paths, corpus)."""
        try:
            from rank_bm25 import BM25Okapi
        except ImportError:
            logger.warning("[HybridRetriever] rank_bm25 not installed — BM25 unavailable, using fallback")
            return None, [], []

        corpus: list[list[str]] = []
        paths: list[str] = []
        for f in files:
            content = _read_file_safe(f)
            if content is None:
                continue
            tokens = _tokenize(content)
            if tokens:
                corpus.append(tokens)
                paths.append(str(f))

        if not corpus:
            return None, [], []

        bm25 = BM25Okapi(corpus, k1=1.5, b=0.75)
        return bm25, paths, corpus

    def _build_tfidf_index(self, files: list[Path]) -> tuple[object, object, list[str]]:
        """Build TF-IDF index. Returns (vectorizer, matrix, paths)."""
        try:
            from sklearn.feature_extraction.text import TfidfVectorizer
            from sklearn.metrics.pairwise import cosine_similarity  # noqa: F401
        except ImportError:
            logger.warning("[HybridRetriever] sklearn not installed — TF-IDF unavailable")
            return None, None, []

        docs: list[str] = []
        paths: list[str] = []
        for f in files:
            content = _read_file_safe(f)
            if content is None:
                continue
            docs.append(content)
            paths.append(str(f))

        if not docs:
            return None, None, []

        try:
            vectorizer = TfidfVectorizer(
                tokenizer=_tokenize,
                token_pattern=None,
                max_features=5000,
                sublinear_tf=True,
            )
            matrix = vectorizer.fit_transform(docs)
            return vectorizer, matrix, paths
        except Exception as e:
            logger.warning(f"[HybridRetriever] TF-IDF build failed: {e}")
            return None, None, []

    def get_relevant_files(
        self,
        task_description: str,
        error_message: str = "",
        current_file_path: str = "",
        top_n: int = 5,
    ) -> list[str]:
        """Return top_n most relevant file paths for the given query.

        For large projects (≥ 50 files) with a registry: uses LightRAG graph retrieval.
        For small projects (< 50 files): uses BM25 + TF-IDF hybrid.
        The current_file_path is always included in the result.
        """
        files = self._collect_python_files()
        if not files:
            logger.info("[HybridRetriever] Empty workspace — returning empty list")
            return []

        if len(files) <= top_n:
            return [str(f) for f in files]

        # ── LightRAG path for large projects ─────────────────────────────────
        # Why: for 50+ file projects, keyword search misses cross-file relationships.
        # LightRAG's graph traversal finds callers/dependencies of the failing file.
        if len(files) >= 50 and self._registry is not None:
            try:
                import asyncio
                from managers_os.core.memory.lightrag_store import get_project_store
                store = get_project_store(str(self.workspace_path), self._registry)

                # Run async query in sync context
                loop = asyncio.get_event_loop()
                if loop.is_running():
                    # We're inside an async context — schedule as a task
                    # but return BM25 results immediately (LightRAG is async-only)
                    # The caller can await store.query() directly for async contexts
                    logger.info("[HybridRetriever] Large project — LightRAG available (use async query)")
                else:
                    context = loop.run_until_complete(
                        store.query(task_description, error_message, mode="hybrid")
                    )
                    if context:
                        logger.info(f"[HybridRetriever] LightRAG returned {len(context)} chars of context")
                        # LightRAG returns context text, not file paths.
                        # Extract file paths mentioned in the context.
                        import re as _re
                        mentioned = _re.findall(r'[\w/]+\.py', context)
                        result = []
                        if current_file_path and Path(current_file_path).exists():
                            result.append(current_file_path)
                        for m in mentioned:
                            candidate = self.workspace_path / m
                            if candidate.exists() and str(candidate) not in result:
                                result.append(str(candidate))
                            if len(result) >= top_n:
                                break
                        if len(result) >= 2:
                            return result[:top_n]
            except Exception as e:
                logger.warning(f"[HybridRetriever] LightRAG path failed: {e} — falling back to BM25")

        query = f"{task_description} {error_message}".strip()
        query_tokens = _tokenize(query)

        if not query_tokens:
            # No meaningful query — return most recently modified files
            files_sorted = sorted(files, key=lambda f: f.stat().st_mtime, reverse=True)
            return [str(f) for f in files_sorted[:top_n]]

        # ── Method A: BM25 ────────────────────────────────────────────────────
        bm25_scores: dict[str, float] = {}
        try:
            bm25, bm25_paths, _ = self._build_bm25_index(files)
            if bm25 is not None and bm25_paths:
                raw_scores = bm25.get_scores(query_tokens)
                for path, score in zip(bm25_paths, raw_scores):
                    bm25_scores[path] = float(score)
        except Exception as e:
            logger.warning(f"[HybridRetriever] BM25 scoring failed: {e}")

        # ── Method B: TF-IDF ─────────────────────────────────────────────────
        tfidf_scores: dict[str, float] = {}
        try:
            from sklearn.metrics.pairwise import cosine_similarity
            import numpy as np

            vectorizer, matrix, tfidf_paths = self._build_tfidf_index(files)
            if vectorizer is not None and matrix is not None and tfidf_paths:
                query_vec = vectorizer.transform([query])
                sims = cosine_similarity(query_vec, matrix).flatten()
                for path, score in zip(tfidf_paths, sims):
                    tfidf_scores[path] = float(score)
        except ImportError:
            pass  # sklearn not available
        except Exception as e:
            logger.warning(f"[HybridRetriever] TF-IDF scoring failed: {e}")

        # ── Hybrid combination ────────────────────────────────────────────────
        all_paths = set(bm25_scores.keys()) | set(tfidf_scores.keys())
        if not all_paths:
            # Both methods failed — alphabetical fallback
            logger.warning("[HybridRetriever] Both methods failed — using alphabetical fallback")
            return [str(f) for f in sorted(files)[:top_n]]

        # Rank-based combination (lower rank = better)
        def _rank_dict(scores: dict[str, float]) -> dict[str, int]:
            sorted_paths = sorted(scores, key=scores.get, reverse=True)
            return {p: i + 1 for i, p in enumerate(sorted_paths)}

        bm25_ranks = _rank_dict(bm25_scores) if bm25_scores else {}
        tfidf_ranks = _rank_dict(tfidf_scores) if tfidf_scores else {}
        max_rank = len(all_paths) + 1

        combined: dict[str, float] = {}
        for path in all_paths:
            br = bm25_ranks.get(path, max_rank)
            tr = tfidf_ranks.get(path, max_rank)
            # Lower combined score = more relevant
            combined[path] = (br * 0.6) + (tr * 0.4)

        ranked = sorted(combined, key=combined.get)

        # Always include current_file_path if provided
        result: list[str] = []
        if current_file_path and Path(current_file_path).exists():
            result.append(current_file_path)

        for path in ranked:
            if path not in result:
                result.append(path)
            if len(result) >= top_n:
                break

        logger.info(
            f"[HybridRetriever] Returning {len(result)} relevant files "
            f"(BM25: {'OK' if bm25_scores else 'N/A'}, "
            f"TF-IDF: {'OK' if tfidf_scores else 'N/A'})"
        )
        return result
