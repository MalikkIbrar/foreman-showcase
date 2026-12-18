"""ASTAnalyzer — real code dependency graph using tree-sitter.

Why tree-sitter instead of Python's built-in ast module:
  1. Multi-language: supports Python, JS, TS, Rust, C/C++ with the same API
  2. Error-tolerant: parses files with syntax errors (returns partial tree)
  3. Precise: extracts exact call sites, not just "this file imports that file"

What gets extracted per file:
  - All function/method definitions with parameters
  - All class definitions with base classes
  - All import statements (what is imported from where)
  - All function calls (which function calls which)
  - All class instantiations

These become LightRAG entities and edges:
  Entity: create_user (function, services/user_service.py)
  Edge: users_router.create_user CALLS create_user (direct dependency)

Fallback: if tree-sitter not installed or parse fails → return empty dict, log WARNING.
"""

import logging
import re
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# Language extension mapping
_LANG_MAP = {
    ".py": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
}


def _get_parser(language: str):
    """Get a tree-sitter parser for the given language. Returns None if unavailable."""
    try:
        from tree_sitter import Language, Parser
        if language == "python":
            import tree_sitter_python as ts_lang
        elif language in ("javascript",):
            import tree_sitter_javascript as ts_lang
        elif language in ("typescript",):
            import tree_sitter_typescript as ts_lang
            # typescript module has .language_typescript() not .language()
            if hasattr(ts_lang, 'language_typescript'):
                return Parser(Language(ts_lang.language_typescript()))
        else:
            return None
        return Parser(Language(ts_lang.language()))
    except (ImportError, Exception) as e:
        logger.debug(f"[ast] Parser unavailable for {language}: {e}")
        return None


def _extract_python_ast(source: bytes, file_path: str) -> dict:
    """Extract entities and relationships from Python source using tree-sitter."""
    parser = _get_parser("python")
    if parser is None:
        return _extract_python_regex(source.decode("utf-8", errors="replace"), file_path)

    try:
        tree = parser.parse(source)
        root = tree.root_node

        functions = []
        classes = []
        imports = []
        calls = []

        def walk(node, class_name=None):
            if node.type == "function_definition":
                name_node = node.child_by_field_name("name")
                params_node = node.child_by_field_name("parameters")
                if name_node:
                    fname = name_node.text.decode("utf-8", errors="replace")
                    params = params_node.text.decode("utf-8", errors="replace") if params_node else "()"
                    functions.append({
                        "name": fname,
                        "params": params,
                        "class": class_name,
                        "file": file_path,
                    })
                for child in node.children:
                    walk(child, class_name)

            elif node.type == "class_definition":
                name_node = node.child_by_field_name("name")
                if name_node:
                    cname = name_node.text.decode("utf-8", errors="replace")
                    # Extract base classes
                    bases = []
                    args_node = node.child_by_field_name("superclasses")
                    if args_node:
                        bases = [c.text.decode("utf-8", errors="replace")
                                 for c in args_node.children
                                 if c.type not in ("(", ")", ",")]
                    classes.append({"name": cname, "bases": bases, "file": file_path})
                    for child in node.children:
                        walk(child, cname)

            elif node.type == "import_statement":
                for child in node.children:
                    if child.type == "dotted_name":
                        imports.append({"module": child.text.decode("utf-8", errors="replace"), "names": [], "file": file_path})

            elif node.type == "import_from_statement":
                module_node = node.child_by_field_name("module_name")
                module = module_node.text.decode("utf-8", errors="replace") if module_node else ""
                names = [c.text.decode("utf-8", errors="replace")
                         for c in node.children
                         if c.type == "dotted_name" and c != module_node]
                imports.append({"module": module, "names": names, "file": file_path})

            elif node.type == "call":
                func_node = node.child_by_field_name("function")
                if func_node:
                    call_text = func_node.text.decode("utf-8", errors="replace")
                    calls.append({"callee": call_text, "caller_file": file_path, "caller_class": class_name})

            else:
                for child in node.children:
                    walk(child, class_name)

        walk(root)
        return {
            "functions": functions,
            "classes": classes,
            "imports": imports,
            "calls": calls[:100],  # cap to avoid huge graphs
            "file": file_path,
        }

    except Exception as e:
        logger.warning(f"[ast] tree-sitter parse failed for {file_path}: {e}")
        return _extract_python_regex(source.decode("utf-8", errors="replace"), file_path)


def _extract_python_regex(content: str, file_path: str) -> dict:
    """Regex fallback for Python when tree-sitter fails."""
    functions = []
    classes = []
    imports = []

    for m in re.finditer(r"^(?:async\s+)?def\s+(\w+)\s*(\([^)]*\))", content, re.MULTILINE):
        functions.append({"name": m.group(1), "params": m.group(2), "class": None, "file": file_path})

    for m in re.finditer(r"^class\s+(\w+)(?:\(([^)]*)\))?", content, re.MULTILINE):
        bases = [b.strip() for b in (m.group(2) or "").split(",") if b.strip()]
        classes.append({"name": m.group(1), "bases": bases, "file": file_path})

    for m in re.finditer(r"^(?:from\s+(\S+)\s+import\s+(.+)|import\s+(\S+))", content, re.MULTILINE):
        if m.group(1):
            names = [n.strip() for n in m.group(2).split(",")]
            imports.append({"module": m.group(1), "names": names, "file": file_path})
        else:
            imports.append({"module": m.group(3), "names": [], "file": file_path})

    return {"functions": functions, "classes": classes, "imports": imports, "calls": [], "file": file_path}


class ASTAnalyzer:
    """Extract code entities and relationships for LightRAG graph building.

    Usage:
        analyzer = ASTAnalyzer()
        result = analyzer.analyze_file("/path/to/routes.py")
        graph = analyzer.build_dependency_graph(["/path/to/routes.py", "/path/to/service.py"])
    """

    def analyze_file(self, file_path: str) -> dict:
        """Analyze a single file and return entities + relationships.

        Returns dict with: functions, classes, imports, calls, file
        Falls back to regex if tree-sitter unavailable or parse fails.
        """
        path = Path(file_path)
        if not path.exists():
            return {"functions": [], "classes": [], "imports": [], "calls": [], "file": file_path}

        suffix = path.suffix.lower()
        language = _LANG_MAP.get(suffix)

        if language is None:
            logger.debug(f"[ast] Unsupported file type: {suffix}")
            return {"functions": [], "classes": [], "imports": [], "calls": [], "file": file_path}

        try:
            source = path.read_bytes()
        except Exception as e:
            logger.warning(f"[ast] Could not read {file_path}: {e}")
            return {"functions": [], "classes": [], "imports": [], "calls": [], "file": file_path}

        if language == "python":
            return _extract_python_ast(source, file_path)
        else:
            # For JS/TS: use regex fallback (tree-sitter JS/TS may not be installed)
            content = source.decode("utf-8", errors="replace")
            return self._extract_js_regex(content, file_path)

    def _extract_js_regex(self, content: str, file_path: str) -> dict:
        """Regex-based extraction for JavaScript/TypeScript."""
        functions = []
        classes = []
        imports = []

        # Functions: function foo(), const foo = () =>, async function foo()
        for m in re.finditer(
            r"(?:export\s+)?(?:async\s+)?function\s+(\w+)\s*(\([^)]*\))|"
            r"(?:export\s+)?const\s+(\w+)\s*=\s*(?:async\s+)?\([^)]*\)\s*=>",
            content
        ):
            name = m.group(1) or m.group(3)
            if name:
                functions.append({"name": name, "params": m.group(2) or "()", "class": None, "file": file_path})

        # Classes
        for m in re.finditer(r"class\s+(\w+)(?:\s+extends\s+(\w+))?", content):
            bases = [m.group(2)] if m.group(2) else []
            classes.append({"name": m.group(1), "bases": bases, "file": file_path})

        # Imports
        for m in re.finditer(r"import\s+(?:\{([^}]+)\}|(\w+))\s+from\s+['\"]([^'\"]+)['\"]", content):
            names = [n.strip() for n in (m.group(1) or m.group(2) or "").split(",") if n.strip()]
            imports.append({"module": m.group(3), "names": names, "file": file_path})

        return {"functions": functions, "classes": classes, "imports": imports, "calls": [], "file": file_path}

    def build_dependency_graph(self, file_paths: list[str]) -> dict:
        """Build a cross-file dependency graph from multiple files.

        Returns:
            {
              "entities": [{"name": str, "type": "function"|"class", "file": str}],
              "edges": [{"from": str, "to": str, "relation": "calls"|"imports"|"inherits"}],
              "files_analyzed": int,
            }
        """
        all_results = {}
        for fp in file_paths:
            result = self.analyze_file(fp)
            all_results[fp] = result

        entities = []
        edges = []

        # Build entity index: name → file
        name_to_file: dict[str, str] = {}
        for fp, result in all_results.items():
            for fn in result.get("functions", []):
                entities.append({"name": fn["name"], "type": "function", "file": fp})
                name_to_file[fn["name"]] = fp
            for cls in result.get("classes", []):
                entities.append({"name": cls["name"], "type": "class", "file": fp})
                name_to_file[cls["name"]] = fp

        # Build edges from imports and calls
        for fp, result in all_results.items():
            for imp in result.get("imports", []):
                for name in imp.get("names", []):
                    if name in name_to_file and name_to_file[name] != fp:
                        edges.append({
                            "from": fp,
                            "to": name_to_file[name],
                            "relation": "imports",
                            "symbol": name,
                        })

            for call in result.get("calls", []):
                callee = call.get("callee", "").split(".")[-1]  # strip object prefix
                if callee in name_to_file and name_to_file[callee] != fp:
                    edges.append({
                        "from": fp,
                        "to": name_to_file[callee],
                        "relation": "calls",
                        "symbol": callee,
                    })

            for cls in result.get("classes", []):
                for base in cls.get("bases", []):
                    if base in name_to_file and name_to_file[base] != fp:
                        edges.append({
                            "from": fp,
                            "to": name_to_file[base],
                            "relation": "inherits",
                            "symbol": base,
                        })

        logger.info(
            f"[ast] Dependency graph: {len(entities)} entities, {len(edges)} edges "
            f"from {len(all_results)} files"
        )
        return {
            "entities": entities,
            "edges": edges,
            "files_analyzed": len(all_results),
        }

    def format_for_lightrag(self, graph: dict) -> str:
        """Format the dependency graph as text for LightRAG indexing.

        LightRAG extracts entities and relationships from text. We format the
        graph as structured sentences that LightRAG can parse into its knowledge graph.
        """
        lines = []
        for entity in graph.get("entities", [])[:200]:  # cap to avoid huge docs
            file_name = Path(entity["file"]).name
            lines.append(f"{entity['type']} {entity['name']} is defined in {file_name}.")

        for edge in graph.get("edges", [])[:300]:
            from_file = Path(edge["from"]).name
            to_file = Path(edge["to"]).name
            symbol = edge.get("symbol", "")
            relation = edge["relation"]
            lines.append(f"{from_file} {relation} {symbol} from {to_file}.")

        return "\n".join(lines)
