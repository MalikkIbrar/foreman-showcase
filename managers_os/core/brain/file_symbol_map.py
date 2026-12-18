"""FileSymbolMap — compact AST-based workspace summary.

Replaces the 76,000-character raw file dump used in self-healing with a
structured, token-efficient summary. Target: <200 chars per file,
<5,000 chars for a 20-file project.

Usage:
    fsm = FileSymbolMap(["/path/to/file1.py", "/path/to/file2.py"])
    summary = fsm.build()          # returns compact string
    summary_dict = fsm.build_dict()  # returns dict keyed by file path
"""

import ast
import re
import logging
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# Maximum methods to show per class before truncating
_MAX_METHODS_PER_CLASS = 20
# Maximum lines to show for pure-script files (no classes/functions)
_MAX_SCRIPT_LINES = 10

# ── Module-level mtime cache ──────────────────────────────────────────────────
# Key: file_path (str) → (mtime: float, summary: str)
# Why: FileSymbolMap is called at Level 3+ healing, potentially 3-5 times on the
# same unchanged files. Caching by mtime avoids repeated ast.parse() calls.
_FSM_CACHE: dict[str, tuple[float, str]] = {}


def _first_n_chars(text: Optional[str], n: int) -> str:
    """Return first n chars of text, stripped, or empty string."""
    if not text:
        return ""
    return text.strip()[:n]


def _extract_docstring(node: ast.AST) -> str:
    """Extract the docstring from a function/class/module node."""
    try:
        return ast.get_docstring(node) or ""
    except Exception:
        return ""


def _summarise_file_ast(path: Path, content: str) -> str:
    """Use ast.parse to build a compact summary of a Python file."""
    try:
        tree = ast.parse(content, filename=str(path))
    except SyntaxError:
        return _summarise_file_regex(path, content)

    lines: list[str] = []

    # Module docstring
    mod_doc = _first_n_chars(_extract_docstring(tree), 100)
    if mod_doc:
        lines.append(f'  doc: "{mod_doc}"')

    # Imports (condensed — just module names)
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.append(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.append(node.module.split(".")[0])
    if imported:
        unique_imports = sorted(set(imported))[:15]
        lines.append(f"  imports: {', '.join(unique_imports)}")

    # Module-level constants (NAME = value, value under 50 chars)
    for node in ast.iter_child_nodes(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id.isupper():
                    try:
                        val = ast.literal_eval(node.value)
                        val_str = repr(val)
                        if len(val_str) <= 50:
                            lines.append(f"  const {target.id} = {val_str}")
                    except Exception:
                        pass

    # Classes
    for node in ast.iter_child_nodes(tree):
        if isinstance(node, ast.ClassDef):
            doc = _first_n_chars(_extract_docstring(node), 80)
            class_line = f"  class {node.name}"
            if doc:
                class_line += f': "{doc}"'
            lines.append(class_line)

            # Methods
            methods = [
                n for n in ast.iter_child_nodes(node)
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
            ]
            shown = methods[:_MAX_METHODS_PER_CLASS]
            for m in shown:
                args = [a.arg for a in m.args.args if a.arg != "self"]
                sig = f"({', '.join(args)})" if args else "()"
                m_doc = _first_n_chars(_extract_docstring(m), 80)
                m_line = f"    def {m.name}{sig}"
                if m_doc:
                    m_line += f': "{m_doc}"'
                lines.append(m_line)
            if len(methods) > _MAX_METHODS_PER_CLASS:
                lines.append(f"    ...and {len(methods) - _MAX_METHODS_PER_CLASS} more methods")

    # Module-level functions (not inside classes)
    for node in ast.iter_child_nodes(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = [a.arg for a in node.args.args if a.arg != "self"]
            sig = f"({', '.join(args)})" if args else "()"
            doc = _first_n_chars(_extract_docstring(node), 80)
            fn_line = f"  def {node.name}{sig}"
            if doc:
                fn_line += f': "{doc}"'
            lines.append(fn_line)

    # If nothing was extracted (pure script), show first N lines
    if not lines:
        script_lines = content.splitlines()[:_MAX_SCRIPT_LINES]
        lines = [f"  {ln}" for ln in script_lines]
        if len(content.splitlines()) > _MAX_SCRIPT_LINES:
            lines.append(f"  ...({len(content.splitlines())} lines total)")

    return "\n".join(lines)


def _summarise_file_regex(path: Path, content: str) -> str:
    """Fallback: regex-based extraction when ast.parse fails (SyntaxError)."""
    lines: list[str] = []
    lines.append("  [SyntaxError — regex fallback]")
    for match in re.finditer(r"^(class|def|async def)\s+(\w+)", content, re.MULTILINE):
        lines.append(f"  {match.group(1)} {match.group(2)}")
    if not lines[1:]:
        # No classes/functions found — show first 5 lines
        for ln in content.splitlines()[:5]:
            lines.append(f"  {ln}")
    return "\n".join(lines)


def _summarise_init_py(content: str) -> str:
    """Special handling for __init__.py — just list imported names."""
    names: list[str] = []
    for match in re.finditer(
        r"^(?:from\s+\S+\s+import\s+(.+)|import\s+(.+))$",
        content,
        re.MULTILINE,
    ):
        raw = (match.group(1) or match.group(2) or "").strip()
        # Handle "from x import a, b, c" and "import x, y"
        for part in raw.split(","):
            name = part.strip().split(" as ")[0].strip()
            if name and name != "*":
                names.append(name)
    if names:
        return f"  exports: {', '.join(names[:20])}"
    return "  (empty __init__.py)"


class FileSymbolMap:
    """Build a compact, token-efficient summary of a set of Python files.

    For each file, uses ast to extract:
    - Module docstring (first 100 chars)
    - Class names + docstrings (first 80 chars)
    - Function/method signatures + docstrings (first 80 chars)
    - Module-level constants (if value under 50 chars)
    - Import statements (condensed to module names)

    Falls back to regex on SyntaxError.
    Handles binary, empty, and non-Python files gracefully.
    """

    def __init__(self, file_paths: list[str]):
        self.file_paths = file_paths

    def build_dict(self) -> dict[str, str]:
        """Return a dict mapping file path → compact summary string."""
        result: dict[str, str] = {}
        for fp in self.file_paths:
            path = Path(fp)
            result[fp] = self._summarise(path)
        return result

    def build(self) -> str:
        """Return a single compact string summary of all files."""
        parts: list[str] = []
        total_chars = 0
        for fp, summary in self.build_dict().items():
            name = Path(fp).name
            entry = f"[{name}]\n{summary}"
            parts.append(entry)
            total_chars += len(entry)
        combined = "\n\n".join(parts)
        logger.info(f"[FileSymbolMap] Built summary: {len(self.file_paths)} files, {total_chars} chars")
        return combined

    def _summarise(self, path: Path) -> str:
        """Summarise a single file, with mtime-based caching.

        Cache key: file path string. Cache value: (mtime, summary).
        If the file's mtime hasn't changed since last parse, return cached summary.
        This avoids repeated ast.parse() calls during multi-attempt self-healing.
        """
        if not path.exists():
            return "  (file not found)"

        # ── mtime cache check ─────────────────────────────────────────────────
        path_str = str(path)
        try:
            current_mtime = path.stat().st_mtime
            if path_str in _FSM_CACHE:
                cached_mtime, cached_summary = _FSM_CACHE[path_str]
                if cached_mtime == current_mtime:
                    logger.debug(f"[FSM-cache] HIT {path.name}")
                    return cached_summary
        except Exception:
            current_mtime = None

        # Handle binary files
        try:
            content = path.read_text(encoding="utf-8", errors="strict")
        except UnicodeDecodeError:
            try:
                content = path.read_text(encoding="latin-1", errors="replace")
            except Exception:
                return "  (binary file — skipped)"

        if not content.strip():
            return "  (empty file)"

        suffix = path.suffix.lower()

        # Non-Python files: just show first 5 lines
        if suffix != ".py":
            preview = "\n".join(
                f"  {ln}" for ln in content.splitlines()[:5]
            )
            if len(content.splitlines()) > 5:
                preview += f"\n  ...({len(content.splitlines())} lines)"
            result = preview
        elif path.name == "__init__.py":
            # Special case: __init__.py
            result = _summarise_init_py(content)
        else:
            result = _summarise_file_ast(path, content)

        # Store in cache
        if current_mtime is not None:
            _FSM_CACHE[path_str] = (current_mtime, result)

        return result


def build_symbol_map(file_paths: list[str]) -> str:
    """Convenience function: build and return compact summary string."""
    return FileSymbolMap(file_paths).build()


def get_recently_modified_files(workspace_code_path: str, n: int = 5) -> list[str]:
    """Return the N most recently modified Python files in the workspace."""
    code_path = Path(workspace_code_path)
    if not code_path.exists():
        return []
    try:
        py_files = [
            f for f in code_path.rglob("*.py")
            if f.is_file() and not f.name.startswith(".")
        ]
        py_files.sort(key=lambda f: f.stat().st_mtime, reverse=True)
        return [str(f) for f in py_files[:n]]
    except Exception as e:
        logger.warning(f"[FileSymbolMap] Could not list workspace files: {e}")
        return []
