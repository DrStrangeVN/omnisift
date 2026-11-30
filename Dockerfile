FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy

RUN pip install --no-cache-dir uv

WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
COPY skills ./skills

RUN uv sync --frozen --no-dev

EXPOSE 8000

CMD ["uv", "run", "omnisift-mcp", "--transport", "streamable-http", "--host", "0.0.0.0", "--port", "8000", "--stateless"]
