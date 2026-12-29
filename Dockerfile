FROM node:22.22.2-alpine3.23 AS frontend-build

WORKDIR /build

COPY frontend/package.json frontend/package-lock.json ./
COPY frontend/scripts ./scripts
RUN npm ci

COPY frontend/ ./
RUN npm run build

FROM python:3.14.7-slim AS app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    OPTIMO_BACKTEST_DATABASE=/data/backtest.sqlite3

WORKDIR /app

COPY requirements.txt ./requirements.txt
RUN python -m pip install --no-cache-dir -r requirements.txt \
    && useradd --system --uid 10001 --create-home --shell /usr/sbin/nologin optimo \
    && mkdir -p /data \
    && chown -R 10001:10001 /app /data

COPY --chown=10001:10001 . /app
COPY --from=frontend-build --chown=10001:10001 /build/dist /app/frontend/dist

USER 10001:10001
VOLUME ["/data"]
EXPOSE 8765

CMD ["python", "-m", "uvicorn", "api_grafico:app", "--host=0.0.0.0", "--port=8765"]
