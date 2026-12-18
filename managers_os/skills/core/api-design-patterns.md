# API Design Patterns

## RESTful Endpoint Naming
```
GET    /users          → list all users
POST   /users          → create user
GET    /users/{id}     → get one user
PUT    /users/{id}     → replace user
PATCH  /users/{id}     → partial update
DELETE /users/{id}     → delete user

# Nested resources
GET    /users/{id}/posts    → posts by user
POST   /users/{id}/posts    → create post for user
```

## HTTP Status Codes
- 200 OK: successful GET, PUT, PATCH
- 201 Created: successful POST (include Location header)
- 204 No Content: successful DELETE
- 400 Bad Request: invalid input (include error details)
- 401 Unauthorized: not authenticated
- 403 Forbidden: authenticated but not authorized
- 404 Not Found: resource doesn't exist
- 409 Conflict: duplicate resource, constraint violation
- 422 Unprocessable Entity: validation error (FastAPI default)
- 500 Internal Server Error: unexpected server error

## Request/Response Schema
```python
# Always use Pydantic models for FastAPI
class UserCreate(BaseModel):
    username: str = Field(..., min_length=3, max_length=50)
    email: EmailStr

class UserResponse(BaseModel):
    id: int
    username: str
    created_at: datetime
    model_config = ConfigDict(from_attributes=True)
```

## Versioning
- URL versioning: /api/v1/users (simple, visible)
- Header versioning: Accept: application/vnd.api+json;version=1

## Common Pitfalls
- Returning 200 for errors (always use correct status codes)
- Exposing internal IDs in URLs (use UUIDs for public APIs)
- Not validating input (always use Pydantic/serializers)
- Inconsistent naming (pick snake_case or camelCase, stick to it)
