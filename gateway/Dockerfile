# Imagen del gateway (ADR 0003: uv con lockfile). Contexto de build: la raíz del repo, para copiar
# db/queries/ (la única fuente del SQL) con la misma disposición que en el repo.
FROM python:3.13-slim

COPY --from=ghcr.io/astral-sh/uv:0.11.28 /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH="/app/gateway/.venv/bin:$PATH"

WORKDIR /app/gateway

# Dependencias en una capa propia: solo se reconstruye si cambia el lockfile.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=gateway/uv.lock,target=uv.lock \
    --mount=type=bind,source=gateway/pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-install-project --no-dev

COPY db/queries /app/db/queries
COPY gateway /app/gateway

RUN useradd --system --no-create-home gateway
USER gateway

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
