"""System-Checks, die beim Start (migrate) im Container-Log erscheinen."""
from django.conf import settings
from django.core.checks import Warning, register

MIN_SECRET_LAENGE = 32


@register()
def secret_pruefen(app_configs, **kwargs):
    """Warnt vor unsicheren Secrets, verhindert den Start aber bewusst nicht."""
    secret = settings.SECRET_KEY
    if settings.DEBUG or settings.TESTING:
        return []
    if 'CHANGEME' not in secret.upper() and len(secret) >= MIN_SECRET_LAENGE:
        return []
    return [Warning(
        "DJANGO_SECRET ist unsicher (Platzhalter oder kuerzer als "
        f"{MIN_SECRET_LAENGE} Zeichen).",
        hint="Neuen Wert erzeugen, z.B. mit 'openssl rand -hex 32', und in der "
             ".env eintragen. Danach muessen sich alle Benutzer neu anmelden.",
        id='einsatzdoku.W001',
    )]
