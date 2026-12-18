import re
import ast
import logging
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)


@dataclass
class SanitizationResult:
    """Result of output sanitization"""
    passed: bool
    issues: list[dict]
    blocked: bool
    summary: str


class OutputSanitizer:
    """Sanitizes worker output before Brain evaluation"""
    
    BLOCKED_PACKAGES = {
        "reqests", "requets", "request", "pyyaml2", "yaml2", 
        "urllib4", "colourama", "python3-dateutil", "jeIlyfish"
    }
    
    BLOCK_PATTERNS = [
        (r"os\.system\s*\(", "BLOCK", "os.system() forbidden"),
        (r"\beval\s*\(", "BLOCK", "eval() forbidden"),
        (r"\bexec\s*\(", "BLOCK", "exec() forbidden"),
        (r"__import__\s*\(", "BLOCK", "dynamic __import__() forbidden"),
        (r'["\']-----BEGIN .* PRIVATE KEY', "BLOCK", "Private key in code"),
        # Only block hardcoded credentials that look real — exclude obvious test/placeholder values
        # Test values like "testpassword123", "password123", "test_token", "fake_secret" are fine
        (r"(?:password|secret|api_key|apikey)\s*=\s*[\"'](?!test|fake|dummy|example|placeholder|sample|mock|your_|<|{)[^\"']{16,}[\"']", "BLOCK", "Hardcoded credential"),
        (r'["\'][A-Za-z0-9+/]{40,}[=]{0,2}["\']', "WARN", "Possible hardcoded secret (base64)"),
        (r"curl\s+https?://", "WARN", "Shell network call"),
        (r"wget\s+https?://", "WARN", "Shell network call"),
    ]
    
    # File patterns that get reduced-sensitivity scanning
    TEST_FILE_PATTERNS = re.compile(
        r"(^test_|_test\.py$|^final_test\.py$|_spec\.py$|^conftest\.py$)",
        re.IGNORECASE,
    )

    # In reduced mode, only these patterns are real enough to block:
    # 1. Real AWS access keys (AKIA...)
    # 2. PEM private key blocks
    # Long base64 strings in test files are downgraded to WARN (test data is expected)
    REDUCED_BLOCK_PATTERNS = [
        (r'["\']AKIA[0-9A-Z]{16}["\']', "BLOCK", "Real AWS access key"),
        (r'["\']-----BEGIN .* PRIVATE KEY', "BLOCK", "Private key in code"),
        (r'["\'][A-Za-z0-9+/]{40,}[=]{0,2}["\']', "WARN", "Possible hardcoded secret (base64, high entropy) — test file, warning only"),
    ]

    def _is_test_file(self, file_path: str) -> bool:
        """Return True if this file should use reduced-sensitivity scanning."""
        name = Path(file_path).name
        return bool(self.TEST_FILE_PATTERNS.search(name))

    def _is_placeholder_value(self, value: str) -> bool:
        """Return True if the matched value looks like a dummy/placeholder, not a real secret."""
        placeholder_hints = (
            "test", "fake", "dummy", "example", "placeholder", "sample",
            "mock", "your_", "your-", "<", "{", "xxx", "changeme",
            "password123", "secret123", "api_key_here", "insert_", "replace_",
        )
        lower = value.lower()
        return any(hint in lower for hint in placeholder_hints)

    def _is_test_content(self, content: str) -> bool:
        """M-4.1: Return True if file content looks like a test file (content-based detection)."""
        return "import unittest" in content or "def test_" in content or "import pytest" in content

    def sanitize(self, file_path: str, content: str, language: str = "auto") -> SanitizationResult:
        """Sanitize file content"""
        if language == "auto":
            language = self._detect_language(file_path)

        issues = []
        blocked = False

        # M-4.1: content-based test-mode detection in addition to filename-based
        reduced_mode = self._is_test_file(file_path) or self._is_test_content(content)

        if reduced_mode:
            logger.debug(f"[sanitizer] Reduced-sensitivity mode for test file: {file_path}")

        # Pattern scanning
        pattern_issues = self._scan_patterns(content, reduced_mode=reduced_mode)
        issues.extend(pattern_issues)
        if any(issue["severity"] == "BLOCK" for issue in pattern_issues):
            blocked = True
        
        # Language-specific analysis
        if language == "python":
            ast_issues = self._analyze_python_ast(content)
            issues.extend(ast_issues)
            if any(issue["severity"] == "BLOCK" for issue in ast_issues):
                blocked = True
            
            # Bandit analysis (optional)
            bandit_issues = self._run_bandit(file_path, content)
            issues.extend(bandit_issues)
            if any(issue["severity"] == "BLOCK" for issue in bandit_issues):
                blocked = True
        
        elif language in ["javascript", "typescript"]:
            js_issues = self._analyze_js_imports(content)
            issues.extend(js_issues)
            if any(issue["severity"] == "BLOCK" for issue in js_issues):
                blocked = True
        
        # Generate summary
        if blocked:
            summary = f"BLOCKED: {len([i for i in issues if i['severity'] == 'BLOCK'])} blocking issues found"
        elif issues:
            summary = f"WARNED: {len(issues)} warnings found"
        else:
            summary = "PASSED: No issues found"
        
        return SanitizationResult(
            passed=not blocked,
            issues=issues,
            blocked=blocked,
            summary=summary
        )
    
    def _scan_patterns(self, content: str, reduced_mode: bool = False) -> list[dict]:
        """Scan content for dangerous patterns"""
        issues = []
        lines = content.split("\n")

        patterns = self.REDUCED_BLOCK_PATTERNS if reduced_mode else self.BLOCK_PATTERNS

        for pattern, severity, description in patterns:
            for line_num, line in enumerate(lines, 1):
                if re.search(pattern, line, re.IGNORECASE):
                    # In reduced mode, skip if the matched value looks like a placeholder
                    if reduced_mode:
                        match = re.search(pattern, line, re.IGNORECASE)
                        if match and self._is_placeholder_value(match.group(0)):
                            continue
                    issues.append({
                        "severity": severity,
                        "rule": "pattern_match",
                        "line": line_num,
                        "description": description,
                        "content": line.strip()[:100]
                    })

        return issues
    
    def _analyze_python_ast(self, content: str) -> list[dict]:
        """Analyze Python AST for dangerous constructs"""
        issues = []
        
        try:
            tree = ast.parse(content)
        except SyntaxError as e:
            return [{
                "severity": "BLOCK",
                "rule": "syntax_error",
                "line": e.lineno or 0,
                "description": f"Python syntax error: {e.msg}"
            }]
        
        # Check imports
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name in self.BLOCKED_PACKAGES:
                        issues.append({
                            "severity": "BLOCK",
                            "rule": "blocked_package",
                            "line": node.lineno,
                            "description": f"Typo-squatted package: {alias.name}"
                        })
            
            elif isinstance(node, ast.ImportFrom):
                if node.module in self.BLOCKED_PACKAGES:
                    issues.append({
                        "severity": "BLOCK",
                        "rule": "blocked_package",
                        "line": node.lineno,
                        "description": f"Typo-squatted package: {node.module}"
                    })
            
            # Check subprocess with shell=True
            elif isinstance(node, ast.Call):
                if isinstance(node.func, ast.Attribute):
                    if (isinstance(node.func.value, ast.Name) and 
                        node.func.value.id == "subprocess" and
                        node.func.attr in ["call", "run", "Popen"]):
                        # Check for shell=True
                        for keyword in node.keywords:
                            if keyword.arg == "shell" and isinstance(keyword.value, ast.Constant):
                                if keyword.value.value is True:
                                    issues.append({
                                        "severity": "WARN",
                                        "rule": "subprocess_shell",
                                        "line": node.lineno,
                                        "description": "subprocess with shell=True is dangerous"
                                    })
        
        return issues
    
    def _run_bandit(self, file_path: str, content: str) -> list[dict]:
        """Run bandit security scanner"""
        issues = []
        
        try:
            # Check if bandit is installed
            result = subprocess.run(
                ["bandit", "--version"],
                capture_output=True,
                timeout=5
            )
            if result.returncode != 0:
                logger.debug("Bandit not installed, skipping")
                return issues
        except (subprocess.TimeoutExpired, FileNotFoundError):
            logger.debug("Bandit not available, skipping")
            return issues
        
        # Write content to temp file and run bandit
        try:
            import tempfile
            with tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False) as f:
                f.write(content)
                temp_path = f.name
            
            result = subprocess.run(
                ["bandit", "-f", "json", temp_path],
                capture_output=True,
                timeout=10,
                text=True
            )
            
            # Parse bandit output
            import json
            if result.stdout:
                bandit_data = json.loads(result.stdout)
                for finding in bandit_data.get("results", []):
                    severity = "BLOCK" if finding.get("issue_severity") == "HIGH" else "WARN"
                    issues.append({
                        "severity": severity,
                        "rule": f"bandit_{finding.get('test_id')}",
                        "line": finding.get("line_number", 0),
                        "description": finding.get("issue_text", "Security issue")
                    })
            
            # Clean up temp file
            Path(temp_path).unlink(missing_ok=True)
        
        except Exception as e:
            logger.warning(f"Bandit execution failed: {e}")
        
        return issues
    
    def _analyze_js_imports(self, content: str) -> list[dict]:
        """Analyze JavaScript/TypeScript imports"""
        issues = []
        lines = content.split("\n")
        
        # Simple regex-based import detection
        import_pattern = r"(?:import|require)\s*\(?['\"]([^'\"]+)['\"]"
        
        for line_num, line in enumerate(lines, 1):
            matches = re.findall(import_pattern, line)
            for package in matches:
                # Extract package name (before first /)
                pkg_name = package.split("/")[0]
                if pkg_name in self.BLOCKED_PACKAGES:
                    issues.append({
                        "severity": "BLOCK",
                        "rule": "blocked_package",
                        "line": line_num,
                        "description": f"Typo-squatted package: {pkg_name}"
                    })
        
        return issues
    
    def _detect_language(self, file_path: str) -> str:
        """Detect language from file extension"""
        suffix = Path(file_path).suffix.lower()
        
        if suffix == ".py":
            return "python"
        elif suffix in [".js", ".jsx", ".mjs"]:
            return "javascript"
        elif suffix in [".ts", ".tsx"]:
            return "typescript"
        else:
            return "unknown"
