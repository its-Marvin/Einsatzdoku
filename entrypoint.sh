#!/usr/bin/env bash
set -euo pipefail

cd /app

python manage.py migrate --noinput
# Bricht ein Browser ab, beendet daphne die Anfrage sonst nach 10 Sekunden. Haengt
# sie dann noch an der Datenbank, kommt deren Verbindung nie in den Pool zurueck,
# und nach 20 solchen Anfragen antwortet die Anwendung nicht mehr.
exec daphne --application-close-timeout 3600 einsatzdoku.asgi:application -b 0.0.0.0 -p 8000
