# One image for every Python service (gateway, control plane, workers, refund agent, MCP server).
FROM python:3.12-slim AS app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    FASTEMBED_CACHE_DIR=/models

COPY --from=ghcr.io/astral-sh/uv:0.5.11 /uv /usr/local/bin/uv
WORKDIR /app

# Optional extra root CAs (e.g. a corporate TLS-inspection proxy): drop *.crt files in deploy/certs/.
COPY deploy/certs/ /tmp/extra-certs/
RUN for f in /tmp/extra-certs/*.crt; do [ -e "$f" ] && cp "$f" /usr/local/share/ca-certificates/; done; \
    update-ca-certificates >/dev/null 2>&1 || true
ENV SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt \
    REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt \
    UV_NATIVE_TLS=1

COPY pyproject.toml uv.lock README.md ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --extra embeddings --no-install-project

COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --extra embeddings

ENV PATH="/app/.venv/bin:$PATH"

# Bake the multilingual embedding model into the image (semantic cache + blocked-topic similarity).
RUN python -c "from fastembed import TextEmbedding; TextEmbedding('sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2', cache_dir='/models')"

COPY migrations ./migrations
COPY models.yaml ./
COPY scripts ./scripts
COPY loadtest ./loadtest
RUN sed -i 's/\r$//' scripts/*.sh

EXPOSE 8000
CMD ["sh", "scripts/run_gateway.sh"]
