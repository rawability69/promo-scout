FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends cron tzdata \
    && rm -rf /var/lib/apt/lists/*

ENV TZ=Europe/Berlin
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY crontab /etc/cron.d/promo-scout
RUN chmod 0644 /etc/cron.d/promo-scout && crontab /etc/cron.d/promo-scout

COPY scout.py /app/scout.py
RUN mkdir -p /app/data

CMD ["cron", "-f"]
