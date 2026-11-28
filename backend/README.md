# FinResearch backend

Requires Python 3.12 and [uv](https://docs.astral.sh/uv/). From this directory:

```sh
uv sync --locked
uv run uvicorn app.main:app --reload
```

Visit http://127.0.0.1:8000/health for the process health check, or
http://127.0.0.1:8000/docs for the API documentation. This check does not
verify external dependencies.

Run checks from this directory:

```sh
uv run --locked pytest
uv run --locked ruff check .
uv run --locked ruff format --check .
```
