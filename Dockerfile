FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app
RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*
COPY pyproject.toml README.md ./
COPY src ./src
COPY migrations ./migrations
COPY alembic.ini ./
RUN pip install --upgrade pip && pip install .

RUN useradd --create-home --uid 10001 codemind
USER codemind
EXPOSE 8000
CMD ["sh", "-c", "alembic upgrade head && uvicorn codemind.main:app --host 0.0.0.0 --port 8000"]

