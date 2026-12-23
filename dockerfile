FROM python:3.14-slim
ARG VERSION=dev
LABEL org.opencontainers.image.title="Einsatzdoku" \
      org.opencontainers.image.authors="marvin@todtenhofer.de" \
      org.opencontainers.image.description="Einsatzdoku - A documentation tool for emergency services" \
      org.opencontainers.image.source="https://github.com/its-Marvin/Einsatzdoku" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.version="${VERSION}"

# DejaVu: Schrift fuer den PDF-Export (Namen mit Zeichen ausserhalb von Latin-1)
RUN apt-get update \
 && apt-get install -y --no-install-recommends fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --system --create-home doku \
 && install -d -o doku -g doku /data

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DB_PATH=/data/db.sqlite3

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Der Code gehoert root und ist fuer den Dienst-Benutzer nur lesbar
COPY . .
RUN chmod +x entrypoint.sh \
 && DJANGO_SECRET=nur-fuer-den-build python manage.py collectstatic --noinput

USER doku
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4)"]
ENTRYPOINT ["/app/entrypoint.sh"]
