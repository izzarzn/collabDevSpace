FROM python:3.12-slim

# git for cloning target repos; Node.js for JavaScript/TypeScript target repos; gitleaks for the secret scan.
ARG GITLEAKS_VERSION=8.21.2
RUN apt-get update \
 && apt-get install -y --no-install-recommends git ca-certificates curl nodejs npm \
 && curl -sSfL "https://github.com/gitleaks/gitleaks/releases/download/v${GITLEAKS_VERSION}/gitleaks_${GITLEAKS_VERSION}_linux_x64.tar.gz" \
    | tar -xz -C /usr/local/bin gitleaks \
 && apt-get purge -y curl && apt-get autoremove -y && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY harness ./harness
COPY ui ./ui
COPY pipeline.yaml ./
RUN uv sync --frozen --no-dev

RUN useradd --create-home buildroom && mkdir -p /data && chown buildroom /data
USER buildroom
ENV BUILDROOM_DATA_DIR=/data PATH="/app/.venv/bin:${PATH}"
EXPOSE 8080
HEALTHCHECK CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8080/api/health')"
CMD ["buildroom", "serve", "--host", "0.0.0.0", "--port", "8080"]
