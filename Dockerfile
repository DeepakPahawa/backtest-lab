# syntax=docker/dockerfile:1
FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.5 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
# dependencies first: this layer is cached until pyproject.toml / uv.lock change
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project --extra dashboard --extra postgres
COPY alembic.ini ./
COPY backtestlab ./backtestlab
RUN uv sync --frozen --no-dev --extra dashboard --extra postgres

FROM python:3.12-slim
RUN useradd --create-home --uid 1000 app && mkdir /data && chown app /data
WORKDIR /app
COPY --from=build --chown=app /app /app
COPY docker/entrypoint.sh /usr/local/bin/entrypoint.sh
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    DATA_DIR=/data \
    DATABASE_URL=sqlite:////data/backtestlab.db \
    LOG_FORMAT=json
USER app
VOLUME /data
EXPOSE 8000 8501
ENTRYPOINT ["entrypoint.sh"]
CMD ["backtestlab", "api", "serve", "--host", "0.0.0.0"]
