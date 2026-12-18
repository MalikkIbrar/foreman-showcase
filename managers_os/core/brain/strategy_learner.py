"""Two-Tier Strategy Learning System - Session + Global learning

The StrategyLearner tracks success/failure patterns at two levels:
1. Global learning: Cross-project patterns (npm timeout, import errors, syntax errors)
2. Session learning: Project-specific patterns (variable names, project logic)

Brain uses GPT-4o to classify whether an error is project-specific or general,
then writes to the appropriate file(s). When recommending strategies, it checks
both global and session learning, merging results to pick the highest success rate.

Production-hardened with:
- Corrupted file recovery
- Concurrent access protection
- Bounded data growth (max 500 entries per file)
- Network failure resilience
"""

import json
import logging
import asyncio
from pathlib import Path
from typing import Optional, Literal
from dataclasses import dataclass, asdict
from collections import defaultdict
from datetime import datetime

logger = logging.getLogger(__name__)


@dataclass
class StrategyAttempt:
    """Record of a single strategy attempt"""
    task_type: str  # e.g., "file_creation", "api_integration", "install"
    error_type: str  # e.g., "syntax_error", "import_error", "timeout"
    strategy: str  # e.g., "brain_diagnosis", "web_search", "workspace_analysis"
    success: bool
    attempt_number: int
    error_message: str = ""  # Full error for classification
    # M-2.1: richer fields
    pattern_type: str = ""       # e.g., "circular_import", "missing_dependency", "logic_bug"
    resolution_level: int = 0    # 1-5 healing level that resolved it (0 = unresolved)
    fix_pattern: str = ""        # Short description of what fix worked
    project_type: str = ""       # e.g., "fastapi", "cli", "script"
    file_type: str = ""          # e.g., "main", "router", "model", "test"


class StrategyLearner:
    """Two-tier learning: global + session-specific patterns
    
    Production features:
    - Thread-safe with asyncio.Lock
    - Handles corrupted learning files
    - Caps data at 500 entries per file (rotates oldest)
    - Graceful degradation on errors
    - GPT-4o classification of error scope
    """
    
    # Class-level lock for thread safety across all instances
    _global_lock = asyncio.Lock()
    
    # Maximum entries per file to prevent unbounded growth
    MAX_ENTRIES = 500
    
    def __init__(self, workspace_path: Path, project_id: str, registry=None):
        self.workspace_path = workspace_path
        self.project_id = project_id
        self.registry = registry  # For GPT-4o classification
        
        # Global learning file (shared across all projects)
        self.global_learning_file = workspace_path / ".foreman_global_learning.json"
        
        # Session learning file (project-specific)
        self.session_learning_file = workspace_path / project_id / ".foreman_learning.json"
        
        # In-memory learning data
        # Structure: {task_type: {error_type: {strategy: {"success": int, "failure": int, "last_used": timestamp}}}}
        self.global_learning_data: dict = defaultdict(lambda: defaultdict(lambda: defaultdict(lambda: {"success": 0, "failure": 0, "last_used": 0})))
        self.session_learning_data: dict = defaultdict(lambda: defaultdict(lambda: defaultdict(lambda: {"success": 0, "failure": 0, "last_used": 0})))
        
        # Load existing learning data
        self._load_learning_data()
    
    def _load_learning_data(self):
        """Load both global and session learning data"""
        # Load global learning
        self._load_file(self.global_learning_file, self.global_learning_data, "global")
        
        # Load session learning
        self._load_file(self.session_learning_file, self.session_learning_data, "session")
    
    def _load_file(self, file_path: Path, data_dict: dict, scope: str):
        """Load learning data from a specific file with corruption recovery"""
        if not file_path.exists():
            logger.info(f"No existing {scope} learning data found, starting fresh")
            return
        
        try:
            with open(file_path) as f:
                data = json.load(f)
                
            # Validate structure
            if not isinstance(data, dict):
                raise ValueError(f"{scope} learning data is not a dictionary")
            
            # Convert to defaultdict structure
            for task_type, errors in data.items():
                if not isinstance(errors, dict):
                    logger.warning(f"Invalid task_type data for {task_type} in {scope}, skipping")
                    continue
                    
                for error_type, strategies in errors.items():
                    if not isinstance(strategies, dict):
                        logger.warning(f"Invalid error_type data for {task_type}/{error_type} in {scope}, skipping")
                        continue
                        
                    for strategy, stats in strategies.items():
                        if not isinstance(stats, dict):
                            logger.warning(f"Invalid strategy data for {task_type}/{error_type}/{strategy} in {scope}, skipping")
                            continue
                        
                        # Ensure all required fields exist
                        data_dict[task_type][error_type][strategy] = {
                            "success": stats.get("success", 0),
                            "failure": stats.get("failure", 0),
                            "last_used": stats.get("last_used", 0)
                        }
            
            logger.info(f"Loaded {scope} strategy learning data from {file_path}")
            
        except json.JSONDecodeError as e:
            logger.error(f"{scope} learning file corrupted (JSON error): {e}")
            logger.warning(f"Deleting corrupted {scope} learning file and starting fresh")
            self._delete_corrupted_file(file_path)
            
        except Exception as e:
            logger.error(f"Failed to load {scope} learning data: {e}")
            logger.warning(f"Deleting corrupted {scope} learning file and starting fresh")
            self._delete_corrupted_file(file_path)
    
    def _delete_corrupted_file(self, file_path: Path):
        """Delete corrupted learning file"""
        try:
            if file_path.exists():
                # Backup corrupted file before deleting
                backup_path = file_path.with_suffix('.json.corrupted')
                file_path.rename(backup_path)
                logger.info(f"Backed up corrupted file to {backup_path}")
        except Exception as e:
            logger.error(f"Failed to backup corrupted file: {e}")
            try:
                file_path.unlink()
            except:
                pass
    
    async def record_attempt(self, attempt: StrategyAttempt):
        """Record a strategy attempt outcome with two-tier classification
        
        Uses GPT-4o to determine if error is SESSION or GLOBAL scope,
        then writes to appropriate file(s).
        """
        task_type = attempt.task_type
        error_type = attempt.error_type
        strategy = attempt.strategy
        
        # Classify error scope using GPT-4o
        scope = await self._classify_error_scope(attempt)
        
        logger.info(f"Error classified as {scope} scope: {task_type}/{error_type}")
        
        # Update statistics based on scope
        timestamp = datetime.now().timestamp()
        
        if scope == "GLOBAL" or scope == "BOTH":
            # Update global learning
            if attempt.success:
                self.global_learning_data[task_type][error_type][strategy]["success"] += 1
            else:
                self.global_learning_data[task_type][error_type][strategy]["failure"] += 1
            self.global_learning_data[task_type][error_type][strategy]["last_used"] = timestamp
            logger.info(f"✓ Recorded to GLOBAL: {strategy} for {task_type}/{error_type}")
        
        if scope == "SESSION" or scope == "BOTH":
            # Update session learning
            if attempt.success:
                self.session_learning_data[task_type][error_type][strategy]["success"] += 1
            else:
                self.session_learning_data[task_type][error_type][strategy]["failure"] += 1
            self.session_learning_data[task_type][error_type][strategy]["last_used"] = timestamp
            logger.info(f"✓ Recorded to SESSION: {strategy} for {task_type}/{error_type}")
        
        # Save to disk (async, thread-safe)
        await self._save_learning_data()
    
    async def _classify_error_scope(self, attempt: StrategyAttempt) -> Literal["SESSION", "GLOBAL", "BOTH"]:
        """Use GPT-4o to classify if error is project-specific or general
        
        Returns:
            "SESSION" - Project-specific (variable names, project logic)
            "GLOBAL" - General pattern (npm timeout, import errors, syntax errors)
            "BOTH" - Applicable to both scopes
        """
        # Quick heuristics for common cases (avoid LLM call)
        error_lower = attempt.error_message.lower() if attempt.error_message else ""
        task_type = attempt.task_type.lower()
        error_type = attempt.error_type.lower()
        
        # Definitely global patterns
        global_patterns = [
            "npm", "timeout", "timed out", "connection refused", "econnrefused",
            "module not found", "cannot find module", "importerror", "modulenotfounderror",
            "syntaxerror", "indentationerror", "unexpected token",
            "permission denied", "eacces", "enoent",
            "pip install", "yarn", "package not found"
        ]
        
        if any(pattern in error_lower for pattern in global_patterns):
            return "GLOBAL"
        
        if task_type in ["install", "setup"]:
            return "GLOBAL"
        
        if error_type in ["timeout", "import_error", "syntax_error", "permission_error", "not_found"]:
            return "GLOBAL"
        
        # Definitely session patterns
        session_patterns = [
            "undefined variable", "name error", "attributeerror",
            "specific to this project", "custom", "local"
        ]
        
        if any(pattern in error_lower for pattern in session_patterns):
            return "SESSION"
        
        # Use GPT-4o for ambiguous cases
        if self.registry:
            try:
                system_prompt = """You are classifying software errors as either project-specific (SESSION) or general patterns (GLOBAL).

Answer ONLY with one word: SESSION, GLOBAL, or BOTH.

GLOBAL examples: npm timeout, import errors, syntax errors, missing dependencies, network failures
SESSION examples: specific variable name errors, project-specific logic failures, custom validation errors"""
                
                user_prompt = f"""Task type: {attempt.task_type}
Error type: {attempt.error_type}
Error message: {attempt.error_message[:200] if attempt.error_message else "N/A"}

Is this error pattern project-specific (SESSION) or general (GLOBAL)?
Answer only: SESSION, GLOBAL, or BOTH"""
                
                provider = self.registry.get("brain")
                response = await provider.client.chat.completions.create(
                    model=provider.config.model,
                    messages=[
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt}
                    ],
                    max_tokens=10,
                    temperature=0.0
                )
                
                classification = response.choices[0].message.content.strip().upper()
                
                if classification in ["SESSION", "GLOBAL", "BOTH"]:
                    logger.info(f"GPT-4o classified as: {classification}")
                    return classification
                else:
                    logger.warning(f"Invalid GPT-4o response: {classification}, defaulting to GLOBAL")
                    return "GLOBAL"
                    
            except Exception as e:
                logger.error(f"GPT-4o classification failed: {e}, defaulting to GLOBAL")
                return "GLOBAL"
        
        # Default to GLOBAL if no registry
        return "GLOBAL"
    
    def get_best_strategy(self, task_type: str, error_type: str) -> str:
        """Get best strategy by merging global and session learning data
        
        Reads both global and session learning files, combines success rates
        with 60% weight for global and 40% weight for session. Returns the
        strategy with the highest combined success rate.
        
        Args:
            task_type: Type of task (e.g., "file_creation", "api_integration")
            error_type: Type of error (e.g., "syntax_error", "import_error")
        
        Returns:
            Best strategy name, or "brain_diagnosis" if no data exists
        """
        # Collect strategies from both global and session
        combined_scores = {}
        
        # Get global strategies
        if task_type in self.global_learning_data and error_type in self.global_learning_data[task_type]:
            global_strategies = self.global_learning_data[task_type][error_type]
            for strategy, stats in global_strategies.items():
                total = stats["success"] + stats["failure"]
                if total > 0:
                    success_rate = stats["success"] / total
                    # Weight global at 60%
                    combined_scores[strategy] = success_rate * 0.6
        
        # Get session strategies
        if task_type in self.session_learning_data and error_type in self.session_learning_data[task_type]:
            session_strategies = self.session_learning_data[task_type][error_type]
            for strategy, stats in session_strategies.items():
                total = stats["success"] + stats["failure"]
                if total > 0:
                    success_rate = stats["success"] / total
                    # Weight session at 40%
                    if strategy in combined_scores:
                        # Add to existing global score
                        combined_scores[strategy] += success_rate * 0.4
                    else:
                        # Session-only strategy
                        combined_scores[strategy] = success_rate * 0.4
        
        # Return best strategy if we have data
        if combined_scores:
            best_strategy = max(combined_scores, key=combined_scores.get)
            combined_rate = combined_scores[best_strategy]
            logger.info(f"Best strategy for {task_type}/{error_type}: '{best_strategy}' (combined score: {combined_rate:.1%})")
            return best_strategy
        
        # No data exists, return default
        logger.info(f"No learning data for {task_type}/{error_type}, using default: brain_diagnosis")
        return "brain_diagnosis"
    
    def get_recommended_strategy(self, task_type: str, error_type: str, attempt: int) -> str:
        """Get recommended strategy based on merged learning data
        
        This is a wrapper around get_best_strategy() for backward compatibility.
        
        Args:
            task_type: Type of task
            error_type: Type of error  
            attempt: Current attempt number (used for fallback only)
        
        Returns:
            Recommended strategy name
        """
        # Try to get best strategy from learning data
        best = self.get_best_strategy(task_type, error_type)
        
        # If we got a learned strategy, use it
        if best != "brain_diagnosis" or (task_type in self.global_learning_data or task_type in self.session_learning_data):
            return best
        
        # No learning data, use default strategy order
        default_strategies = {
            1: "normal_execution",
            2: "brain_diagnosis",
            3: "web_search",
            4: "workspace_analysis",
            5: "brain_rewrite"
        }
        
        return default_strategies.get(attempt, "brain_rewrite")
    
    def query_patterns(self, error_message: str) -> list[dict]:
        """M-2.2: Query learned patterns matching an error message.

        Returns a list of matching pattern records sorted by success rate (desc).
        Used by the Brain at Level 3+ self-healing to pick the best known fix.

        Each record: {error_type, strategy, success_rate, total_attempts, fix_pattern, resolution_level}
        """
        error_type = self.classify_error_type(error_message)
        results: list[dict] = []

        for scope_data in (self.global_learning_data, self.session_learning_data):
            for task_type, errors in scope_data.items():
                if error_type not in errors:
                    continue
                for strategy, stats in errors[error_type].items():
                    total = stats["success"] + stats["failure"]
                    if total == 0:
                        continue
                    success_rate = stats["success"] / total
                    results.append({
                        "error_type": error_type,
                        "task_type": task_type,
                        "strategy": strategy,
                        "success_rate": success_rate,
                        "total_attempts": total,
                        "fix_pattern": stats.get("fix_pattern", ""),
                        "resolution_level": stats.get("resolution_level", 0),
                    })

        # Deduplicate by strategy, keep highest success_rate
        seen: dict[str, dict] = {}
        for r in results:
            key = r["strategy"]
            if key not in seen or r["success_rate"] > seen[key]["success_rate"]:
                seen[key] = r

        return sorted(seen.values(), key=lambda x: x["success_rate"], reverse=True)

    async def _save_learning_data(self):
        """Save both global and session learning data with rotation
        
        Thread-safe with global lock to prevent concurrent writes.
        Rotates old entries if exceeding MAX_ENTRIES per file.
        """
        async with self._global_lock:
            # Save global learning
            await self._save_file(self.global_learning_file, self.global_learning_data, "global")
            
            # Save session learning
            await self._save_file(self.session_learning_file, self.session_learning_data, "session")
    
    async def _save_file(self, file_path: Path, data_dict: dict, scope: str):
        """Save learning data to a specific file"""
        try:
            # Ensure directory exists
            file_path.parent.mkdir(parents=True, exist_ok=True)
            
            # Convert defaultdict to regular dict for JSON serialization
            data = {
                task_type: {
                    error_type: dict(strategies)
                    for error_type, strategies in errors.items()
                }
                for task_type, errors in data_dict.items()
            }
            
            # Rotate old entries if exceeding limit
            data = self._rotate_old_entries(data)
            
            # Write atomically: write to temp file, then rename
            temp_file = file_path.with_suffix('.json.tmp')
            
            with open(temp_file, "w") as f:
                json.dump(data, f, indent=2)
            
            # Atomic rename
            temp_file.replace(file_path)
            
            logger.debug(f"Saved {scope} strategy learning data to {file_path}")
            
        except OSError as e:
            # Disk full or permission error
            logger.error(f"Failed to save {scope} learning data (disk error): {e}")
            logger.warning(f"Continuing without saving {scope} learning data")
            
        except Exception as e:
            logger.error(f"Failed to save {scope} learning data: {e}")
            logger.warning(f"Continuing without saving {scope} learning data")
    
    def _rotate_old_entries(self, data: dict) -> dict:
        """Rotate old entries if exceeding MAX_ENTRIES
        
        Keeps the most recently used strategies.
        """
        # Count total entries
        total_entries = sum(
            len(strategies)
            for errors in data.values()
            for strategies in errors.values()
        )
        
        if total_entries <= self.MAX_ENTRIES:
            return data
        
        logger.info(f"Learning data has {total_entries} entries, rotating to {self.MAX_ENTRIES}")
        
        # Collect all entries with timestamps
        entries = []
        for task_type, errors in data.items():
            for error_type, strategies in errors.items():
                for strategy, stats in strategies.items():
                    entries.append({
                        "task_type": task_type,
                        "error_type": error_type,
                        "strategy": strategy,
                        "stats": stats,
                        "last_used": stats.get("last_used", 0)
                    })
        
        # Sort by last_used (most recent first)
        entries.sort(key=lambda x: x["last_used"], reverse=True)
        
        # Keep only MAX_ENTRIES
        entries = entries[:self.MAX_ENTRIES]
        
        # Rebuild data structure
        new_data = {}
        for entry in entries:
            task_type = entry["task_type"]
            error_type = entry["error_type"]
            strategy = entry["strategy"]
            
            if task_type not in new_data:
                new_data[task_type] = {}
            if error_type not in new_data[task_type]:
                new_data[task_type][error_type] = {}
            
            new_data[task_type][error_type][strategy] = entry["stats"]
        
        logger.info(f"Rotated learning data to {len(entries)} entries")
        return new_data
    
    def get_learning_summary(self) -> dict:
        """Get summary of both global and session learning data"""
        summary = {"global": {}, "session": {}}
        
        # Global summary
        for task_type, errors in self.global_learning_data.items():
            summary["global"][task_type] = {}
            for error_type, strategies in errors.items():
                summary["global"][task_type][error_type] = {}
                for strategy, stats in strategies.items():
                    total = stats["success"] + stats["failure"]
                    if total > 0:
                        success_rate = stats["success"] / total
                        summary["global"][task_type][error_type][strategy] = {
                            "success_rate": f"{success_rate:.1%}",
                            "total_attempts": total
                        }
        
        # Session summary
        for task_type, errors in self.session_learning_data.items():
            summary["session"][task_type] = {}
            for error_type, strategies in errors.items():
                summary["session"][task_type][error_type] = {}
                for strategy, stats in strategies.items():
                    total = stats["success"] + stats["failure"]
                    if total > 0:
                        success_rate = stats["success"] / total
                        summary["session"][task_type][error_type][strategy] = {
                            "success_rate": f"{success_rate:.1%}",
                            "total_attempts": total
                        }
        
        return summary
    
    @staticmethod
    def classify_task_type(task: dict) -> str:
        """Classify task type based on title and description"""
        title = task.get("title", "").lower()
        desc = task.get("description", "").lower()
        combined = title + " " + desc
        
        # Check for common task types
        if any(kw in combined for kw in ["install", "setup", "dependency", "npm", "pip"]):
            return "install"
        elif any(kw in combined for kw in ["api", "endpoint", "route", "request"]):
            return "api_integration"
        elif any(kw in combined for kw in ["database", "sql", "query", "schema"]):
            return "database"
        elif any(kw in combined for kw in ["test", "unit test", "integration test"]):
            return "testing"
        elif any(kw in combined for kw in ["ui", "frontend", "component", "react", "vue"]):
            return "frontend"
        elif any(kw in combined for kw in ["create", "new file", "implement"]):
            return "file_creation"
        elif any(kw in combined for kw in ["fix", "bug", "error", "debug"]):
            return "bug_fix"
        elif any(kw in combined for kw in ["refactor", "optimize", "improve"]):
            return "refactoring"
        else:
            return "general"
    
    @staticmethod
    def classify_error_type(error: str) -> str:
        """Classify error type based on error message"""
        error_lower = error.lower()
        
        # Check for common error types
        if "syntaxerror" in error_lower or "syntax error" in error_lower:
            return "syntax_error"
        elif "importerror" in error_lower or "modulenotfounderror" in error_lower or "import" in error_lower:
            return "import_error"
        elif "timeout" in error_lower or "timed out" in error_lower:
            return "timeout"
        elif "permission" in error_lower or "access denied" in error_lower:
            return "permission_error"
        elif "not found" in error_lower or "does not exist" in error_lower:
            return "not_found"
        elif "typeerror" in error_lower or "type error" in error_lower:
            return "type_error"
        elif "valueerror" in error_lower or "value error" in error_lower:
            return "value_error"
        elif "attributeerror" in error_lower or "attribute error" in error_lower:
            return "attribute_error"
        elif "nameerror" in error_lower or "name error" in error_lower:
            return "name_error"
        elif "indentationerror" in error_lower or "indentation" in error_lower:
            return "indentation_error"
        elif "failed" in error_lower or "error" in error_lower:
            return "general_error"
        else:
            return "unknown"
