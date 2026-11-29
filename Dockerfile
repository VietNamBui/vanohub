FROM python:3.14-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.7 /uv /uvx /usr/local/bin/

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project \
    && uv pip install --python /app/.venv/bin/python "gunicorn>=23.0,<25"

COPY backend ./backend
COPY deploy/worker_loop.sh ./deploy/worker_loop.sh

RUN useradd --create-home --shell /usr/sbin/nologin vanohub \
    && mkdir -p /app/backend/staticfiles \
    && chmod +x /app/deploy/worker_loop.sh \
    && chown -R vanohub:vanohub /app

USER vanohub

EXPOSE 8000

CMD ["gunicorn", "config.wsgi:application", "--chdir", "backend", "--bind", "0.0.0.0:8000", "--workers", "3", "--timeout", "120", "--access-logfile", "-", "--error-logfile", "-"]
