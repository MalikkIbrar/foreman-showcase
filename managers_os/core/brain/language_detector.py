"""LanguageDetector — detect target programming language from project description.

Used by Brain to route tasks to the right worker, inject the right skills,
and configure the right reviewer checks.
"""

import re
import logging

logger = logging.getLogger(__name__)

# Keyword → language tag mapping (ordered by specificity)
_RULES = [
    # Mobile
    (["flutter", "dart", "widget", "statefulwidget", "statelesswidget"], "mobile_flutter"),
    # Frontend
    (["react", "vue", "next.js", "nextjs", "svelte", "angular", "jsx", "tsx", "vite", "webpack"], "web_frontend"),
    # Backend frameworks
    (["django", "django rest", "drf", "django rest framework"], "django"),
    (["fastapi", "fast api"], "fastapi"),
    (["flask"], "flask"),
    (["express", "node.js", "nodejs", "koa", "hapi"], "node_backend"),
    # Systems languages
    (["rust", "cargo", "crate", "tokio", "actix"], "rust"),
    (["golang", "go lang", " go ", "goroutine", "gin framework"], "go"),
    (["c++", "cpp", "cmake", "makefile", "clang", "g++"], "cpp"),
    (["c#", "csharp", ".net", "asp.net", "dotnet", "blazor"], "dotnet"),
    # General Python
    (["python", "pip", "pypi", "virtualenv", "argparse", "click", "typer"], "python_backend"),
    # Default
]

_DEFAULT = "python_backend"


def detect_language(description: str) -> str:
    """Detect the target programming language from a project description.

    Returns a language tag string:
      python_backend, fastapi, django, flask, web_frontend, mobile_flutter,
      rust, go, cpp, dotnet, node_backend

    Defaults to python_backend if no keywords match.
    """
    text = description.lower()

    for keywords, tag in _RULES:
        if any(kw in text for kw in keywords):
            logger.info(f"[lang] Detected: {tag} (matched keywords in description)")
            return tag

    logger.info(f"[lang] No language detected — defaulting to {_DEFAULT}")
    return _DEFAULT


def get_reviewer_lint_tool(language: str) -> str:
    """Return the lint tool name for a given language tag."""
    return {
        "python_backend": "ruff",
        "fastapi": "ruff",
        "django": "ruff",
        "flask": "ruff",
        "web_frontend": "eslint",
        "node_backend": "eslint",
        "rust": "cargo check",
        "go": "go vet",
        "cpp": "cppcheck",
        "dotnet": "dotnet build",
        "mobile_flutter": "dart analyze",
    }.get(language, "ruff")
