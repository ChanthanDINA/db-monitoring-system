# Build context is the repository root (migrations are baked into the image).
FROM python:3.13-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY services/control-plane/requirements.lock ./
RUN pip install --no-cache-dir -r requirements.lock
RUN useradd --uid 10001 --no-create-home app && install -d -o app -g app /rendered
COPY services/control-plane/controlplane ./controlplane
COPY db/migrations ./migrations
USER app

FROM base AS test
USER root
COPY services/control-plane/requirements-dev.txt ./
RUN pip install --no-cache-dir -r requirements-dev.txt
COPY services/control-plane/tests ./tests
USER app
CMD ["pytest", "-q", "-p", "no:cacheprovider", "tests"]

FROM base AS runtime
EXPOSE 8000
CMD ["uvicorn", "controlplane.api:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
