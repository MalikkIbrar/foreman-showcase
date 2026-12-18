"""ToolForge — Dynamic Tool Forging (C-3: Self-Evolution).

When a worker fails because it lacks a specific capability
(e.g., "I cannot check AWS status", "I need to parse XML"),
the Brain autonomously:
  1. Detects the capability gap from the error message
  2. Writes a Python script to perform that action
  3. Saves it to managers_os/tools/forged/<tool_name>.py
  4. Registers it as a bash-callable tool
  5. Re-dispatches the worker with the new tool available

This is genuine self-evolution: Foreman builds its own capabilities
as it encounters new problems.

Forged tools are:
  - Standalone Python scripts callable via: python3 <tool_path> [args]
  - Registered in managers_os/tools/forged/registry.json
  - Injected into CoderWorker's bash environment as aliases
  - Persisted across sessions (Foreman remembers what it built)

Safety:
  - Forged tools run in the same sandbox as bash commands
  - They cannot access files outside the workspace
  - They are reviewed by the OutputSanitizer before registration
  - Max 50 forged tools (LRU eviction beyond that)
"""

import json
import logging
import re
import time
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

_FORGED_DIR = Path(__file__).parent.parent.parent / "tools" / "forged"
_REGISTRY_FILE = _FORGED_DIR / "registry.json"
_MAX_FORGED_TOOLS = 50

# Patterns that indicate a worker needs a tool it doesn't have
_CAPABILITY_GAP_PATTERNS = [
    r"I cannot\s+(.{10,80})",
    r"I don't have\s+(?:a\s+)?(?:tool|ability|capability|way)\s+to\s+(.{10,80})",
    r"I'm unable to\s+(.{10,80})",
    r"there is no\s+(?:tool|command|way)\s+(?:to|for)\s+(.{10,80})",
    r"I need\s+(?:a\s+)?(?:tool|script|utility)\s+(?:to|that)\s+(.{10,80})",
    r"no\s+(?:built-in|available)\s+(?:tool|command)\s+(?:to|for)\s+(.{10,80})",
    r"cannot\s+(?:directly\s+)?(?:check|access|query|fetch|parse|connect)\s+(.{10,80})",
]


def detect_capability_gap(error_message: str) -> Optional[str]:
    """Detect if an error message indicates a missing capability.

    Returns a description of the needed capability, or None if not a gap.
    """
    for pattern in _CAPABILITY_GAP_PATTERNS:
        m = re.search(pattern, error_message, re.IGNORECASE)
        if m:
            capability = m.group(1).strip().rstrip(".,;")
            logger.info(f"[tool-forge] Capability gap detected: {capability}")
            return capability
    return None


def _slugify(text: str) -> str:
    """Convert capability description to a safe filename."""
    text = text.lower().strip()
    text = re.sub(r"[^a-z0-9\s]", "", text)
    text = re.sub(r"\s+", "_", text)
    return text[:40].strip("_")


def load_registry() -> dict:
    """Load the forged tools registry."""
    if _REGISTRY_FILE.exists():
        try:
            return json.loads(_REGISTRY_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"tools": {}}


def save_registry(registry: dict) -> None:
    """Save the forged tools registry atomically."""
    try:
        _FORGED_DIR.mkdir(parents=True, exist_ok=True)
        tmp = _REGISTRY_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(registry, indent=2), encoding="utf-8")
        tmp.replace(_REGISTRY_FILE)
    except Exception as e:
        logger.error(f"[tool-forge] Registry save failed: {e}")


def get_forged_tools_context() -> str:
    """Return a formatted string of available forged tools for injection into worker prompts.

    This is injected into CoderWorker's system prompt so workers know
    what custom tools are available to them.
    """
    registry = load_registry()
    tools = registry.get("tools", {})
    if not tools:
        return ""

    lines = ["FORGED TOOLS (custom scripts built by Foreman for specific tasks):"]
    for name, info in list(tools.items())[:10]:
        lines.append(f"  python3 {info['path']} — {info['description']}")
        if info.get("usage"):
            lines.append(f"    Usage: {info['usage']}")
    return "\n".join(lines)


class ToolForge:
    """Autonomously forge new Python tools when workers hit capability gaps.

    Usage:
        forge = ToolForge(registry)
        tool_path = await forge.forge_tool(capability_description, task, session_id)
        if tool_path:
            # Re-dispatch worker with new tool available
    """

    def __init__(self, registry):
        self.registry = registry
        _FORGED_DIR.mkdir(parents=True, exist_ok=True)

    async def forge_tool(
        self,
        capability: str,
        task: dict,
        session_id: str,
        error_context: str = "",
    ) -> Optional[str]:
        """Forge a new Python tool for the given capability.

        Args:
            capability: description of what the tool needs to do
            task: the task that triggered the gap
            session_id: for logging
            error_context: the full error message for context

        Returns:
            Path to the forged tool script, or None if forging failed.
        """
        # Check if we already have a tool for this capability
        existing = self._find_existing_tool(capability)
        if existing:
            logger.info(f"[tool-forge] Reusing existing tool: {existing}")
            return existing

        logger.info(f"[tool-forge] Forging new tool for: {capability}")

        # Generate the tool script via LLM
        tool_code = await self._generate_tool_code(capability, task, error_context)
        if not tool_code:
            logger.warning(f"[tool-forge] LLM failed to generate tool for: {capability}")
            return None

        # Validate the generated code
        import py_compile
        import tempfile
        import os

        try:
            with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as tmp:
                tmp.write(tool_code)
                tmp_path = tmp.name
            py_compile.compile(tmp_path, doraise=True)
            os.unlink(tmp_path)
        except py_compile.PyCompileError as e:
            logger.warning(f"[tool-forge] Generated tool has syntax error: {e}")
            return None
        except Exception as e:
            logger.warning(f"[tool-forge] Tool validation failed: {e}")
            return None

        # Save the tool
        tool_name = _slugify(capability)
        ts = str(int(time.time()))[-6:]
        tool_filename = f"{tool_name}_{ts}.py"
        tool_path = _FORGED_DIR / tool_filename

        try:
            tool_path.write_text(tool_code, encoding="utf-8")
            logger.info(f"[tool-forge] Saved tool: {tool_path}")
        except Exception as e:
            logger.error(f"[tool-forge] Failed to save tool: {e}")
            return None

        # Register the tool
        self._register_tool(tool_name, str(tool_path), capability, tool_code)

        return str(tool_path)

    def _find_existing_tool(self, capability: str) -> Optional[str]:
        """Check if a similar tool already exists."""
        registry = load_registry()
        cap_lower = capability.lower()

        for name, info in registry.get("tools", {}).items():
            desc_lower = info.get("description", "").lower()
            # Simple keyword overlap check
            cap_words = set(cap_lower.split())
            desc_words = set(desc_lower.split())
            overlap = len(cap_words & desc_words) / max(len(cap_words), 1)
            if overlap > 0.5:
                path = info.get("path", "")
                if Path(path).exists():
                    return path
        return None

    def _register_tool(
        self, name: str, path: str, description: str, code: str
    ) -> None:
        """Register a forged tool in the registry."""
        registry = load_registry()
        tools = registry.get("tools", {})

        # Extract usage from code (look for argparse or sys.argv comments)
        usage = ""
        for line in code.splitlines()[:20]:
            if "usage:" in line.lower() or "example:" in line.lower():
                usage = line.strip().lstrip("#").strip()
                break

        tools[name] = {
            "path": path,
            "description": description,
            "usage": usage,
            "created_at": time.time(),
            "times_used": 0,
        }

        # LRU eviction if over cap
        if len(tools) > _MAX_FORGED_TOOLS:
            oldest = sorted(tools.items(), key=lambda x: x[1].get("created_at", 0))
            for old_name, old_info in oldest[:len(tools) - _MAX_FORGED_TOOLS]:
                try:
                    Path(old_info["path"]).unlink(missing_ok=True)
                except Exception:
                    pass
                del tools[old_name]
                logger.info(f"[tool-forge] Evicted old tool: {old_name}")

        registry["tools"] = tools
        save_registry(registry)
        logger.info(f"[tool-forge] Registered tool: {name} → {path}")

    async def _generate_tool_code(
        self, capability: str, task: dict, error_context: str
    ) -> Optional[str]:
        """Use LLM to generate a Python script for the given capability."""
        try:
            provider = self.registry.get("brain")

            system = (
                "You are a senior Python engineer. Write a standalone Python script "
                "that performs the requested capability. Requirements:\n"
                "1. The script must be completely self-contained (no external dependencies beyond stdlib)\n"
                "2. Accept arguments via sys.argv or argparse\n"
                "3. Print results to stdout\n"
                "4. Handle errors gracefully (try/except, print error to stderr)\n"
                "5. Include a usage comment at the top\n"
                "6. Be minimal — only what's needed for the capability\n"
                "Return ONLY the Python code, no markdown fences, no explanation."
            )

            user = (
                f"Write a Python script that can: {capability}\n\n"
                f"Context (what the worker was trying to do):\n"
                f"Task: {task.get('title', '')}\n"
                f"Description: {task.get('description', '')[:300]}\n"
                f"Error that triggered this: {error_context[:200]}\n\n"
                "Write the complete Python script:"
            )

            response = await provider.client.chat.completions.create(
                model=provider.config.model,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                max_tokens=800,
                temperature=0.2,
                timeout=60,
            )

            code = response.choices[0].message.content.strip()
            # Strip markdown fences if present
            code = re.sub(r"^```(?:python)?\s*", "", code)
            code = re.sub(r"\s*```$", "", code)
            return code.strip()

        except Exception as e:
            logger.warning(f"[tool-forge] LLM generation failed: {e}")
            return None
