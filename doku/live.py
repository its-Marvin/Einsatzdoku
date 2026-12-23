"""Verteilt Aenderungen an Einsaetzen an alle offenen Live-Verbindungen.

Ein einziger Waechter je Prozess fragt die Versionsnummern aller gerade
beobachteten Einsaetze gemeinsam ab. Die Datenbanklast haengt damit nicht mehr
von der Zahl der offenen Browser ab, und eine Live-Verbindung belegt keine
eigene Datenbankverbindung.
"""
import asyncio
import logging
import weakref
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

from django.db import connection

from .models import EinsatzRevision

logger = logging.getLogger(__name__)

# Takt, in dem nach Aenderungen geschaut wird (Sekunden)
ABFRAGE_INTERVALL = 1.0
# Wartezeit nach einem Datenbankfehler (Sekunden)
FEHLER_INTERVALL = 5.0


def lese_versionen(einsatz_ids):
    """Versionsnummern der angegebenen Einsaetze (laeuft im Waechter-Thread)."""
    try:
        return dict(EinsatzRevision.objects.filter(Einsatz_id__in=einsatz_ids)
                    .values_list('Einsatz_id', 'Version'))
    except Exception:
        # Defekte Verbindung verwerfen, die naechste Abfrage oeffnet eine neue
        verbindung_freigeben()
        pool_pruefen()
        raise


def verbindung_freigeben():
    """Muss im Waechter-Thread laufen: `connection` ist je Thread eine andere."""
    connection.close()


def pool_pruefen():
    """Ersetzt defekte Verbindungen im Pool, z.B. nach einem Neustart der Datenbank.

    Der Pool gibt sie sonst einzeln heraus und jede laesst eine Eingabe scheitern.
    """
    try:
        if connection.vendor == 'postgresql' and connection.pool:
            connection.pool.check()
    except Exception:
        # Reine Vorsorge, darf die eigentliche Fehlerantwort nicht verhindern
        logger.exception("Pool der Datenbankverbindungen konnte nicht geprueft werden")


class Abo:
    """Eine einzelne Live-Verbindung."""

    def __init__(self):
        self._version = None
        self._neu = asyncio.Event()

    def melden(self, version):
        if version != self._version:
            self._version = version
            self._neu.set()

    async def naechste(self, bekannt):
        """Wartet, bis eine andere als die bekannte Version vorliegt."""
        while self._version is None or self._version == bekannt:
            self._neu.clear()
            await self._neu.wait()
        return self._version


class Waechter:
    def __init__(self):
        self._abos = {}
        self._task = None
        # Genau ein Thread, also genau eine Datenbankverbindung
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='einsatz-live')

    @contextmanager
    def abonnieren(self, einsatz_id):
        abo = Abo()
        self._abos.setdefault(einsatz_id, set()).add(abo)
        if self._task is None or self._task.done():
            self._task = asyncio.get_running_loop().create_task(self._laufen())
        try:
            yield abo
        finally:
            abos = self._abos.get(einsatz_id)
            if abos is not None:
                abos.discard(abo)
                if not abos:
                    del self._abos[einsatz_id]

    async def _laufen(self):
        """Laeuft nur, solange es mindestens eine Live-Verbindung gibt."""
        loop = asyncio.get_running_loop()
        while self._abos:
            pause = ABFRAGE_INTERVALL
            try:
                versionen = await loop.run_in_executor(self._executor, lese_versionen, list(self._abos))
                for einsatz_id, abos in self._abos.items():
                    for abo in abos:
                        abo.melden(versionen.get(einsatz_id, 0))
            except Exception:
                logger.exception("Versionsabfrage fuer die Live-Ansicht fehlgeschlagen")
                pause = FEHLER_INTERVALL
            await asyncio.sleep(pause)
        # Vor dem naechsten await austragen, sonst wartet eine genau jetzt neu
        # hinzukommende Verbindung auf einen Waechter, der schon aufhoert
        self._task = None
        # Niemand hoert mehr zu: Datenbankverbindung freigeben
        await loop.run_in_executor(self._executor, verbindung_freigeben)


_waechter = weakref.WeakKeyDictionary()


def waechter():
    """Waechter der laufenden Ereignisschleife (im Betrieb genau einer)."""
    loop = asyncio.get_running_loop()
    if loop not in _waechter:
        _waechter[loop] = Waechter()
    return _waechter[loop]
