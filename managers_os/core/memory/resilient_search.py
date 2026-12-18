import re
import logging
import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)


@dataclass
class SearchResult:
    """Search result"""
    file_path: str
    content: str
    relevance_score: float
    source: str  # chromadb | grep


class ResilientCodeSearch:
    """Code search with ChromaDB + grep fallback"""
    
    def __init__(self, chroma_client, workspace_path: str, brain_notifier=None):
        self.chroma_client = chroma_client
        self.workspace_path = Path(workspace_path)
        self.brain_notifier = brain_notifier
        self._degraded_mode = False
    
    async def search(
        self,
        query: str,
        n_results: int = 5,
        file_types: Optional[list[str]] = None
    ) -> list[SearchResult]:
        """Search with automatic fallback"""
        if not self._degraded_mode:
            try:
                return await asyncio.wait_for(
                    self._chroma_search(query, n_results),
                    timeout=3.0
                )
            except asyncio.TimeoutError:
                logger.warning("ChromaDB search timeout, falling back to grep")
                self._degraded_mode = True
                if self.brain_notifier:
                    self.brain_notifier({"type": "search_degraded", "reason": "timeout"})
            except Exception as e:
                logger.warning(f"ChromaDB search failed: {e}, falling back to grep")
                self._degraded_mode = True
                if self.brain_notifier:
                    self.brain_notifier({"type": "search_degraded", "reason": str(e)})
        
        # Fallback to grep
        return await self._grep_search(query, n_results, file_types)
    
    async def _chroma_search(self, query: str, n_results: int) -> list[SearchResult]:
        """Search using ChromaDB"""
        # Placeholder - actual ChromaDB implementation would go here
        results = []
        return results
    
    async def _grep_search(
        self,
        query: str,
        n_results: int,
        file_types: Optional[list[str]] = None
    ) -> list[SearchResult]:
        """Grep-based search fallback"""
        results = []
        
        # Walk workspace
        for file_path in self.workspace_path.rglob("*"):
            # Skip directories and hidden files
            if file_path.is_dir() or file_path.name.startswith("."):
                continue
            
            # Skip node_modules, .git, etc.
            if any(part in file_path.parts for part in ["node_modules", ".git", "__pycache__"]):
                continue
            
            # Filter by file type
            if file_types and file_path.suffix not in file_types:
                continue
            
            try:
                with open(file_path, "r", encoding="utf-8") as f:
                    content = f.read()
                
                # Search for query
                matches = list(re.finditer(re.escape(query), content, re.IGNORECASE))
                if matches:
                    # Calculate relevance (match density)
                    relevance = len(matches) / max(len(content), 1) * 1000
                    
                    # Extract context around first match
                    match_pos = matches[0].start()
                    start = max(0, match_pos - 200)
                    end = min(len(content), match_pos + 200)
                    context = content[start:end]
                    
                    results.append(SearchResult(
                        file_path=str(file_path.relative_to(self.workspace_path)),
                        content=context,
                        relevance_score=relevance,
                        source="grep"
                    ))
            
            except Exception as e:
                logger.debug(f"Failed to search {file_path}: {e}")
        
        # Sort by relevance and return top N
        results.sort(key=lambda r: r.relevance_score, reverse=True)
        return results[:n_results]
    
    async def attempt_recovery(self):
        """Attempt to recover ChromaDB connection"""
        if not self._degraded_mode:
            return
        
        try:
            # Try heartbeat
            if self.chroma_client:
                # Placeholder - actual heartbeat check
                self._degraded_mode = False
                logger.info("ChromaDB recovered")
                if self.brain_notifier:
                    self.brain_notifier({"type": "search_recovered"})
        except Exception as e:
            logger.debug(f"ChromaDB still unavailable: {e}")
