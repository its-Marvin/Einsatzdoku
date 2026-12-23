"""Ablage der statischen Dateien mit Inhalts-Hash im Dateinamen."""
import logging

from whitenoise.storage import CompressedManifestStaticFilesStorage

logger = logging.getLogger(__name__)


class StatischeDateien(CompressedManifestStaticFilesStorage):
    """Gehashte Dateinamen, auch fuer Importe zwischen ES-Modulen.

    Ohne die Modul-Unterstuetzung wuerde z.B. ``import './state-store.js'``
    nach einem Update weiter die alte Datei aus dem Browser-Cache laden.
    """
    support_js_module_import_aggregation = True
    # Eine fehlende Datei darf die Einsatzansicht nicht mit Fehler 500 abbrechen
    manifest_strict = False

    def hashed_name(self, name, content=None, filename=None):
        try:
            return super().hashed_name(name, content, filename)
        except ValueError:
            # z.B. Schriften, auf die Bootstrap verweist, die aber nicht genutzt werden
            logger.debug("Statische Datei nicht gefunden: %s", name)
            return name
