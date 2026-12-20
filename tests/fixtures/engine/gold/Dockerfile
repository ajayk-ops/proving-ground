# Synthetic fixture for the pgctl engine tests.
FROM python:3.12.4-slim@sha256:2222222222222222222222222222222222222222222222222222222222222222 AS build
WORKDIR /src
COPY . .
RUN pip install --no-cache-dir --prefix=/install .

FROM python:3.12.4-slim@sha256:2222222222222222222222222222222222222222222222222222222222222222
COPY --from=build /install /usr/local
RUN useradd --uid 10001 --no-create-home app
USER 10001
HEALTHCHECK --interval=30s CMD python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8080/healthz')"
ENTRYPOINT ["python", "-m", "shop_api"]
