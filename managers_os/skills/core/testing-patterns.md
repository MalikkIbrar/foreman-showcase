# Skill: Testing Patterns

## When to use
When writing test files for Python modules.

## pytest pattern (preferred)
```python
import pytest
from pathlib import Path
import sys

# Add project root to path for imports
sys.path.insert(0, str(Path(__file__).parent))

from main import generate_password  # import what you're testing

def test_basic():
    result = generate_password(length=12)
    assert len(result) == 12

def test_no_uppercase():
    result = generate_password(length=20, no_uppercase=True)
    assert not any(c.isupper() for c in result)

def test_validation_error():
    with pytest.raises(ValueError):
        generate_password(length=0)

@pytest.fixture
def sample_data():
    return {"name": "test", "value": 42}

def test_with_fixture(sample_data):
    assert sample_data["name"] == "test"
```

## unittest pattern (when spec requires it)
```python
import unittest
from main import MyClass

class TestMyClass(unittest.TestCase):
    def setUp(self):
        self.obj = MyClass()

    def test_method(self):
        result = self.obj.method()
        self.assertEqual(result, expected)

    def tearDown(self):
        pass

if __name__ == "__main__":
    unittest.main()
```

## Critical rules
- Test files MUST be named `test_*.py` or `*_test.py`
- NEVER use `input()` in test files
- ALWAYS add `sys.path.insert` if importing from parent directory
- Use `pytest.raises` for exception testing, not try/except
- Each test function must start with `test_`
- Tests must be deterministic — no random seeds, no time-dependent assertions
