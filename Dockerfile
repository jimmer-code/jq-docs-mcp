FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    FASTMCP_SHOW_SERVER_BANNER=false

WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src

RUN pip install --no-cache-dir .

EXPOSE 8000

CMD ["jq-docs-mcp", "--transport", "http", "--host", "0.0.0.0", "--port", "8000"]
