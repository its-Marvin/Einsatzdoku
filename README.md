# Einsatzdoku
Browserbasierte Einsatzdokumentation für Einsatzleitwagen der Feuerwehren



Core-Features:
-
 - Einsätze mit Ort und Stichwort anlegen
 - Meldungen mit Zeitstempel und Verfasser anlegen
    - nachträglich keine Änderungen möglich
 - Beteiligte Personen erfassen
 - Eingesetzte Fahrzeuge
   - inkl. Stärkemeldung und Aufteilung in Züge
 - Notizen und Aufgaben zum Einsatz
   - änderbar und abhakbar; nicht Teil des Einsatzprotokolls und des PDFs
 - getrennter Trainingsmodus
 - Großschadenslagen/ÖEL
   - viele kleine Einsätze übersichtlich erfassen und Einheiten zuordnen
 - Live-Synchronisation über alle Geräte
   - alle geöffneten Browser zeigen denselben Einsatzzustand
   - Push per Server-Sent-Events, ohne zusätzliche Infrastruktur (kein Redis nötig)
   - automatischer Rückfall auf Polling, wenn die Verbindung abreißt


Live-Synchronisation (technisch):
-
 - Jede Änderung an einem Einsatz erhöht einen Revisionszähler (`EinsatzRevision`).
 - `/<einsatz_id>/events` liefert per SSE nur die neue Versionsnummer.
 - `/<einsatz_id>/state` liefert daraufhin den kompletten Einsatzzustand als JSON
   (Grunddaten, Meldungen, Fahrzeuge, Stärken, Personen, Einsatzstellen).
 - Der Browser rendert daraus die Ansicht neu; Formulare werden per `fetch`
   abgeschickt, ein Seiten-Reload ist nicht mehr nötig.
 - Voraussetzung ist der ASGI-Betrieb (Daphne), der im Container bereits genutzt wird.


Zugriff und Anmeldung:
-
 - Eingaben sind nur nach Anmeldung möglich.
 - Lesen ist auch ohne Anmeldung möglich, solange im Adminbereich unter
   *Einstellungen* der Schalter "Lesen ohne Anmeldung" aktiv ist (Standard: an).
 - Beteiligte Personen, Notizen und der PDF-Export sind immer nur nach Anmeldung sichtbar.


Installation:
-
Benötigt wird Docker mit Compose ab Version 2.23.1 (`docker compose version`).

1. `compose.yml` und `.env.example` kopieren (oder dieses Repository klonen)
2. Konfiguration anlegen: `cp .env.example .env && chmod 600 .env`
    - `DJANGO_SECRET` und `DB_PASSWORD` setzen, jeweils mit einem eigenen Wert aus `openssl rand -hex 32`
    - Wenn aus dem Internet verfügbar: HTTPS verwenden (siehe unten)
3. Container mit `docker compose up -d` starten
4. IP/Domain des Servers im Browser aufrufen und sofort den ersten Benutzer anlegen
    - Dieser Benutzer ist Administrator. Bis er angelegt ist, kann das jeder tun, der die Seite erreicht.
5. Im Adminbereich (/admin) können nun Orte, Züge, Fahrzeuge und Benutzer gepflegt werden

Meldungen der Anwendung (auch Fehler) stehen in `docker compose logs doku`.


HTTPS:
-
In der `.env` beide Werte setzen, sonst lehnt der Server Anmeldungen und Eingaben mit Fehler 403 ab:

```
DJANGO_BEHIND_TLS_PROXY=True
DJANGO_CSRF_TRUSTED_ORIGINS=https://elw.example.de
```

 - Mit Let's Encrypt über den mitgelieferten Traefik: `ACME_EMAIL` in der `.env` setzen und in der
   `compose.yml` die auskommentierten HTTPS-Zeilen aktivieren. Die Domain muss aus dem Internet erreichbar sein.
 - Mit eigenem Proxy davor: dieser muss den ursprünglichen Hostnamen weiterreichen.
 - `DJANGO_BEHIND_TLS_PROXY` nur aktivieren, wenn alle Geräte HTTPS nutzen. Über HTTP ist dann keine Anmeldung mehr möglich.


Update von 1.1:
-
1. **Backup erstellen** (siehe unten) und die alte `compose.yml` aufheben
2. Version der Datenbank prüfen: `docker compose exec db postgres --version`
    - Steht dort **nicht 18**, zuerst den Abschnitt "Andere PostgreSQL-Version" unten lesen. Die Daten liegen dann
      an einer anderen Stelle und wären nach dem Update scheinbar verschwunden.
3. `.env` anlegen (Vorlage: `.env.example`) und die Werte aus der alten `compose.yml` übernehmen
    - `DB_PASSWORD`: **das bisherige Passwort unverändert übernehmen.** Ein neuer Wert ändert nicht das Passwort
      der bestehenden Datenbank, die Anwendung könnte sich dann nicht mehr verbinden.
      Enthält es `$` oder `#`, in einfache Anführungszeichen setzen: `DB_PASSWORD='ge$heim'`
    - `DJANGO_SECRET`: stand dort noch `CHANGEME`, jetzt einen neuen Wert erzeugen. Alle müssen sich danach neu anmelden.
4. Neue `compose.yml` übernehmen, im selben Verzeichnis wie bisher (sonst wird eine neue, leere Datenbank angelegt)
    - Der Dienst `static` entfällt, CSS und JavaScript liefert jetzt die Anwendung aus.
      Wer die alte `compose.yml` behält, muss den Dienst `static` dort entfernen, sonst fehlen Design und Live-Ansicht.
5. `docker compose up -d --remove-orphans`
6. **Auf allen Geräten die Seite neu laden.** Offene Tabs arbeiten sonst mit den alten Skripten weiter.

Neue Passwörter müssen ab jetzt mindestens 8 Zeichen haben, bestehende bleiben gültig.


Backup und Wiederherstellung:
-
Sichern:

```
docker compose exec -T db pg_dump -U doku -d doku -Fc > einsatzdoku_$(date +%F).dump
```

Wiederherstellen (**ersetzt den aktuellen Datenbestand**, auch mit Sicherungen aus älteren Versionen der Anwendung):

```
docker compose stop doku
docker compose exec -T db dropdb -U doku --force doku
docker compose exec -T db createdb -U doku doku
docker compose exec -T db pg_restore -U doku -d doku < einsatzdoku_JJJJ-MM-TT.dump
docker compose start doku
```

Beim Start wird eine ältere Sicherung automatisch auf den aktuellen Stand gebracht.

Die Dateien enthalten personenbezogene Daten und sollten geschützt und nicht nur auf dem Server selbst liegen.


Andere PostgreSQL-Version:
-
Unterstützt wird PostgreSQL 18. Ältere Versionen speichern ihre Daten außerhalb des Volumes `elwdb`, deshalb ziehen die
Daten über eine Sicherung um:

1. Mit der **alten** `compose.yml`: Backup erstellen (siehe oben) und prüfen, dass die Datei nicht leer ist
2. `docker compose down` (**ohne** `-v`, dann bleiben die alten Daten zusätzlich erhalten)
3. `.env` und neue `compose.yml` anlegen, dann nur die Datenbank starten: `docker compose up -d --wait db`
4. Sicherung einspielen, siehe "Wiederherstellen"; `docker compose stop doku` und `start doku` entfallen
5. `docker compose up -d --remove-orphans`


Entwicklung:
-
Benötigt wird Python 3.14. Ohne weitere Angaben wird eine SQLite-Datei (`db.sqlite3`) verwendet.

```
python3 -m venv venv && . venv/bin/activate
pip install -r requirements.txt
export DJANGO_SECRET=entwicklung DJANGO_DEBUG=True
python manage.py migrate
python manage.py runserver
```

Tests: `python manage.py test --parallel`

Die Browsertests laufen nur mit PostgreSQL und zusätzlich installiertem Playwright, siehe [AGENTS.md](AGENTS.md).

Hinweise für die Arbeit am Code (auch für KI-Werkzeuge) stehen in [AGENTS.md](AGENTS.md).

Basierend auf Python Django


Lizenz: MIT
