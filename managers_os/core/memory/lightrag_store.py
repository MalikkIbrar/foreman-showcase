"""LightRAGStore — graph-based knowledge retrieval for large projects.

For projects with ≥ 50 Python files, BM25+TF-IDF keyword search breaks down
because it treats code as a bag of words. LightRAG builds a knowledge graph:
  - Entities: functions, classes, modules
  - Edges: "A calls B", "A imports B", "A inherits from B"

This lets the retriever answer: "what files are relevant to a failure in
routes/users.py?" by traversing the graph to find all callers and dependencies,
not just files that share keywords.

Two instances:
  - Project LightRAG: per-project, disposable, indexes current project files
  - Global LightRAG: persistent at ~/.foreman/knowledge/lightrag/, indexes
    skills and patterns learned across all projects

Architecture:
  - LightRAG uses DeepSeek (via our provider registry) for entity extraction
  - Embeddings use OpenAI text-embedding-3-small (DeepSeek has no embeddings)
  - Fallback: if LightRAG fails for any reason → return [] silently
  - Large files (>50KB): chunked into 2000-char segments before indexing
  - Max project index: 50 most recently modified files
"""

import asyncio
import hashlib
import logging
import os
import time
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

_LARGE_FILE_THRESHOLD = 50 * 1024  # 50KB
_CHUNK_SIZE = 2000
_MAX_PROJECT_FILES = 50
_GLOBAL_LIGHTRAG_DIR = Path.home() / ".foreman" / "knowledge" / "lightrag"


def _chunk_text(text: str, chunk_size: int = _CHUNK_SIZE) -> list[str]:
    """Split large text into overlapping chunks for indexing.

    Why overlap: code context often spans chunk boundaries. A 200-char overlap
    ensures function signatures and their bodies aren't split across chunks.
    """
    if len(text) <= chunk_size:
        return [text]
    chunks = []
    overlap = 200
    start = 0
    while start < len(text):
        end = min(start + chunk_size, len(text))
        chunks.append(text[start:end])
        start += chunk_size - overlap
    return chunks


def _get_recent_files(workspace_path: Path, max_files: int = _MAX_PROJECT_FILES) -> list[Path]:
    """Return the N most recently modified Python files."""
    try:
        files = [
            f for f in workspace_path.rglob("*.py")
            if f.is_file() and not f.name.startswith(".")
        ]
        files.sort(key=lambda f: f.stat().st_mtime, reverse=True)
        return files[:max_files]
    except Exception:
        return []


def _make_llm_func(registry):
    """Create an async LLM function for LightRAG using our provider registry.

    LightRAG calls this function to extract entities and relationships from code.
    We route it through our existing DeepSeek/OpenAI provider.
    """
    async def llm_func(prompt: str, system_prompt: str = None, **kwargs) -> str:
        try:
            provider = registry.get("brain")
            messages = [{"role": "user", "content": prompt}]
            sys = system_prompt or "You are a helpful assistant."
            response = await provider.client.chat.completions.create(
                model=provider.config.model,
                messages=[{"role": "system", "content": sys}] + messages,
                max_tokens=kwargs.get("max_tokens", 512),
                temperature=0.1,
                timeout=60,
            )
            return response.choices[0].message.content
        except Exception as e:
            logger.warning(f"[lightrag] LLM func error: {e}")
            return ""
    return llm_func


def _make_embed_func(registry):
    """Create an embedding function for LightRAG.

    Uses OpenAI text-embedding-3-small if OPENAI_API_KEY is set,
    otherwise falls back to a simple TF-IDF-based pseudo-embedding.
    """
    import numpy as np

    openai_key = os.getenv("OPENAI_API_KEY", "")

    if openai_key and len(openai_key) > 10:
        async def embed_func(texts: list[str]) -> np.ndarray:
            try:
                import openai as _openai
                client = _openai.AsyncOpenAI(api_key=openai_key)
                response = await client.embeddings.create(
                    model="text-embedding-3-small",
                    input=texts,
                )
                return np.array([e.embedding for e in response.data])
            except Exception as e:
                logger.warning(f"[lightrag] Embedding error: {e} — using zeros")
                return np.zeros((len(texts), 1536))
    else:
        # Fallback: TF-IDF pseudo-embeddings (no API key needed)
        from sklearn.feature_extraction.text import TfidfVectorizer

        _vectorizer = TfidfVectorizer(max_features=512)
        _fitted = False

        async def embed_func(texts: list[str]) -> np.ndarray:
            nonlocal _fitted
            try:
                if not _fitted or len(texts) > 1:
                    _vectorizer.fit(texts)
                    _fitted = True
                vecs = _vectorizer.transform(texts).toarray()
                # Pad/truncate to 512 dims
                result = np.zeros((len(texts), 512))
                result[:, :vecs.shape[1]] = vecs
                return result
            except Exception as e:
                logger.warning(f"[lightrag] TF-IDF embed error: {e}")
                return np.zeros((len(texts), 512))

    return embed_func


class LightRAGStore:
    """Graph-based knowledge retrieval using LightRAG.

    Usage:
        store = LightRAGStore(workspace_code_path, registry)
        await store.index_files(file_paths)          # index new/changed files
        results = await store.query(task_desc, error) # get relevant context
    """

    def __init__(self, workspace_code_path: str, registry, is_global: bool = False):
        self.workspace_path = Path(workspace_code_path)
        self.registry = registry
        self.is_global = is_global

        if is_global:
            self.cache_dir = _GLOBAL_LIGHTRAG_DIR
        else:
            self.cache_dir = self.workspace_path.parent / "lightrag_cache"

        self._rag: Optional[object] = None  # LightRAG instance, lazy-initialized
        self._indexed_files: dict[str, float] = {}  # path → mtime at index time
        self._index_cache_file = self.cache_dir / ".indexed_files.json"
        self._available = None  # None = not checked yet, True/False after check

    def _is_available(self) -> bool:
        """Check if LightRAG is importable. Cached after first check."""
        if self._available is None:
            try:
                import lightrag  # noqa: F401
                self._available = True
            except ImportError:
                self._available = False
                logger.warning("[lightrag] lightrag-hku not installed — LightRAG disabled")
        return self._available

    async def _get_rag(self):
        """Lazy-initialize LightRAG instance."""
        if self._rag is not None:
            return self._rag
        if not self._is_available():
            return None

        try:
            from lightrag import LightRAG, QueryParam  # noqa: F401
            import numpy as np

            self.cache_dir.mkdir(parents=True, exist_ok=True)

            llm_func = _make_llm_func(self.registry)
            embed_func = _make_embed_func(self.registry)

            # Determine embedding dimension
            try:
                test_embed = await embed_func(["test"])
                embed_dim = test_embed.shape[1]
            except Exception:
                embed_dim = 512

            from lightrag.utils import EmbeddingFunc

            self._rag = LightRAG(
                working_dir=str(self.cache_dir),
                llm_model_func=llm_func,
                embedding_func=EmbeddingFunc(
                    embedding_dim=embed_dim,
                    max_token_size=8192,
                    func=embed_func,
                ),
            )
            self._load_index_cache()
            logger.info(f"[lightrag] Initialized at {self.cache_dir}")
            return self._rag
        except Exception as e:
            logger.warning(f"[lightrag] Init failed: {e} — disabling LightRAG")
            self._available = False
            return None

    def _load_index_cache(self):
        """Load the record of which files have been indexed and at what mtime."""
        if self._index_cache_file.exists():
            try:
                import json
                data = json.loads(self._index_cache_file.read_text())
                self._indexed_files = data
            except Exception:
                self._indexed_files = {}

    def _save_index_cache(self):
        """Persist the indexed files record."""
        try:
            import json
            self._index_cache_file.write_text(json.dumps(self._indexed_files, indent=2))
        except Exception as e:
            logger.warning(f"[lightrag] Could not save index cache: {e}")

    async def index_files(self, file_paths: list[str]) -> int:
        """Incrementally index files — only re-index files changed since last run.

        Returns number of files actually indexed (0 if all cached).
        """
        rag = await self._get_rag()
        if rag is None:
            return 0

        indexed_count = 0
        for fp in file_paths:
            path = Path(fp)
            if not path.exists() or not path.is_file():
                continue

            try:
                mtime = path.stat().st_mtime
                # Skip if already indexed at this mtime
                if self._indexed_files.get(fp) == mtime:
                    continue

                content = path.read_text(encoding="utf-8", errors="replace")
                if not content.strip():
                    continue

                # Skip binary-looking files
                if "\x00" in content[:1000]:
                    continue

                # Chunk large files
                chunks = _chunk_text(content) if len(content) > _LARGE_FILE_THRESHOLD else [content]

                for i, chunk in enumerate(chunks):
                    doc_id = f"{fp}::chunk{i}" if len(chunks) > 1 else fp
                    # LightRAG insert: add document to graph
                    await rag.ainsert(chunk)

                self._indexed_files[fp] = mtime
                indexed_count += 1
                logger.debug(f"[lightrag] Indexed: {path.name} ({len(chunks)} chunk(s))")

            except Exception as e:
                logger.warning(f"[lightrag] Could not index {fp}: {e}")

        if indexed_count > 0:
            self._save_index_cache()
            logger.info(f"[lightrag] Indexed {indexed_count} new/changed files")

        return indexed_count

    async def query(
        self,
        task_description: str,
        error_message: str = "",
        mode: str = "hybrid",
    ) -> str:
        """Query the knowledge graph for relevant context.

        mode options:
          "local"  — fast, searches direct neighbors only
          "global" — slower, understands cross-file relationships
          "hybrid" — best of both, used for Level 4-5 healing

        Returns a context string to inject into the healing prompt.
        Falls back to "" if LightRAG is unavailable.
        """
        rag = await self._get_rag()
        if rag is None:
            return ""

        query_text = f"{task_description} {error_message}".strip()
        if not query_text:
            return ""

        try:
            from lightrag import QueryParam
            result = await rag.aquery(
                query_text,
                param=QueryParam(mode=mode),
            )
            if result and isinstance(result, str) and len(result) > 10:
                logger.info(f"[lightrag] Query returned {len(result)} chars (mode={mode})")
                return result[:3000]  # cap to avoid token bloat
            return ""
        except Exception as e:
            logger.warning(f"[lightrag] Query failed: {e} — returning empty context")
            return ""

    async def index_workspace(self) -> int:
        """Index the entire workspace (up to MAX_PROJECT_FILES most recent files).

        Also builds and indexes the AST dependency graph so LightRAG understands
        cross-file relationships (who calls what, who imports what).
        """
        files = _get_recent_files(self.workspace_path, _MAX_PROJECT_FILES)
        file_paths = [str(f) for f in files]
        count = await self.index_files(file_paths)

        # Build and index AST dependency graph
        if file_paths:
            try:
                from managers_os.core.brain.ast_analyzer import ASTAnalyzer
                analyzer = ASTAnalyzer()
                graph = analyzer.build_dependency_graph(file_paths)
                graph_text = analyzer.format_for_lightrag(graph)
                if graph_text.strip():
                    rag = await self._get_rag()
                    if rag:
                        await rag.ainsert(graph_text)
                        logger.info(
                            f"[lightrag] Indexed AST graph: {graph['files_analyzed']} files, "
                            f"{len(graph['entities'])} entities, {len(graph['edges'])} edges"
                        )
            except Exception as e:
                logger.warning(f"[lightrag] AST graph indexing failed (non-fatal): {e}")

        return count


# ── Module-level singletons ───────────────────────────────────────────────────
_project_stores: dict[str, LightRAGStore] = {}  # project_id → store
_global_store: Optional[LightRAGStore] = None


def get_project_store(workspace_code_path: str, registry) -> LightRAGStore:
    """Get or create a project-scoped LightRAG store."""
    key = str(workspace_code_path)
    if key not in _project_stores:
        _project_stores[key] = LightRAGStore(workspace_code_path, registry, is_global=False)
    return _project_stores[key]


def get_global_store(registry) -> LightRAGStore:
    """Get or create the global persistent LightRAG store."""
    global _global_store
    if _global_store is None:
        _global_store = LightRAGStore(
            str(_GLOBAL_LIGHTRAG_DIR / "workspace"),
            registry,
            is_global=True,
        )
    return _global_store
