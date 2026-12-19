FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    CONFIG_DIR=/config \
    MUSIC_ROOT=/music \
    PORT=8080

WORKDIR /app

# gosu + passwd tools for optional PUID/PGID drop-privileges
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates gosu passwd \
  && rm -rf /var/lib/apt/lists/*

COPY requirements.web.txt /app/requirements.web.txt
RUN pip install --no-cache-dir -r /app/requirements.web.txt

COPY tagger_core.py /app/tagger_core.py
COPY webapp /app/webapp
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod +x /usr/local/bin/docker-entrypoint.sh

EXPOSE 8080
VOLUME ["/config", "/music"]

ENTRYPOINT ["docker-entrypoint.sh"]
CMD ["python", "-m", "uvicorn", "webapp.server:app", "--host", "0.0.0.0", "--port", "8080"]
