FROM ghcr.io/astral-sh/uv:0.7.3 AS uv
FROM python:3.12-slim AS runtime
COPY --from=uv /uv /bin/uv
WORKDIR /srv
ENV PATH="/srv/.venv/bin:$PATH" PYTHONUNBUFFERED=1 UV_LINK_MODE=copy
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY alembic.ini ./
COPY alembic ./alembic
COPY app ./app
RUN groupadd --gid 10001 finresearch && useradd --uid 10001 --gid 10001 --no-create-home finresearch
USER finresearch
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers"]

FROM runtime AS fixture
ENV PYTHONPATH="/srv:/srv/tests"
COPY tests/m7_demo.py tests/m3_support.py ./tests/
COPY tests/fixtures/m3 ./tests/fixtures/m3
CMD ["uvicorn", "m7_demo:app", "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers"]

FROM runtime AS production
