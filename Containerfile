FROM python:3.13-slim-trixie

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.13.8 /uv /uvx /bin/

WORKDIR /app
ENV PATH="/app/.venv/bin:${PATH}" UV_PYTHON_DOWNLOADS=never PYTHONUNBUFFERED=1
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable \
    && groupadd --gid 3107 doppelganger \
    && useradd --uid 3107 --gid 3107 --no-create-home doppelganger \
    && install -d -o 3107 -g 3107 /data

USER 3107:3107
ENTRYPOINT ["mirrorctl"]
CMD ["daemon", "--config", "/config/config.toml"]
