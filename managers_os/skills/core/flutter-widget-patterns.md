# Flutter Widget Patterns

## StatelessWidget vs StatefulWidget
```dart
// Use StatelessWidget when UI depends only on constructor params
class UserCard extends StatelessWidget {
  final String name;
  const UserCard({super.key, required this.name});
  @override
  Widget build(BuildContext context) => Text(name);
}

// Use StatefulWidget when UI changes over time
class Counter extends StatefulWidget {
  const Counter({super.key});
  @override
  State<Counter> createState() => _CounterState();
}
class _CounterState extends State<Counter> {
  int _count = 0;
  @override
  Widget build(BuildContext context) => ElevatedButton(
    onPressed: () => setState(() => _count++),
    child: Text('Count: $_count'),
  );
}
```

## Navigation
```dart
// Push new route
Navigator.push(context, MaterialPageRoute(builder: (_) => DetailPage()));
// Pop back
Navigator.pop(context);
```

## Common Pitfalls
- Calling setState after dispose (check mounted first)
- Not using const constructors (performance)
- Forgetting to handle null safety (use ? and !)
- BuildContext across async gaps (check mounted)

## pubspec.yaml Pattern
```yaml
dependencies:
  flutter:
    sdk: flutter
  http: ^1.0.0
```
