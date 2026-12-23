# AGENTS.md

Guide for AI coding agents (and new developers) working on Einsatzdoku.

## What this is

A browser-based incident log for German volunteer fire brigades, used in the command vehicle (Einsatzleitwagen) during real incidents. Several people type and watch at the same time on laptops, tablets and wall displays, often on a poor mobile connection.

What that means for every change:

- **Never lose or falsify an entry.** A failed save must be visible and the typed text must stay. Meldungen are a legal record: they are append-only and get no edit or delete feature.
- **Wrong numbers are dangerous.** Strength totals (Stärke) tell the commander how many people are on site.
- **It has to keep running.** Prefer a loud warning over refusing to start.
- **It must work offline from the internet.** No CDNs, no external fonts or scripts.

## Vocabulary

Code, database and UI are German. Keep it that way.

| Term | Meaning |
|------|---------|
| Einsatz | Incident. `Nummer` is the internal key, `extNummer` the official number, `Ende` set = closed |
| Training | An Einsatz in training mode, listed separately, otherwise identical |
| Meldung | Timestamped log entry with author. `Wichtig` = important |
| Stichwort | Alarm keyword, e.g. "B3" |
| Ort | Place, primary key `PLZ`. **PLZ 0 is the special "Freitext" place**; the text is then in `OrtFrei` |
| Fahrzeuge / Fahrzeug | Master data of vehicles / a vehicle deployed in one Einsatz (note the plural/singular) |
| Zug / ZugExtra | Own platoon (master data) / external unit entered by hand for one Einsatz |
| Besatzung "0/1/8" | Strength: Zugführer / Gruppenführer / Mannschaft |
| Atemschutz, AGT | Number of breathing apparatus wearers |
| Aufgabe | Note or to-do of an Einsatz ("Notizen und Aufgaben"). A working aid: can be edited and ticked off, not in the PDF. Not a Meldung |
| ÖEL (`oel`) | Local command view: many small sites within one large Einsatz |
| Einsatzstelle, Einheit, Notiz | Site, unit it is assigned to, note on a site (only in ÖEL) |

## Layout

```
einsatzdoku/          Project: settings, env vars (env.py), static storage, ASGI middleware, startup checks
doku/models.py        Models, and the signals that raise the revision counter
doku/views.py         All views, grouped by section comments
doku/zugriff.py       Access decorators and error answers. Read this first
doku/live.py          One watcher per process that feeds all live connections
doku/anmeldung.py     Login with throttling
doku/pdf.py           PDF export (ReportLab)
doku/tests.py         Feature tests
doku/test_absicherung.py  Security, concurrency and robustness tests
doku/test_browser.py  Browser tests with delayed and lost replies (Playwright)
doku/static/doku/     JavaScript modules and CSS, no build step
doku/templates/doku/  Pages; einsatz.html = links + mitte + rechts
templates/            Login, password and error pages
```

## Commands

```bash
python3 -m venv venv && . venv/bin/activate && pip install -r requirements.txt
export DJANGO_SECRET=dev DJANGO_DEBUG=True      # DJANGO_SECRET is mandatory, even for tests
python manage.py migrate && python manage.py runserver
python manage.py test --parallel                # a few seconds
python manage.py makemigrations --check --dry-run
```

Run the tests on Postgres too when you touch writes, locking or field sizes. SQLite ignores length limits and `ParallelTests` are skipped there:

```bash
docker run -d --rm --name edoku-pg -e POSTGRES_USER=doku -e POSTGRES_PASSWORD=test -p 127.0.0.1:55432:5432 postgres:18
DB_TYPE=POSTGRES DB_HOST=127.0.0.1 DB_PORT=55432 DB_USER=doku DB_PASSWORD=test DB_NAME=doku python manage.py test
```

The browser tests also need Postgres, plus `pip install -r requirements-dev.txt && playwright install chromium`. Without Playwright they are skipped, so check the number of skipped tests. `CHROMIUM=/path` uses an existing browser. Add one when you change how input is sent.

`DB_PATH` selects another SQLite file, so you do not have to touch the developer's `db.sqlite3`. All environment variables are listed in `.env.example` and `einsatzdoku/env.py`.

## How live sync works

1. Saving any model in `VERSIONIERTE_MODELLE` raises `EinsatzRevision.Version` through a signal.
2. `GET /<id>/events` (Server-Sent Events) sends only the new version number.
3. The browser then fetches `GET /<id>/state` (complete snapshot, ETag = version) and renders it. If the stream fails, it polls.

Consequences:

- **`QuerySet.update()`, `bulk_create()` and raw SQL skip the signal.** Other devices will not see the change unless you call `EinsatzRevision.bump(einsatz_id)`.
- A new model that belongs to an Einsatz goes into `VERSIONIERTE_MODELLE` and into `build_einsatz_state`.
- `build_einsatz_state` reads the version **before** the data. Do not reorder this.
- Saving master data (Zug, Ort, Stichwort, Fahrzeuge) raises the version of all running Einsätze.
- The stream sends a `ping` event every 10 seconds. The browser replaces a stream that stays silent.
- Live connections must not hold a database connection. `_events_pruefen` closes it on purpose.
- On Postgres, connections come from a pool of at most 20 (`settings.py`). Anything that keeps one blocks other users. `pool_pruefen` removes dead ones after a database restart; do not use `CONN_HEALTH_CHECKS` instead, the first request then hangs.
- No `GZipMiddleware`: it would buffer the stream. Use `@gzip_page` on single views.

## Rules for views

- Every view has exactly one access decorator from `zugriff.py`: `lesezugriff`, `nur_angemeldet` or `schreibzugriff`. `schreibzugriff` also enforces POST and opens the transaction.
- Exceptions without a decorator from there: `healthz` and `logo` (the logo is also on the login page).
- Anonymous reading depends on the setting `LesenOhneAnmeldung`. Involved persons, Aufgaben and the PDF always need a login. This also applies to JSON.
- Writes to an Einsatz start with `_offen(id)` (locks the row and rejects closed ones) or `_gesperrt(id)` (lock only). The lock is what prevents duplicates and lost updates between devices.
- Save with `_speichern(obj)`, not `obj.save()`, so length and range rules are checked. Use `update_fields` when changing single fields of an Einsatz.
- Report bad input with `raise Eingabefehler("German text for the user")`.
- Look up child objects through their Einsatz (`_objekt_im_einsatz`), never by primary key alone.
- When a user edits an existing value, the browser sends the value it started from as `Vorher`. If the stored value is different by now, reject the write and name the current value. Never overwrite silently. For a Stärke, `Vorher` is JSON with the displayed values by name, and a repeated send keeps the `Vorher` of the first attempt.
- Check for the end of the Einsatz only when there is something to write. Repeating an entry that is already stored is a success.
- Compare stored values trimmed: version 1.1 stored spaces at the edges. Names of external units also with single spaces (`_einheitlich`).
- An external unit is identified by the name on screen (`_externer_name`), e.g. "Zug 1 (extern)".
- Never read an empty number as 0. An empty AGT field is an error.
- The browser sends the user it was loaded for as `X-Benutzer`. `schreibzugriff` answers 409 if somebody else is logged in now.
- Writes answer JSON when the request has `X-Requested-With: fetch`, otherwise with a redirect.
- `Schluessel` is a UUID made by the browser. The same key with other content is an error, never a success (exception: an Aufgabe, its text may have been edited since). It makes retrying a Meldung or a new Einsatzstelle safe, also for a new Aufgabe. The browser keeps one key per content until a save is confirmed. Check the key before checking for the end of the Einsatz. A new Einsatz and ÖEL notes do not have one yet.

- The uploaded logo is stored in the database (`Logo`), not on disk: the container has no volume for uploads. `forms.logo_als_png` rewrites every image as PNG; never store or serve an upload unchanged, and no SVG.

## Rules for the frontend

- Content-Security-Policy is `script-src 'self'`: no inline scripts, no `onclick=`. Pass data through `data-*` attributes. Inline `style=` is allowed (colours come from the database).
- Never use `innerHTML` with data. Create elements and set `textContent`.
- Store raw text and escape on output only.
- Use plain `{% static %}`; file names are hashed in production, including ES module imports.
- A reply can arrive seconds later or never. After every `await senden(...)`, the user may have typed on, moved the focus or ticked something: check the current state, do not assume the old one. The loaded state can already be newer than the reply.
- One request per form at a time, the rest waits in a queue (`formulare.js`). An entry whose form already holds the next one moves into its own message (`Ausgelagert`) until it is confirmed or discarded. `data-ziel` names the fields that identify an entry (e.g. the vehicle): with the same target, newer input is a correction, not a second entry. `data-titel` is its name in messages.
- Never show "Live" before an answer to a request that was started after the page became visible again.
- Forms with class `js-live-form` or `js-eingabe` and fields with `data-live-field` are covered by the warning about unsaved input (`hatUngesendetes`). Give new inputs one of these.
- Do not infer the state of the Einsatz from forms being on the page; anonymous displays have none. `data-beendet` on `body` is the state at page load.
- A button in a message can be clicked much later. Check again on click, or close the message when it no longer applies.
- Every input needs a label or `aria-label`, and a `maxlength` that matches the model.
- `crypto.randomUUID()` is not available over plain HTTP, which many installations use.

## Migrations

The app migrates on container start, on installations nobody supervises. Migrations must work on existing data without questions, must not delete records, and must not change Meldungen.

## Deployment

One image (`dockerfile`) behind Traefik with PostgreSQL 18 (`compose.yml`), secrets in `.env`. Traefik has a fixed route in `compose.yml` and no access to Docker. Pushing a tag `v*` runs the tests and publishes to ghcr.io. The default version in `compose.yml` has to match the tag.
