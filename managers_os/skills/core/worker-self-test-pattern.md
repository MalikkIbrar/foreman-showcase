# Skill: Worker Self-Test Pattern

## When to use
When a coder worker needs to verify their own code works before submitting.

## Pattern: py_compile + functional test
```bash
# Step 1: syntax check
python3 -m py_compile myfile.py && echo "Syntax OK"

# Step 2: import check (for library modules)
python3 -c "import mymodule; print('Import OK')"

# Step 3: functional test (for CLI tools)
python3 main.py --help
python3 main.py --length 8

# Step 4: pytest (if test file exists)
python3 -m pytest test_main.py -v --tb=short
```

## Pattern: FastAPI startup check
```bash
# Verify syntax of all files
python3 -m py_compile main.py database.py models.py

# Verify imports work
python3 -c "from main import app; print('App import OK')"

# DO NOT run uvicorn — port may be in use
# The Reviewer will handle execution testing
```

## Pattern: verify file was written correctly
```bash
# After writing a file, always verify:
python3 -m py_compile path/to/file.py && echo "OK"

# For non-Python files, just check they exist:
test -f requirements.txt && echo "requirements.txt exists"
```

## Critical rules
- ALWAYS run py_compile after writing any Python file
- NEVER run uvicorn, gunicorn, or any server — port is in use
- NEVER run `python3 main.py` if it starts a server — use py_compile only
- For CLI tools: run with `--help` to verify argparse works
- If py_compile fails: read the error, fix the specific line, re-compile
- If import fails: check for circular imports, missing __init__.py, wrong relative paths
