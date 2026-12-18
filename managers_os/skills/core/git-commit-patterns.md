# Git Commit Patterns

## Conventional Commits Format
```
<type>(<scope>): <description>

feat(auth): add JWT token validation
fix(routes): handle missing user_id in request
docs(readme): update installation instructions
refactor(db): extract connection pool to module
test(users): add edge case for empty username
```

## Types
- feat: new feature
- fix: bug fix
- docs: documentation only
- refactor: code change that neither fixes a bug nor adds a feature
- test: adding or correcting tests
- chore: build process, dependency updates

## .gitignore for Common Projects
```gitignore
# Python
__pycache__/
*.pyc
.env
*.db
.venv/
venv/

# Node
node_modules/
dist/
.env.local

# General
.DS_Store
*.log
```

## Branch Naming
- feature/user-authentication
- fix/login-redirect-bug
- release/v1.2.0
