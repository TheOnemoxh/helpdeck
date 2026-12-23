# Contributing

1. Start the stack with `docker compose up --build`, or run the backend with `uv` and the frontend with `npm` (see the README).
2. Work on a branch and open a pull request. CI must pass: lint, types, tests (backend coverage of at least 90%), end-to-end tests, Docker builds and the security checks.
3. Before pushing:

   ```bash
   cd backend && uv run ruff check . && uv run ruff format --check . && uv run mypy app && uv run pytest
   cd frontend && npm run lint && npm run typecheck && npm test
   ```

4. A schema change needs an Alembic migration. New tenant tables need RLS policies and a test in `tests/test_isolation.py`.

Security problems: see [SECURITY.md](SECURITY.md).
