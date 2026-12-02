# Build context: repo root.
FROM python:3.12-slim
RUN useradd --system --uid 10001 fxhub
WORKDIR /app
COPY ingest/ /app/ingest/
COPY db/migrations/ /app/db/migrations/
RUN pip install --no-cache-dir /app/ingest
ENV FXHUB_MIGRATIONS=/app/db/migrations PYTHONUNBUFFERED=1
USER 10001
ENTRYPOINT ["fxhub"]
