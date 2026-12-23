from django.apps import AppConfig


class ProjektConfig(AppConfig):
    """Registriert projektweite System-Checks (keine Modelle)."""
    name = 'einsatzdoku'

    def ready(self):
        from . import checks  # noqa: F401
