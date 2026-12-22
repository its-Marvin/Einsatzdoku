"""Liest die Konfiguration aus Umgebungsvariablen (siehe .env.example)."""
import os
import sys


def invalid_configuration(key):
    print(f"Missing value for config key {key}! Terminating...", file=sys.stderr)
    sys.exit(1)


def _bool(key, default=False):
    wert = os.environ.get(key, "").strip().lower()
    if not wert:
        return default
    return wert in ("true", "1", "yes", "on")


def _liste(key, default=""):
    """Kommagetrennte Liste, leere Eintraege werden ignoriert."""
    return [teil.strip() for teil in os.environ.get(key, default).split(",") if teil.strip()]


DJANGO_SECRET = os.environ.get("DJANGO_SECRET")
if not DJANGO_SECRET:
    invalid_configuration("DJANGO_SECRET")
DJANGO_DEBUG = _bool("DJANGO_DEBUG")

# Erlaubte Hostnamen, z.B. "elw.example.de,192.168.1.10"
ALLOWED_HOSTS = _liste("DJANGO_ALLOWED_HOSTS") or ["*"]
# Vollstaendige Origins inkl. Schema, z.B. "https://elw.example.de"
CSRF_TRUSTED_ORIGINS = _liste("DJANGO_CSRF_TRUSTED_ORIGINS")
# Nur aktivieren, wenn die App ausschliesslich ueber einen HTTPS-Proxy erreichbar ist
BEHIND_TLS_PROXY = _bool("DJANGO_BEHIND_TLS_PROXY")

DB_TYPE = os.environ.get("DB_TYPE", "SQLite")
# Pfad der SQLite-Datei (leer = db.sqlite3 im Projektverzeichnis)
DB_PATH = os.environ.get("DB_PATH", "").strip()
if DB_TYPE == "POSTGRES":
    DB_HOST = os.environ.get("DB_HOST")
    DB_PORT = os.environ.get("DB_PORT", 5432)
    DB_USER = os.environ.get("DB_USER")
    DB_PASSWORD = os.environ.get("DB_PASSWORD")
    DB_NAME = os.environ.get("DB_NAME")
    # Check that required variables are set
    if DB_HOST is None: invalid_configuration("DB_HOST")
    if DB_NAME is None: invalid_configuration("DB_NAME")
    if DB_USER is None: invalid_configuration("DB_USER")
    if DB_PASSWORD is None: invalid_configuration("DB_PASSWORD")
