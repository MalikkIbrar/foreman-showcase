# Skill: FastAPI Project Structure

## When to use
When building a FastAPI application with multiple routers.

## File layout
```
project/
├── main.py          # App entry point — creates FastAPI(), includes all routers
├── database.py      # DB connection, get_db() dependency, create_tables()
├── models.py        # Pydantic request/response models (no SQLAlchemy unless specified)
├── routers/
│   └── items.py     # APIRouter with prefix="/items"
└── requirements.txt # fastapi, uvicorn[standard], pydantic
```

## main.py pattern
```python
from fastapi import FastAPI
from routers import items  # import each router module

app = FastAPI()
app.include_router(items.router)

@app.on_event("startup")
async def startup():
    from database import create_tables
    create_tables()
```

## Router pattern
```python
from fastapi import APIRouter, HTTPException
router = APIRouter(prefix="/items", tags=["items"])

@router.get("/")
def list_items(): ...

@router.post("/")
def create_item(item: ItemCreate): ...
```

## Critical rules
- NEVER use SQLAlchemy unless spec explicitly requires it — use sqlite3 directly
- main.py must be at project ROOT, not inside a subdirectory
- Each router file must define `router = APIRouter(...)` at module level
- database.py must export `get_connection()` and `create_tables()`
- requirements.txt must NOT include stdlib modules (sqlite3, os, json, etc.)
