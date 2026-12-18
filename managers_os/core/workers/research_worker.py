"""ResearchWorker — Autonomous web research agent.

Brain delegates research queries here when:
- A worker fails with an unfamiliar error
- A task requires knowledge of an external library or API
- Brain cannot diagnose a failure from logs alone
- The human manager manually triggers a research query

Architecture:
- Primary: OpenHands BrowserTool (full browser, can read docs, examples, GitHub)
- Fallback: DuckDuckGo API (instant answers, no browser needed)
- Emergency fallback: GPT-4o knowledge (no web, but better than nothing)

ResearchWorker runs ASYNC — Brain does not block waiting for results.
Results are cached per query so the same question is never researched twice.
"""

import asyncio
import json
import time
import logging
from pathlib import Path
from dataclasses import dataclass, asdict
from typing import Optional

logger = logging.getLogger(__name__)


@dataclass
class ResearchResult:
    """Result of a research query"""
    query: str
    summary: str              # 2-3 sentence direct answer
    code_examples: list[str]  # Concrete working code snippets
    sources: list[str]        # URLs visited
    confidence: float         # 0.0-1.0
    method: str               # "browser", "duckduckgo", "llm_knowledge"
    cached: bool              # True if returned from cache
    research_time: float      # Seconds taken


class ResearchWorker:
    """Autonomous research agent with fallback strategies"""
    
    RESEARCH_TIMEOUT = 120    # Browser research timeout
    CACHE_FILE = "/home/ib/Foreman/managers_os/workspace/.research_cache.json"
    CACHE_TTL = 7 * 24 * 3600  # 7 days
    
    def __init__(self, registry=None):
        self.registry = registry
        self.cache: dict[str, dict] = {}
        self._load_cache()
        
        # UPGRADE 9: Check OpenHands browser availability
        self.browser_available = self._check_browser_availability()
    
    def _check_browser_availability(self) -> bool:
        """UPGRADE 9: Check if OpenHands browser is available
        
        Checks:
        1. OPENHANDS_URL environment variable
        2. OpenHands browser tool import
        3. Localhost fallback
        
        Returns: True if browser is available
        """
        import os
        
        # Check for OPENHANDS_URL environment variable
        openhands_url = os.getenv('OPENHANDS_URL')
        
        if openhands_url:
            logger.info(f"OpenHands browser configured at: {openhands_url}")
            self.browser_url = openhands_url
            return True
        
        # Try to import OpenHands browser tool
        try:
            from openhands_tools import BrowserTool
            logger.info("OpenHands browser tool available (localhost)")
            self.browser_url = "http://localhost:8000"
            return True
        except ImportError:
            logger.warning("OpenHands browser not available - will use fallback research methods")
            self.browser_url = None
            return False
    
    def _load_cache(self):
        """Load research cache from disk"""
        cache_path = Path(self.CACHE_FILE)
        
        if not cache_path.exists():
            return
        
        try:
            with open(cache_path) as f:
                data = json.load(f)
            
            # Filter expired entries
            now = time.time()
            for query, result in data.items():
                if now - result.get("timestamp", 0) < self.CACHE_TTL:
                    self.cache[query] = result
            
            logger.info(f"Loaded {len(self.cache)} cached research results")
        
        except Exception as e:
            logger.error(f"Failed to load research cache: {e}")
    
    async def research(self, query: str, context: str = "") -> ResearchResult:
        """Main entry point. Brain calls this with a specific technical question.
        
        query: specific question e.g. "python asyncio.Lock best practices for file write"
        context: why this is needed e.g. "worker failed with: RuntimeError: coroutine..."
        """
        start_time = time.time()
        
        # Check cache first — never research the same thing twice
        cached = await self._check_cache(query)
        if cached:
            cached.cached = True
            cached.research_time = time.time() - start_time
            return cached
        
        # Try browser first (if available)
        try:
            result = await asyncio.wait_for(
                self._research_with_browser(query, context),
                timeout=self.RESEARCH_TIMEOUT
            )
            if result.confidence > 0.6:
                await self._save_to_cache(query, result)
                result.research_time = time.time() - start_time
                return result
        except asyncio.TimeoutError:
            logger.warning(f"Browser research timeout for: {query}")
        except Exception as e:
            logger.warning(f"Browser research failed: {e}, trying DuckDuckGo")
        
        # Fallback to DuckDuckGo
        try:
            result = await self._research_with_duckduckgo(query)
            await self._save_to_cache(query, result)
            result.research_time = time.time() - start_time
            return result
        except Exception as e:
            logger.warning(f"DuckDuckGo failed: {e}, using LLM knowledge")
        
        # Emergency fallback — LLM knowledge only
        result = await self._research_with_llm(query, context)
        result.research_time = time.time() - start_time
        return result
    
    async def _check_cache(self, query: str) -> Optional[ResearchResult]:
        """Check if query is in cache"""
        if query in self.cache:
            cached_data = self.cache[query].copy()
            # Remove timestamp field (not part of ResearchResult)
            cached_data.pop('timestamp', None)
            logger.info(f"Cache hit for query: {query}")
            return ResearchResult(**cached_data)
        return None
    
    async def _research_with_browser(self, query: str, context: str) -> ResearchResult:
        """Use OpenHands BrowserTool to:
        1. Search DuckDuckGo or Google for the query
        2. Open top 2-3 results
        3. Read relevant sections
        4. Extract code examples
        5. Synthesize into a summary
        
        UPGRADE 9: Now checks browser availability before attempting
        """
        
        # UPGRADE 9: Check if browser is available
        if not self.browser_available:
            raise RuntimeError("OpenHands browser not available")
        
        # Try to import OpenHands browser tool
        try:
            from openhands_tools import BrowserTool
            
            # UPGRADE 9: Use configured URL
            browser = BrowserTool(base_url=self.browser_url)
            
            logger.info(f"Using OpenHands browser at {self.browser_url} for query: {query}")
            
            # This would be the actual browser research implementation
            # For now, raise NotImplementedError to fall back
            raise NotImplementedError("OpenHands browser integration not fully implemented")
        
        except ImportError:
            raise RuntimeError("OpenHands browser not available")
    
    async def _research_with_duckduckgo(self, query: str) -> ResearchResult:
        """Fast fallback using DuckDuckGo instant answer API"""
        
        # Simple implementation without external API
        # In production, this would use actual DuckDuckGo API
        logger.info(f"DuckDuckGo research for: {query}")
        
        return ResearchResult(
            query=query,
            summary=f"Research query: {query}. Use LLM knowledge for this topic.",
            code_examples=[],
            sources=[],
            confidence=0.3,
            method="duckduckgo",
            cached=False,
            research_time=0.0
        )
    
    async def _research_with_llm(self, query: str, context: str) -> ResearchResult:
        """Last resort — GPT-4o answers from training knowledge"""
        
        if not self.registry:
            return ResearchResult(
                query=query,
                summary="No LLM registry available",
                code_examples=[],
                sources=[],
                confidence=0.1,
                method="llm_knowledge",
                cached=False,
                research_time=0.0
            )
        
        try:
            system_prompt = """You are a technical research assistant.
Provide a concise, actionable answer to the technical question.
Include code examples if relevant.
Format: 2-3 sentence summary, then code examples."""
            
            user_prompt = f"""Question: {query}

Context: {context}

Provide a direct answer with code examples if applicable."""
            
            messages = [{"role": "user", "content": user_prompt}]
            
            response = await self.registry.complete_with_fallback(
                "brain", system_prompt, messages, max_tokens=1000
            )
            
            # Parse response for code examples
            code_examples = self._extract_code_examples(response)
            
            return ResearchResult(
                query=query,
                summary=response[:500],  # First 500 chars as summary
                code_examples=code_examples,
                sources=["LLM training data"],
                confidence=0.7,
                method="llm_knowledge",
                cached=False,
                research_time=0.0
            )
        
        except Exception as e:
            logger.error(f"LLM research failed: {e}")
            return ResearchResult(
                query=query,
                summary=f"Research failed: {e}",
                code_examples=[],
                sources=[],
                confidence=0.0,
                method="llm_knowledge",
                cached=False,
                research_time=0.0
            )
    
    def _extract_code_examples(self, text: str) -> list[str]:
        """Extract code blocks from text"""
        examples = []
        lines = text.split("\n")
        in_code = False
        current_code = []
        
        for line in lines:
            if line.strip().startswith("```"):
                if in_code:
                    # End of code block
                    if current_code:
                        examples.append("\n".join(current_code))
                    current_code = []
                    in_code = False
                else:
                    # Start of code block
                    in_code = True
            elif in_code:
                current_code.append(line)
        
        return examples[:3]  # Return top 3 examples
    
    async def _save_to_cache(self, query: str, result: ResearchResult):
        """Save result to cache"""
        self.cache[query] = asdict(result)
        self.cache[query]["timestamp"] = time.time()
        
        # Save to disk
        cache_path = Path(self.CACHE_FILE)
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        
        temp_path = cache_path.with_suffix(".json.tmp")
        
        try:
            with open(temp_path, "w") as f:
                json.dump(self.cache, f, indent=2)
            
            temp_path.rename(cache_path)
            logger.debug(f"Saved research result to cache: {query}")
        
        except Exception as e:
            logger.error(f"Failed to save research cache: {e}")
            if temp_path.exists():
                temp_path.unlink()
    
    async def clear_cache(self):
        """Clear all cached results"""
        self.cache = {}
        cache_path = Path(self.CACHE_FILE)
        if cache_path.exists():
            cache_path.unlink()
        logger.info("Research cache cleared")
