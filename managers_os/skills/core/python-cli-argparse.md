# Skill: Python CLI with argparse

## When to use
When building a command-line tool with flags and subcommands.

## Basic pattern (flags)
```python
import argparse
import sys

def main():
    parser = argparse.ArgumentParser(description="Tool description")
    parser.add_argument("--length", type=int, default=12, help="Output length")
    parser.add_argument("--no-uppercase", action="store_true", help="Exclude uppercase")
    parser.add_argument("--no-lowercase", action="store_true", help="Exclude lowercase")
    parser.add_argument("--no-numbers", action="store_true", help="Exclude numbers")
    parser.add_argument("--no-symbols", action="store_true", help="Exclude symbols")
    args = parser.parse_args()

    # Validate
    if args.no_uppercase and args.no_lowercase and args.no_numbers and args.no_symbols:
        print("Error: at least one character type must be enabled", file=sys.stderr)
        sys.exit(1)

    result = generate(args)
    print(result)

if __name__ == "__main__":
    main()
```

## Subcommand pattern
```python
parser = argparse.ArgumentParser()
subparsers = parser.add_subparsers(dest="command", required=True)

add_parser = subparsers.add_parser("add", help="Add item")
add_parser.add_argument("text", help="Item text")

list_parser = subparsers.add_parser("list", help="List items")

args = parser.parse_args()
if args.command == "add":
    add_item(args.text)
elif args.command == "list":
    list_items()
```

## Critical rules
- ALWAYS include `if __name__ == "__main__": main()` block
- NEVER use `input()` — all input via argparse
- Validation errors: print to stderr, exit(1)
- Success output: print to stdout, exit(0) (implicit)
- `--flag` args use `action="store_true"`, not `type=bool`
- Positional args have no `--` prefix: `parser.add_argument("name")`
