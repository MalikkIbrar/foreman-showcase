# Skill: Error Handling Patterns

## When to use
When writing any function that can fail — file I/O, network calls, DB queries, parsing.

## FastAPI error pattern
```python
from fastapi import HTTPException

@router.get("/{item_id}")
def get_item(item_id: int):
    item = db.get_item(item_id)
    if item is None:
        raise HTTPException(status_code=404, detail=f"Item {item_id} not found")
    return item

@router.post("/")
def create_item(item: ItemCreate):
    try:
        return db.create_item(item.name)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
```

## File I/O pattern
```python
from pathlib import Path

def read_file(path: str) -> str:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"File not found: {path}")
    try:
        return p.read_text(encoding="utf-8")
    except PermissionError as e:
        raise PermissionError(f"Cannot read {path}: {e}") from e
```

## CLI error pattern
```python
import sys

def validate_args(args) -> None:
    if args.length < 1:
        print(f"Error: length must be >= 1, got {args.length}", file=sys.stderr)
        sys.exit(1)
```

## Critical rules
- NEVER use bare `except:` — always catch specific exceptions
- NEVER swallow exceptions silently — always log or re-raise
- NEVER return None to signal error — raise an exception or return a typed result
- Use `from e` when re-raising to preserve traceback chain
- FastAPI: use HTTPException with appropriate status codes (404, 400, 422, 500)
- CLI: print errors to stderr, exit with non-zero code
