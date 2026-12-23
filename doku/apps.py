from django.apps import AppConfig
from django.core.signals import got_request_exception


def _nach_serverfehler(**kwargs):
    """Nach einem Neustart der Datenbank soll hoechstens eine Anfrage scheitern."""
    from .live import pool_pruefen
    pool_pruefen()


class DokuConfig(AppConfig):
    name = 'doku'

    def ready(self):
        got_request_exception.connect(_nach_serverfehler, dispatch_uid='pool_nach_serverfehler')
