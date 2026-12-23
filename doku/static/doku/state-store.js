/*
 * Zentraler Zustands-Store der Einsatz- und ÖEL-Ansicht.
 *
 * Der Server meldet über Server-Sent-Events (/<id>/events) nur, dass sich
 * etwas geändert hat. Daraufhin holt der Client den kompletten Snapshot
 * (/<id>/state). Fällt die SSE-Verbindung aus, wird abgefragt.
 *
 * Browser erlauben über HTTP/1.1 nur sechs Verbindungen je Server. Deshalb
 * wird der Stream geschlossen, solange der Tab im Hintergrund ist, und beim
 * Zurückkehren neu abgeglichen.
 */
import {ladeJson} from './api.js';
import {anmeldeHinweis, benutzerHinweis, schliesse} from './toast.js';

const ABFRAGE_INTERVALL = 3000;
// Auch bei offenem Stream regelmäßig prüfen: ein abgerissenes WLAN meldet der
// Browser sonst erst nach Minuten. Dank ETag kostet das fast nichts.
const KONTROLL_INTERVALL = 20000;
const MAX_WARTEZEIT = 30000;
// Der Server sendet alle zehn Sekunden ein Lebenszeichen (SSE_PING_INTERVAL)
const MAX_STILLE = 17000;
const STILLE_PRUEFEN = 2000;

const zuhoerer = new Set();
const statusZuhoerer = new Set();

let state = null;
let etag = null;
let quelle = null;
let quelleOffen = false;
let lebenszeichen = 0;
let gemeldeterBenutzer = null;
let abfrageUhr = null;
let stilleUhr = null;
let verbindungsUhr = null;
let wartezeit = 1000;
let laufend = null;
let nochmal = false;
let stand = null;
let zustand = 'verbinde';
// Zählt, wie oft die Seite in den Hintergrund ging
let pausen = 0;

export function getEinsatzId() {
    return document.body.dataset.einsatzId || null;
}

export function getState() {
    return state;
}

function aufrufen(funktion, wert) {
    try {
        funktion(wert);
    } catch (err) {
        console.error('Fehler beim Aktualisieren der Ansicht', err);
    }
}

export function subscribe(funktion) {
    zuhoerer.add(funktion);
    if (state) {
        aufrufen(funktion, state);
    }
}

export function subscribeStatus(funktion) {
    statusZuhoerer.add(funktion);
    aufrufen(funktion, {zustand, stand});
}

function statusSetzen(neu) {
    // Im Hintergrund ruht der Abgleich. Beim Zurückkehren gilt der Stand erst
    // nach der ersten Antwort wieder als aktuell, vielleicht im Funkloch
    zustand = document.hidden && (neu === 'live' || neu === 'abfrage') ? 'verbinde' : neu;
    statusZuhoerer.forEach(funktion => aufrufen(funktion, {zustand, stand}));
}

function abgemeldet(login) {
    if (zustand !== 'abgemeldet') {
        anmeldeHinweis(login);
    }
    streamSchliessen();
    statusSetzen('abgemeldet');
}

async function einmalLaden() {
    const beginn = pausen;
    const ergebnis = await ladeJson('/' + getEinsatzId() + '/state', etag);
    if (ergebnis.status === 'abgemeldet') {
        abgemeldet(ergebnis.login);
        return;
    }
    if (ergebnis.status === 'fehler') {
        streamSchliessen();
        statusSetzen('unterbrochen');
        verbindenPlanen();
        return;
    }
    if (ergebnis.status === 'neu') {
        // Sitzung abgelaufen, aber Lesen ohne Anmeldung ist erlaubt: der Server
        // liefert dann einen gekürzten Stand, der hier nicht hingehört
        const erwartet = document.body.dataset.benutzer;
        const benutzer = ergebnis.daten.benutzer;
        if (erwartet && !benutzer) {
            abgemeldet(null);
            return;
        }
        if (erwartet && String(benutzer.pk) !== erwartet && gemeldeterBenutzer !== benutzer.pk) {
            gemeldeterBenutzer = benutzer.pk;
            benutzerHinweis(benutzer);
        }
        const geaendert = !state || ergebnis.daten.version !== state.version;
        state = ergebnis.daten;
        etag = ergebnis.etag;
        if (geaendert) {
            zuhoerer.forEach(funktion => aufrufen(funktion, state));
        }
    }
    if (state && state.benutzer && String(state.benutzer.pk) === document.body.dataset.benutzer) {
        // Wieder (oder noch) der Benutzer, für den die Seite geladen wurde
        gemeldeterBenutzer = null;
        schliesse('benutzer');
    }
    if (zustand === 'abgemeldet') {
        schliesse('anmeldung');
        // Beim Ablauf der Anmeldung wurde der Stream geschlossen
        verbindenPlanen();
    }
    stand = new Date();
    // Vor einer Pause angefragt: sagt nichts über die Zeit seitdem
    statusSetzen(beginn !== pausen ? 'verbinde' : quelleOffen ? 'live' : 'abfrage');
}

/*
 * Lädt den aktuellen Stand. Trifft während einer laufenden Abfrage eine
 * weitere Änderung ein, wird danach noch einmal geladen - die laufende
 * Antwort muss die Änderung ja noch nicht enthalten.
 */
export function refresh() {
    if (!getEinsatzId()) {
        return Promise.resolve();
    }
    if (laufend) {
        nochmal = true;
        return laufend;
    }
    laufend = (async () => {
        do {
            nochmal = false;
            await einmalLaden();
        } while (nochmal);
    })().finally(() => {
        laufend = null;
    });
    return laufend;
}

function abfrageTakten() {
    window.clearTimeout(abfrageUhr);
    if (!document.hidden) {
        abfrageUhr = window.setTimeout(() => refresh().finally(abfrageTakten),
            quelleOffen ? KONTROLL_INTERVALL : ABFRAGE_INTERVALL);
    }
}

/* Verbindung steht, liefert aber nichts mehr: bis zum Beweis des Gegenteils ein Funkloch */
function stillePruefen() {
    if (Date.now() - lebenszeichen > MAX_STILLE) {
        streamSchliessen();
        statusSetzen('unterbrochen');
        verbindenPlanen();
        refresh();
    }
}

function streamSchliessen() {
    window.clearInterval(stilleUhr);
    if (quelle) {
        quelle.close();
        quelle = null;
    }
    if (quelleOffen) {
        quelleOffen = false;
        abfrageTakten();
    }
}

function verbindenPlanen() {
    if (verbindungsUhr !== null || document.hidden) {
        return;
    }
    // Zufälliger Anteil, damit nach einem Serverneustart nicht alle Geräte
    // gleichzeitig zurückkommen
    const dauer = wartezeit * (0.5 + Math.random() / 2);
    wartezeit = Math.min(wartezeit * 2, MAX_WARTEZEIT);
    verbindungsUhr = window.setTimeout(() => {
        verbindungsUhr = null;
        verbinden();
    }, dauer);
}

function verbinden() {
    if (!('EventSource' in window) || quelle || document.hidden) {
        return;
    }
    if (zustand === 'abgemeldet') {
        // Die Abfrage läuft weiter und bemerkt die Neuanmeldung
        verbindenPlanen();
        return;
    }
    const neu = new EventSource('/' + getEinsatzId() + '/events?version=' + (state ? state.version : 0));
    quelle = neu;
    const lebt = () => { lebenszeichen = Date.now(); };
    neu.addEventListener('ping', lebt);
    neu.onopen = () => {
        quelleOffen = true;
        lebt();
        window.clearInterval(stilleUhr);
        stilleUhr = window.setInterval(stillePruefen, STILLE_PRUEFEN);
        wartezeit = 1000;
        abfrageTakten();
        // Zwischen letztem Stand und Verbindungsaufbau kann etwas passiert sein
        refresh();
    };
    neu.addEventListener('change', event => {
        lebt();
        if (!state || JSON.parse(event.data).version !== state.version) {
            refresh();
        }
    });
    neu.onerror = () => {
        if (quelle !== neu) {
            return;
        }
        streamSchliessen();
        verbindenPlanen();
        // Klärt sofort, ob nur der Stream oder die ganze Verbindung weg ist
        refresh();
    };
}

function fortsetzen() {
    window.clearTimeout(verbindungsUhr);
    verbindungsUhr = null;
    wartezeit = 1000;
    refresh().finally(() => {
        verbinden();
        abfrageTakten();
    });
}

function pausieren() {
    pausen += 1;
    streamSchliessen();
    window.clearTimeout(abfrageUhr);
    window.clearTimeout(verbindungsUhr);
    verbindungsUhr = null;
    statusSetzen(zustand);
}

/* Schaltet die Warnung ab, dass die Live-Ansicht nicht läuft (_status.html) */
export function start() {
    document.documentElement.classList.add('live-bereit');
    document.addEventListener('visibilitychange', () => {
        if (document.hidden) {
            pausieren();
        } else {
            fortsetzen();
        }
    });
    window.addEventListener('online', fortsetzen);
    window.addEventListener('offline', () => {
        streamSchliessen();
        statusSetzen('unterbrochen');
    });
    fortsetzen();
}
