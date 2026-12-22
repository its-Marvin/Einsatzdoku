#!/usr/bin/env bash
set -euo pipefail

cd /app

python manage.py migrate --noinput
exec daphne einsatzdoku.asgi:application -b 0.0.0.0 -p 8000
