FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /opt/mediabot
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg ca-certificates && rm -rf /var/lib/apt/lists/* && useradd --create-home --uid 10001 bot && install -d -o bot -g bot /data
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY --from=node:24-bookworm-slim /usr/local/bin/node /usr/local/bin/node
COPY app app
COPY --chown=bot:bot migrations migrations
COPY alembic.ini .
USER bot
CMD ["sh","-ec","alembic upgrade head && exec python -m app.main"]
