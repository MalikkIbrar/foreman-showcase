# Rust Safety Patterns

## Ownership and Borrowing
```rust
// Move: ownership transferred
let s1 = String::from("hello");
let s2 = s1; // s1 is moved, cannot use s1 anymore

// Borrow: reference, no ownership transfer
fn print_len(s: &String) { println!("{}", s.len()); }
print_len(&s2); // s2 still valid after call

// Mutable borrow: only one at a time
let mut s = String::from("hello");
let r = &mut s;
r.push_str(" world");
```

## Error Handling
```rust
use std::fs;
// Result<T, E> — never use unwrap() in production
fn read_file(path: &str) -> Result<String, std::io::Error> {
    fs::read_to_string(path) // ? operator propagates error
}
// In main:
match read_file("data.txt") {
    Ok(content) => println!("{}", content),
    Err(e) => eprintln!("Error: {}", e),
}
```

## Struct and Impl
```rust
#[derive(Debug, Clone)]
struct Task { id: u32, title: String, done: bool }
impl Task {
    fn new(id: u32, title: &str) -> Self {
        Task { id, title: title.to_string(), done: false }
    }
}
```

## Cargo.toml
```toml
[package]
name = "my_app"
version = "0.1.0"
edition = "2021"
[dependencies]
serde = { version = "1", features = ["derive"] }
serde_json = "1"
```

## Common Pitfalls
- Using unwrap() on None/Err (use ? or match)
- Forgetting lifetime annotations on structs with references
- Not deriving Clone when needed
