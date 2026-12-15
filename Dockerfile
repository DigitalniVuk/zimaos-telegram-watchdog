FROM python:3.12-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    CONFIG_DIR=/config \
    HOST_SYS=/host/sys \
    HOST_PROC=/host/proc \
    HOST_HOSTNAME_FILE=/host/hostname

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

RUN mkdir -p /config

ARG APP_VERSION=0.1.0
ARG GIT_SHA=dev

ENV APP_VERSION=${APP_VERSION} \
    GIT_SHA=${GIT_SHA}

LABEL org.opencontainers.image.source="https://github.com/DigitalniVuk/zimaos-telegram-watchdog" \
      org.opencontainers.image.url="https://github.com/DigitalniVuk/zimaos-telegram-watchdog" \
      org.opencontainers.image.title="ZimaOS Telegram Watchdog" \
      org.opencontainers.image.description="Lightweight modular hardware, power, temperature, and freeze watchdog for ZimaOS with Telegram alerts and Web UI" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.authors="DigitalniVuk" \
      org.opencontainers.image.version="${APP_VERSION}" \
      org.opencontainers.image.revision="${GIT_SHA}"

EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/api/health', timeout=3)" || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8765"]
