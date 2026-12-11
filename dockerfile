FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

WORKDIR /app

RUN apt-get update && apt-get upgrade -y && \
    apt-get install -y --no-install-recommends build-essential && \
    apt-get clean && rm -rf /var/lib/apt/lists/*

COPY requirements.txt requirements.lock.txt ./
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

COPY main.py VERSION LICENSE.txt ./
COPY api/ ./api/
COPY core/ ./core/
COPY services/ ./services/
COPY static/ ./static/
COPY templates/ ./templates/

RUN mkdir -p /app/data
RUN mkdir -p /app/secrets

ARG KITSUNARR_APP_VERSION
ARG KITSUNARR_BUILD_SHA=""
ARG KITSUNARR_BUILD_CHANNEL=source

ENV KITSUNARR_APP_VERSION=${KITSUNARR_APP_VERSION}
ENV KITSUNARR_BUILD_SHA=${KITSUNARR_BUILD_SHA}
ENV KITSUNARR_BUILD_CHANNEL=${KITSUNARR_BUILD_CHANNEL}

EXPOSE 4080

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "4080", "--no-access-log"]
