# React Component Patterns

## Functional Components (Always Use These)
```jsx
// Correct: functional component with hooks
function UserCard({ userId }) {
  const [user, setUser] = useState(null);
  useEffect(() => {
    fetch(`/api/users/${userId}`)
      .then(r => r.json())
      .then(setUser);
    return () => {}; // cleanup
  }, [userId]); // dependency array MUST include all used values
  if (!user) return <div>Loading...</div>;
  return <div>{user.name}</div>;
}
```

## Common Pitfalls
- Missing dependency array in useEffect → infinite loop
- Mutating state directly (use setState, never state.push())
- Forgetting cleanup in useEffect (memory leaks)
- Using index as key in lists (causes re-render bugs)

## File Naming
- Components: PascalCase (UserCard.jsx, TodoList.tsx)
- Hooks: camelCase starting with "use" (useSession.ts)
- Pages: PascalCase in pages/ directory

## State Management
```jsx
// Local state
const [count, setCount] = useState(0);
// Derived state: compute from existing state, don't duplicate
const doubled = count * 2; // NOT: const [doubled, setDoubled] = useState(0)
```

## Fetch Pattern
```jsx
useEffect(() => {
  let cancelled = false;
  async function load() {
    const data = await fetch(url).then(r => r.json());
    if (!cancelled) setData(data);
  }
  load();
  return () => { cancelled = true; };
}, [url]);
```
