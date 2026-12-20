# shop-api image. Build context: apps/shop-api (docker build -t ghcr.io/example-corp/shop-api:1.4.2 apps/shop-api)
#
# Pinned by tag, deliberately NOT by digest yet. Tags are mutable; the documented next step is
# `FROM python:3.13.18-slim-bookworm@sha256:<digest>` resolved by CI and bumped by Dependabot/Renovate.
# See examples/shop-api/after/GAPS.md.

# --- build stage: byte-compile so the runtime filesystem can be read-only -----------------------
FROM python:3.13.18-slim-bookworm AS build
WORKDIR /src
COPY shop_api/ shop_api/
RUN python -m compileall -q shop_api

# --- runtime stage --------------------------------------------------------------------------------
FROM python:3.13.18-slim-bookworm AS runtime

ARG BUILD_VERSION=1.4.2
ARG BUILD_COMMIT=unknown

LABEL org.opencontainers.image.title="shop-api" \
      org.opencontainers.image.description="Checkout API used as the Proving Ground demo target" \
      org.opencontainers.image.source="https://github.com/example-corp/shop-api" \
      org.opencontainers.image.version="${BUILD_VERSION}" \
      org.opencontainers.image.revision="${BUILD_COMMIT}" \
      org.opencontainers.image.licenses="MIT"

# No bytecode writes and unbuffered logs: the container never needs a writable filesystem.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080 \
    BUILD_VERSION=${BUILD_VERSION} \
    BUILD_COMMIT=${BUILD_COMMIT}

WORKDIR /app
COPY --from=build /src/shop_api /app/shop_api

# Numeric, non-root, no login shell: Kubernetes runAsNonRoot can verify a numeric UID.
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin app
USER 10001:10001

EXPOSE 8080

# python:slim has no curl/wget; the module ships its own tiny probe. Kubernetes uses its own
# probes; this is for plain `docker run` and Compose.
HEALTHCHECK --interval=15s --timeout=3s --start-period=5s --retries=3 \
  CMD ["python", "-m", "shop_api", "healthcheck"]

# Exec form: python is PID 1 and receives SIGTERM directly, which the app handles for a graceful drain.
ENTRYPOINT ["python", "-m", "shop_api"]
