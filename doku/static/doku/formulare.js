/*
 * Eingaben per fetch speichern. Grundsatz: Eine Eingabe verschwindet erst,
 * wenn der Server sie bestätigt hat, und jeder Fehler wird mit Grund
 * angezeigt.
 */
import {senden} from './api.js';
import {toast, schliesse, anmeldeHinweis} from './toast.js';
import {refresh, getState, subscribe} from './state-store.js';

// ---------------------------------------------------------------------------
// Eindeutiger Schlüssel je Eintrag: verhindert Dubletten, wenn nach einer
// verlorenen Antwort erneut abgeschickt wird
// ---------------------------------------------------------------------------
function neueUuid() {
    // crypto.randomUUID gibt es nur über HTTPS, getRandomValues immer
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    bytes[6] = (bytes[6] & 0x0f) | 0x40;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    const hex = Array.from(bytes, zahl => zahl.toString(16).padStart(2, '0')).join('');
    return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join('-');
}

/* Eingaben eines Formulars als Vergleichstext, ohne technische Felder */
function inhaltVon(form) {
    return JSON.stringify(Array.from(new FormData(form))
        .filter(([name]) => name !== 'Schluessel' && name !== 'csrfmiddlewaretoken'));
}

function schluesselSetzen(form) {
    const feld = form.elements.Schluessel;
    if (!feld) {
        return;
    }
    // Gleicher Inhalt = Wiederholung desselben Eintrags, geänderter Inhalt =
    // neuer Eintrag. Sonst würde ein korrigierter Text als Dublette verworfen.
    const inhalt = inhaltVon(form);
    if (!feld.value || form.dataset.letzterInhalt !== inhalt) {
        feld.value = neueUuid();
        form.dataset.letzterInhalt = inhalt;
    }
}

// ---------------------------------------------------------------------------
// Formulare
// ---------------------------------------------------------------------------
async function formularAbsenden(form) {
    if (form.dataset.sendet) {
        return;
    }
    const kennung = 'form-' + form.name;
    const knoepfe = form.querySelectorAll('input[type=submit]');
    const hatteFokus = form.contains(document.activeElement);
    schluesselSetzen(form);
    const daten = new FormData(form);
    const gesendet = inhaltVon(form);
    form.dataset.sendet = '1';
    knoepfe.forEach(knopf => { knopf.disabled = true; });

    const ergebnis = await senden(form.action, daten);

    delete form.dataset.sendet;
    knoepfe.forEach(knopf => { knopf.disabled = false; });

    if (ergebnis.status === 'ok') {
        schliesse(kennung);
        if (ergebnis.daten.redirect) {
            window.location.href = ergebnis.daten.redirect;
            return;
        }
        if (form.elements.Schluessel) {
            form.elements.Schluessel.value = '';
        }
        // Bei langsamer Verbindung tippt man oft schon den nächsten Eintrag
        if (inhaltVon(form) === gesendet) {
            form.reset();
        }
        // Bereit für den nächsten Eintrag
        const erstesFeld = form.querySelector('[data-erstes-feld]');
        if (erstesFeld && hatteFokus) {
            erstesFeld.focus();
        }
    } else if (ergebnis.status === 'abgemeldet') {
        anmeldeHinweis(ergebnis.login);
        return;
    } else if (ergebnis.status === 'abgelehnt') {
        toast(ergebnis.text, {art: 'fehler', schluessel: kennung});
    } else {
        toast('Keine Antwort vom Server. ' + (form.dataset.unklar
            || 'Es ist unklar, ob die Eingabe gespeichert wurde. Erneutes Absenden ist unschädlich.'),
        {art: 'fehler', schluessel: kennung});
    }
    refresh();
}

document.addEventListener('submit', event => {
    if (event.target.matches('form.js-live-form')) {
        event.preventDefault();
        formularAbsenden(event.target);
    }
});

// ---------------------------------------------------------------------------
// Einzelfelder der Grunddaten
// ---------------------------------------------------------------------------
const FELDER = {extENr: 'extNummer', einsatzleiter: 'Einsatzleiter', adresse: 'Adresse'};
const BESTAETIGUNG = 3000;

function feldHinweis(feld, text, {fehler = false, nochmal = false} = {}) {
    let hinweis = document.getElementById(feld.id + '-hinweis');
    if (!hinweis) {
        hinweis = document.createElement('p');
        hinweis.id = feld.id + '-hinweis';
        hinweis.setAttribute('role', 'status');
        feld.after(hinweis);
        feld.setAttribute('aria-describedby', hinweis.id);
    }
    hinweis.className = 'Feldhinweis' + (fehler ? ' Fehler' : '');
    hinweis.textContent = text;
    hinweis.hidden = !text;
    if (fehler) {
        feld.setAttribute('aria-invalid', 'true');
    } else {
        feld.removeAttribute('aria-invalid');
    }
    if (nochmal) {
        const knopf = document.createElement('button');
        knopf.type = 'button';
        knopf.textContent = 'Erneut speichern';
        knopf.addEventListener('click', () => feldSpeichern(feld));
        hinweis.append(' ', knopf);
    }
}

async function feldSpeichern(feld) {
    feld.dataset.offen = '1';
    if (!feld.checkValidity()) {
        feldHinweis(feld, 'Nicht gespeichert: ' + (feld.title || feld.validationMessage), {fehler: true});
        return;
    }
    // Pro Feld nur eine Anfrage gleichzeitig, sonst könnte eine ältere
    // Eingabe die neuere überholen
    if (feld.dataset.sendet) {
        feld.dataset.nochmal = '1';
        return;
    }
    const wert = feld.value;
    feld.dataset.sendet = '1';
    const ergebnis = await senden(feld.dataset.liveField, [[feld.name, wert]]);
    delete feld.dataset.sendet;

    if (feld.dataset.nochmal) {
        delete feld.dataset.nochmal;
        feldSpeichern(feld);
        return;
    }
    if (ergebnis.status === 'ok') {
        await refresh();
        if (feld.value === wert) {
            delete feld.dataset.offen;
        }
        feldHinweis(feld, 'Gespeichert');
        window.setTimeout(() => {
            if (!feld.hasAttribute('aria-invalid')) {
                feldHinweis(feld, '');
            }
        }, BESTAETIGUNG);
    } else if (ergebnis.status === 'abgemeldet') {
        feldHinweis(feld, 'Nicht gespeichert: Anmeldung abgelaufen.', {fehler: true, nochmal: true});
        anmeldeHinweis(ergebnis.login);
    } else if (ergebnis.status === 'abgelehnt') {
        feldHinweis(feld, 'Nicht gespeichert: ' + ergebnis.text, {fehler: true});
    } else {
        feldHinweis(feld, 'Keine Antwort vom Server, vermutlich nicht gespeichert.', {fehler: true, nochmal: true});
    }
}

/* Eingaben anderer Geräte übernehmen, aber nie über Ungespeichertes schreiben */
function felderAbgleichen() {
    const state = getState();
    if (!state) {
        return;
    }
    document.querySelectorAll('[data-live-field]').forEach(feld => {
        const wert = String(state.einsatz[FELDER[feld.name]] ?? '');
        if (!feld.dataset.offen && document.activeElement !== feld && feld.value !== wert) {
            feld.value = wert;
        }
    });
}

function initFelder() {
    document.querySelectorAll('[data-live-field]').forEach(feld => {
        let vorher = feld.value;
        feld.addEventListener('focus', () => { vorher = feld.value; });
        feld.addEventListener('input', () => {
            if ('numericOnly' in feld.dataset && /[^0-9]/.test(feld.value)) {
                feld.value = feld.value.replace(/[^0-9]/g, '');
            }
            feld.dataset.offen = '1';
        });
        feld.addEventListener('change', () => feldSpeichern(feld));
        feld.addEventListener('keydown', event => {
            // Nach einem Fehlschlag löst Enter kein change-Ereignis mehr aus
            if (event.key === 'Enter' && feld.hasAttribute('aria-invalid')) {
                event.preventDefault();
                feldSpeichern(feld);
            }
        });
        feld.addEventListener('blur', () => {
            // Getippt und wieder zurückgenommen: es gibt nichts zu speichern
            if (feld.value === vorher && !feld.dataset.sendet && !feld.hasAttribute('aria-invalid')) {
                delete feld.dataset.offen;
            }
            felderAbgleichen();
        });
    });
    subscribe(felderAbgleichen);
}

// ---------------------------------------------------------------------------
// Einsatzende, ausgelöst durch ein anderes Gerät
// ---------------------------------------------------------------------------
function hatUngesendetes() {
    const formulare = Array.from(document.querySelectorAll('form.js-live-form'));
    return document.querySelector('[data-live-field][data-offen]') !== null || formulare.some(form =>
        form.dataset.sendet || Array.from(form.elements).some(feld =>
            feld.matches('textarea, input:not([type=hidden]):not([type=submit]):not([type=checkbox])')
            && feld.value !== feld.defaultValue));
}

let warBeendet = null;

function einsatzendePruefen(state) {
    const beendet = Boolean(state.einsatz.Ende);
    const geradeBeendet = warBeendet === false && beendet;
    warBeendet = beendet;
    if (!geradeBeendet) {
        return;
    }
    if (!hatUngesendetes()) {
        window.location.reload();
        return;
    }
    toast('Der Einsatz wurde beendet, weitere Eingaben sind nicht mehr möglich. Noch nicht gesendeter Text bleibt bis zum Neuladen sichtbar.', {
        art: 'fehler',
        schluessel: 'einsatzende',
        aktion: {text: 'Seite neu laden', klick: () => window.location.reload()}
    });
}

export function initEingaben() {
    initFelder();
    subscribe(einsatzendePruefen);
}
