FROM python:3.11-slim AS collector
WORKDIR /app
RUN pip install --no-cache-dir "requests>=2.32.5,<3"
COPY collector.py market_reference.py archive_wire.py config.json ./
RUN chmod 755 /app && chmod 644 /app/*
ENTRYPOINT ["python3", "-B", "-u", "/app/collector.py"]

FROM collector AS markets
COPY markets.py market_store.py market_signals.py ./
RUN chmod 644 /app/*.py
ENTRYPOINT ["python3", "-B", "-u", "/app/markets.py"]

FROM postgres:16-alpine AS maintenance
RUN apk add --no-cache python3
WORKDIR /app
COPY maintenance.py archive_wire.py market_store.py config.json import.sql ./
RUN chmod 755 /app && chmod 644 /app/*
ENTRYPOINT ["python3", "-B", "-u", "/app/maintenance.py"]
