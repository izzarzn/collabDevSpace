# syntax=docker/dockerfile:1
FROM node:22-slim AS ui
WORKDIR /ui
COPY ui/package.json ui/package-lock.json ./
# Everest packages come from Dayforce Artifactory: docker build --secret id=npmrc,src=%USERPROFILE%\.npmrc .
RUN --mount=type=secret,id=npmrc,target=/root/.npmrc npm ci --no-audit --no-fund
COPY ui ./
RUN npm run build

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
COPY --from=ui /ui/dist ./ui/dist
COPY pipeline.yaml ./
RUN uv sync --frozen --no-dev

RUN useradd --create-home buildroom && mkdir -p /data && chown buildroom /data
USER buildroom
ENV BUILDROOM_DATA_DIR=/data PATH="/app/.venv/bin:${PATH}"
EXPOSE 8080
HEALTHCHECK CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8080/api/health')"
CMD ["buildroom", "serve", "--host", "0.0.0.0", "--port", "8080"]
