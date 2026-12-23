/*
 * Netzwerkzugriffe mit einheitlichem Ergebnis.
 *
 * Wichtig ist die Unterscheidung zwischen "abgelehnt" (der Server hat sicher
 * nichts gespeichert) und "unklar" (die Antwort ging verloren - die Eingabe
 * kann gespeichert sein oder auch nicht).
 */
const ZEITLIMIT = 15000;
// Grenze der Browser für Anfragen, die das Verlassen der Seite überdauern
const MAX_KEEPALIVE = 60000;

const laufend = new Set();

function csrfToken() {
    // Der Cookie ist aktueller als das Formularfeld, z.B. nach einer
    // Neuanmeldung in einem anderen Tab
    const treffer = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
    if (treffer) {
        return treffer[1];
    }
    const feld = document.querySelector('[name=csrfmiddlewaretoken]');
    return feld ? feld.value : '';
}

/* fetch mit Zeitlimit, das auch das Lesen des Inhalts umfasst */
export async function anfragen(url, optionen) {
    const abbruch = new AbortController();
    const uhr = window.setTimeout(() => abbruch.abort(), ZEITLIMIT);
    try {
        const antwort = await fetch(url, {credentials: 'same-origin', signal: abbruch.signal, ...optionen});
        return {antwort, text: await antwort.text()};
    } finally {
        window.clearTimeout(uhr);
    }
}

function alsJson(text) {
    try {
        const daten = JSON.parse(text);
        return daten && typeof daten === 'object' ? daten : null;
    } catch (err) {
        return null;
    }
}

/*
 * GET mit ETag. Ergebnis: {status: 'neu', daten, etag} | {status: 'gleich'}
 * | {status: 'abgemeldet', login} | {status: 'fehler'}
 */
export async function ladeJson(url, etag = null) {
    const kopf = {'Accept': 'application/json', 'X-Requested-With': 'fetch'};
    if (etag) {
        kopf['If-None-Match'] = etag;
    }
    try {
        const {antwort, text} = await anfragen(url, {headers: kopf, cache: 'no-store'});
        if (antwort.status === 304) {
            return {status: 'gleich'};
        }
        const daten = alsJson(text);
        if (antwort.status === 401) {
            return {status: 'abgemeldet', login: daten && daten.login};
        }
        if (!antwort.ok || !daten) {
            return {status: 'fehler'};
        }
        return {status: 'neu', daten, etag: antwort.headers.get('ETag')};
    } catch (err) {
        return {status: 'fehler'};
    }
}

/*
 * POST. Ergebnis: {status: 'ok', daten} | {status: 'abgelehnt', text}
 * | {status: 'abgemeldet', login} | {status: 'benutzerwechsel', benutzer}
 * | {status: 'unklar'}
 */
export function senden(url, felder) {
    const versand = uebertragen(url, felder);
    laufend.add(versand);
    versand.finally(() => laufend.delete(versand));
    return versand;
}

export function wirdGesendet() {
    return laufend.size > 0;
}

/* Wartet, bis alle begonnenen Übertragungen beantwortet und ausgewertet sind */
export async function alleGesendet() {
    while (laufend.size) {
        await Promise.allSettled(laufend);
        await new Promise(fertig => window.setTimeout(fertig, 0));
    }
}

async function uebertragen(url, felder) {
    const inhalt = new URLSearchParams();
    for (const [name, wert] of felder) {
        // Das Token steht im Kopf; das Formularfeld hätte sonst Vorrang
        if (name !== 'csrfmiddlewaretoken') {
            inhalt.append(name, wert);
        }
    }
    const kopf = {
        'X-CSRFToken': csrfToken(),
        'X-Requested-With': 'fetch',
        'Accept': 'application/json'
    };
    // Für wen die Seite geladen wurde; der Server lehnt ab, wenn inzwischen
    // jemand anderes angemeldet ist
    if (document.body.dataset.benutzer) {
        kopf['X-Benutzer'] = document.body.dataset.benutzer;
    }
    let antwort;
    let daten;
    try {
        const ergebnis = await anfragen(url, {
            method: 'POST',
            body: inhalt,
            headers: kopf,
            keepalive: inhalt.toString().length < MAX_KEEPALIVE
        });
        antwort = ergebnis.antwort;
        daten = alsJson(ergebnis.text);
    } catch (err) {
        return {status: 'unklar'};
    }
    if (antwort.status === 401) {
        return {status: 'abgemeldet', login: daten && daten.login};
    }
    if (antwort.status === 409 && daten && daten.benutzer) {
        return {status: 'benutzerwechsel', benutzer: daten.benutzer};
    }
    if (antwort.ok && daten && daten.ok) {
        return {status: 'ok', daten};
    }
    // 400 ohne JSON: die Sitzung endete während der Anfrage, z.B. durch Abmelden
    // in einem anderen Tab. Der Eintrag kann trotzdem schon gespeichert sein
    if (antwort.status >= 500 || antwort.ok || (antwort.status === 400 && !daten)) {
        return {status: 'unklar'};
    }
    return {status: 'abgelehnt', daten: daten || {}, text: (daten && daten.error) || 'Die Eingabe konnte nicht gespeichert werden.'};
}
