# Django REST Framework Patterns

## ViewSet (Preferred for CRUD)
```python
from rest_framework import viewsets
from rest_framework.response import Response

class TaskViewSet(viewsets.ModelViewSet):
    queryset = Task.objects.all()
    serializer_class = TaskSerializer
```

## URL Router
```python
from rest_framework.routers import DefaultRouter
router = DefaultRouter()
router.register(r'tasks', TaskViewSet)
urlpatterns = [path('api/', include(router.urls))]
```

## Serializer with Validation
```python
class TaskSerializer(serializers.ModelSerializer):
    class Meta:
        model = Task
        fields = ['id', 'title', 'done', 'created_at']
        read_only_fields = ['id', 'created_at']

    def validate_title(self, value):
        if not value.strip():
            raise serializers.ValidationError("Title cannot be empty")
        return value
```

## Common Pitfalls
- Forgetting to add app to INSTALLED_APPS
- Missing `rest_framework` in INSTALLED_APPS
- Not running migrations after model changes
- Using `objects.get()` without try/except (raises DoesNotExist)

## Settings Required
```python
INSTALLED_APPS = ['rest_framework', 'your_app']
REST_FRAMEWORK = {'DEFAULT_PERMISSION_CLASSES': ['rest_framework.permissions.AllowAny']}
```
