# Imagen del dashboard (ADR 0003: uv con lockfile). Contexto de build: la raíz del repo, para copiar
# db/queries/dashboard/ y db/queries/claves/ (la única fuente del SQL) con la misma disposición que en el repo.
FROM python:3.13-slim

COPY --from=ghcr.io/astral-sh/uv:0.11.28 /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH="/app/dashboard/.venv/bin:$PATH"

WORKDIR /app/dashboard

RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=dashboard/uv.lock,target=uv.lock \
    --mount=type=bind,source=dashboard/pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-install-project --no-dev

COPY db/queries/dashboard /app/db/queries/dashboard
COPY db/queries/claves /app/db/queries/claves
COPY dashboard /app/dashboard

RUN useradd --system --create-home dashboard
USER dashboard

EXPOSE 8501
CMD ["streamlit", "run", "app.py", "--server.port", "8501", "--server.address", "0.0.0.0"]
