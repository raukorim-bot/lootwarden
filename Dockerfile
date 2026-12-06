FROM python:3.12-slim
ARG VERSION=dev
LABEL org.opencontainers.image.title="Lootwarden"       org.opencontainers.image.description="Self-hosted WoW raid manager: soft reserves (SR+), roster, loot history, Discord bot. Works with Gargul."       org.opencontainers.image.source="https://github.com/raukorim-bot/lootwarden"       org.opencontainers.image.licenses="MIT"       org.opencontainers.image.version="${VERSION}"
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
RUN useradd --system --uid 10001 srplus
USER 10001
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3)"
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
