# Docker Containerization Patterns

## Python Dockerfile (Multi-stage)
```dockerfile
FROM python:3.11-slim AS builder
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

FROM python:3.11-slim
WORKDIR /app
COPY --from=builder /usr/local/lib/python3.11/site-packages /usr/local/lib/python3.11/site-packages
COPY . .
EXPOSE 8000
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
```

## docker-compose for Development
```yaml
version: '3.8'
services:
  api:
    build: .
    ports: ["8000:8000"]
    volumes: [".:/app"]  # hot reload
    environment:
      - DATABASE_URL=sqlite:///./app.db
```

## .dockerignore
```
__pycache__/
*.pyc
.env
venv/
.git/
*.log
```

## Common Pitfalls
- Not using .dockerignore (slow builds, secrets in image)
- Running as root (use USER directive)
- Not pinning base image versions (use python:3.11-slim not python:latest)
- Copying entire directory before installing deps (breaks layer cache)
