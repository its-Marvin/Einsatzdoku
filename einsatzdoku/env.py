"""Liest die Konfiguration aus Umgebungsvariablen (siehe .env.example)."""
import os
import sys
from urllib.parse import urlsplit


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


def _origins(key):
    """Origins mit Schema. Ein Tippfehler darf den Start nicht verhindern.

    Der Browser sendet nur Schema und Host, kleingeschrieben und ohne den
    Standardport. Alles andere wuerde jede Anmeldung verhindern.
    """
    origins = []
    for eintrag in _liste(key):
        adresse = eintrag if "://" in eintrag else "https://" + eintrag
        try:
            teile = urlsplit(adresse.lower())
        except ValueError:
            teile = None
        if teile and teile.scheme in ("https", "http") and teile.netloc:
            standardport = ":443" if teile.scheme == "https" else ":80"
            origins.append(f"{teile.scheme}://{teile.netloc.removesuffix(standardport)}")
            if adresse != eintrag:
                print(f"WARNUNG: {key}: Bei '{eintrag}' fehlt das Schema, verwendet wird '{origins[-1]}'. "
                      "Bitte in der .env korrigieren.", file=sys.stderr)
        else:
            print(f"WARNUNG: {key}: '{eintrag}' ist ungueltig und wird ignoriert. "
                  "Erwartet wird z.B. https://elw.example.de", file=sys.stderr)
    return origins


DJANGO_SECRET = os.environ.get("DJANGO_SECRET")
if not DJANGO_SECRET:
    invalid_configuration("DJANGO_SECRET")
DJANGO_DEBUG = _bool("DJANGO_DEBUG")

# Erlaubte Hostnamen, z.B. "elw.example.de,192.168.1.10"
ALLOWED_HOSTS = _liste("DJANGO_ALLOWED_HOSTS") or ["*"]
# Vollstaendige Origins inkl. Schema, z.B. "https://elw.example.de"
CSRF_TRUSTED_ORIGINS = _origins("DJANGO_CSRF_TRUSTED_ORIGINS")
# Nur aktivieren, wenn die App ausschliesslich ueber einen HTTPS-Proxy erreichbar ist
BEHIND_TLS_PROXY = _bool("DJANGO_BEHIND_TLS_PROXY")
# Nur dann ist X-Forwarded-For vertrauenswuerdig (Begrenzung der Anmeldeversuche)
BEHIND_PROXY = _bool("DJANGO_BEHIND_PROXY", BEHIND_TLS_PROXY)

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
