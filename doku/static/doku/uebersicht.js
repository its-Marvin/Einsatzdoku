/*
 * Einsatzübersicht: eine Abfrage alle fünf Sekunden für die aktiven Einsätze
 * und die Jahresliste. Beendete Einsätze werden je Jahr erst beim Aufklappen
 * geladen.
 */
import {ladeJson} from './api.js';
import {zeigeStatus} from './status.js';
import {anmeldeHinweis, schliesse} from './toast.js';
// Registriert das Absenden der Formulare per fetch
import './formulare.js';
// Fehlt diese Datei, soll die Startwarnung stehen bleiben (_status.html)
import './basis.js';

const INTERVALL = 5000;

const wurzel = document.getElementById('uebersicht');
const aktivListe = document.getElementById('aktive-einsaetze');
const aktivLeer = document.getElementById('aktive-leer');
const archiv = document.getElementById('archiv');
const archivLeer = document.getElementById('archiv-leer');

const datumsformat = new Intl.DateTimeFormat('de-DE', {
    day: '2-digit', month: '2-digit', year: 'numeric', hour: '2-digit', minute: '2-digit', timeZone: 'Europe/Berlin'
});

let etag = null;
let stand = null;
let uhr = null;
let laeuft = false;
let abgemeldet = false;
let zustand = 'verbinde';
// Zählt, wie oft die Seite in den Hintergrund ging
let pausen = 0;
const jahre = new Map();

function neu(tag, klasse, text) {
    const element = document.createElement(tag);
    if (klasse) {
        element.className = klasse;
    }
    if (text) {
        element.textContent = text;
    }
    return element;
}

function zeitpunkt(iso) {
    return datumsformat.format(new Date(iso)).replace(',', '') + ' Uhr';
}

function eintrag(einsatz) {
    const aktiv = !einsatz.ende;
    const li = neu('li', aktiv ? 'Wichtig' : '');
    const link = neu('a');
    link.href = '/' + einsatz.nummer;
    const zeile = neu('span', 'Einsatzzeile');
    zeile.append(
        neu('span', '', (einsatz.adresse ? einsatz.adresse + ' in ' : '') + einsatz.ort
            + (aktiv && einsatz.extNummer ? ' (#' + einsatz.extNummer + ')' : '')),
        neu('b', '', einsatz.stichwort));
    link.append(zeile);
    if (aktiv) {
        link.append(neu('small', '', 'seit ' + zeitpunkt(einsatz.start)));
    } else {
        if (einsatz.extNummer) {
            link.append(neu('small', '', 'Einsatz-Nr: ' + einsatz.extNummer));
        }
        link.append(neu('small', '', 'Von: ' + zeitpunkt(einsatz.start)),
            neu('small', '', 'Bis: ' + zeitpunkt(einsatz.ende)));
    }
    li.append(link);
    return li;
}

/* Liste ersetzen, ohne den Tastaturfokus auf einem Eintrag zu verlieren */
function fuellen(liste, einsaetze) {
    const fokus = liste.contains(document.activeElement) ? document.activeElement.getAttribute('href') : null;
    liste.replaceChildren(...einsaetze.map(eintrag));
    const link = fokus && liste.querySelector('a[href="' + fokus + '"]');
    if (link) {
        link.focus();
    }
}

// ---------------------------------------------------------------------------
// Beendete Einsätze je Jahr
// ---------------------------------------------------------------------------
async function jahrLaden(jahr, eintragJahr) {
    eintragJahr.veraltet = false;
    if (!eintragJahr.etag) {
        eintragJahr.hinweis.textContent = 'Wird geladen …';
        eintragJahr.hinweis.hidden = false;
    }
    const ergebnis = await ladeJson(wurzel.dataset.archivUrl.replace('/0?', '/' + jahr + '?'), eintragJahr.etag);
    if (ergebnis.status === 'neu') {
        eintragJahr.etag = ergebnis.etag;
        fuellen(eintragJahr.liste, ergebnis.daten.einsaetze);
    }
    if (ergebnis.status === 'neu' || ergebnis.status === 'gleich') {
        eintragJahr.hinweis.hidden = true;
    } else {
        // Der nächste Takt versucht es erneut
        eintragJahr.veraltet = true;
        eintragJahr.hinweis.textContent = 'Konnte nicht geladen werden, wird erneut versucht.';
        eintragJahr.hinweis.hidden = false;
    }
}

function offeneJahreLaden() {
    jahre.forEach((eintragJahr, jahr) => {
        if (eintragJahr.element.open && eintragJahr.veraltet) {
            jahrLaden(jahr, eintragJahr);
        }
    });
}

function jahrErzeugen(jahr, offen) {
    const element = neu('details', 'Abschnitt');
    const titel = neu('summary');
    const liste = neu('ul', 'Einsatzliste');
    const hinweis = neu('p', 'Hinweis');
    titel.append(neu('h2', '', String(jahr)));
    hinweis.hidden = true;
    element.append(titel, hinweis, liste);
    element.open = offen;
    element.addEventListener('toggle', offeneJahreLaden);
    return {element, liste, hinweis, veraltet: true, etag: null};
}

function jahreAbgleichen(aktuelle) {
    const erstesLaden = jahre.size === 0;
    jahre.forEach((eintragJahr, jahr) => {
        if (!aktuelle.includes(jahr)) {
            eintragJahr.element.remove();
            jahre.delete(jahr);
        }
    });
    aktuelle.forEach((jahr, position) => {
        if (!jahre.has(jahr)) {
            jahre.set(jahr, jahrErzeugen(jahr, erstesLaden && position === 0));
        }
        const eintragJahr = jahre.get(jahr);
        // Die Übersicht hat sich geändert, also kann auch das Jahr neue Einträge haben
        eintragJahr.veraltet = true;
        if (archiv.children[position] !== eintragJahr.element) {
            archiv.insertBefore(eintragJahr.element, archiv.children[position] || null);
        }
    });
    archivLeer.hidden = aktuelle.length > 0;
}

// ---------------------------------------------------------------------------
/* Im Hintergrund ruht die Abfrage: danach gilt der Stand erst nach der ersten Antwort als aktuell */
function statusSetzen(neu) {
    zustand = document.hidden && neu === 'live' ? 'verbinde' : neu;
    zeigeStatus({zustand, stand});
}

async function laden() {
    const beginn = pausen;
    const ergebnis = await ladeJson(wurzel.dataset.listeUrl, etag);
    if (ergebnis.status === 'neu') {
        etag = ergebnis.etag;
        fuellen(aktivListe, ergebnis.daten.aktiv);
        aktivLeer.textContent = 'Zurzeit keine aktiven Einträge.';
        aktivLeer.hidden = ergebnis.daten.aktiv.length > 0;
        jahreAbgleichen(ergebnis.daten.jahre);
    }
    if (ergebnis.status === 'neu' || ergebnis.status === 'gleich') {
        stand = new Date();
        if (abgemeldet) {
            abgemeldet = false;
            schliesse('anmeldung');
        }
        // Vor einer Pause angefragt: sagt nichts über die Zeit seitdem
        statusSetzen(beginn === pausen ? 'live' : 'verbinde');
        offeneJahreLaden();
    } else if (ergebnis.status === 'abgemeldet') {
        if (!abgemeldet) {
            abgemeldet = true;
            anmeldeHinweis(ergebnis.login);
        }
        statusSetzen('abgemeldet');
    } else {
        statusSetzen('unterbrochen');
        if (!stand) {
            aktivLeer.textContent = 'Die Übersicht konnte nicht geladen werden, wird erneut versucht.';
        }
    }
}

async function takten() {
    window.clearTimeout(uhr);
    if (document.hidden || laeuft) {
        return;
    }
    laeuft = true;
    const beginn = pausen;
    await laden();
    laeuft = false;
    uhr = window.setTimeout(takten, beginn === pausen ? INTERVALL : 0);
}

document.addEventListener('visibilitychange', () => {
    if (document.hidden) {
        pausen += 1;
    }
    statusSetzen(zustand);
    takten();
});
window.addEventListener('online', takten);
// Schaltet die Warnung ab, dass die Live-Ansicht nicht läuft (_status.html)
document.documentElement.classList.add('live-bereit');
takten();
