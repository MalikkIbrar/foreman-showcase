# Skill: SQLite3 Patterns

## When to use
When the spec says "use SQLite" or "use sqlite3" or does NOT mention SQLAlchemy.

## Connection pattern (thread-safe)
```python
import sqlite3
from pathlib import Path

DB_PATH = Path(__file__).parent / "data.db"

def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row  # enables dict-like access
    return conn

def create_tables():
    with get_connection() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.commit()
```

## CRUD pattern
```python
def create_item(name: str) -> dict:
    with get_connection() as conn:
        cursor = conn.execute("INSERT INTO items (name) VALUES (?)", (name,))
        conn.commit()
        return {"id": cursor.lastrowid, "name": name}

def get_item(item_id: int) -> dict | None:
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
        return dict(row) if row else None

def list_items() -> list[dict]:
    with get_connection() as conn:
        rows = conn.execute("SELECT * FROM items").fetchall()
        return [dict(r) for r in rows]

def delete_item(item_id: int) -> bool:
    with get_connection() as conn:
        cursor = conn.execute("DELETE FROM items WHERE id = ?", (item_id,))
        conn.commit()
        return cursor.rowcount > 0
```

## Critical rules
- NEVER import sqlalchemy — use sqlite3 directly
- Always use parameterized queries (?) — never f-strings in SQL
- Use `with get_connection() as conn:` for auto-commit/rollback
- DB file path must be relative to the module, not hardcoded absolute path
- `conn.row_factory = sqlite3.Row` enables `dict(row)` conversion
