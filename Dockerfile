FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH"

COPY --from=ghcr.io/astral-sh/uv:0.13.7 /uv /usr/local/bin/uv

WORKDIR /app
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev --no-install-project --python /usr/local/bin/python3 \
    && rm /usr/local/bin/uv

COPY app ./app

# Unprivileged user; the data directory is a bind mount owned by 10001.
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin bot
USER 10001:10001

CMD ["python", "-m", "app.main"]
