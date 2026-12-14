FROM python:3.12-slim AS build
ENV PIP_NO_CACHE_DIR=1
WORKDIR /src
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip wheel --wheel-dir /wheels ".[anthropic,mcp,fhir]"

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PA_HOME=/app
COPY --from=build /wheels /wheels
RUN pip install /wheels/*.whl && rm -rf /wheels && useradd --create-home svc
WORKDIR /app
COPY policies ./policies
USER svc
EXPOSE 8720
HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8720/healthz')"
# PA_APPROVAL_SECRET and ANTHROPIC_API_KEY are injected at runtime from the secret store
CMD ["priorauth", "serve", "--port", "8720"]
