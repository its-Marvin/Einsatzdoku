/*
 * Eingaben per fetch speichern. Grundsatz: Eine Eingabe verschwindet erst,
 * wenn der Server sie bestätigt hat, und jeder Fehler wird mit Grund
 * angezeigt.
 */
import {senden, alleGesendet, wirdGesendet} from './api.js';
import {toast, schliesse, anmeldeHinweis, benutzerHinweis} from './toast.js';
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

function schluesselLeeren(form) {
    if (form && form.elements.Schluessel) {
        form.elements.Schluessel.value = '';
    }
}

// Nur ein unberührt gebliebenes Formular ist eine Wiederholung. Wer etwas
// eintippt, meint einen neuen Eintrag, auch wenn am Ende derselbe Text dasteht
document.addEventListener('input', event => schluesselLeeren(event.target.form));

// ---------------------------------------------------------------------------
// Nicht gespeicherte Eingaben
// ---------------------------------------------------------------------------
const TEXTFELDER = 'textarea, input:not([type=hidden]):not([type=submit]):not([type=checkbox])';
let verlassen = false;

function ungesendeteFelder() {
    const felder = Array.from(document.querySelectorAll('[data-live-field][data-offen]'));
    document.querySelectorAll('form.js-live-form, form.js-eingabe').forEach(form => {
        felder.push(...Array.from(form.elements).filter(feld =>
            feld.matches(TEXTFELDER) && feld.value.trim() !== feld.defaultValue.trim()));
    });
    return felder;
}

export function hatUngesendetes() {
    return wirdGesendet() || ungesendeteFelder().length > 0;
}

window.addEventListener('beforeunload', event => {
    if (!verlassen && hatUngesendetes()) {
        event.preventDefault();
        event.returnValue = '';
    }
});

function weiterZu(adresse) {
    verlassen = true;
    window.location.href = adresse;
}

// ---------------------------------------------------------------------------
// Rückmeldungen
// ---------------------------------------------------------------------------
/* Zeigt an, warum nicht gespeichert wurde */
export function fehlerMelden(ergebnis, kennung, unklar) {
    if (ergebnis.status === 'abgemeldet') {
        anmeldeHinweis(ergebnis.login);
    } else if (ergebnis.status === 'benutzerwechsel') {
        benutzerHinweis(ergebnis.benutzer);
    } else if (ergebnis.status === 'abgelehnt') {
        toast(ergebnis.text, {art: 'fehler', schluessel: kennung});
    } else {
        toast('Keine Antwort vom Server. ' + (unklar
            || 'Es ist unklar, ob die Eingabe gespeichert wurde. Erneutes Absenden ist unschädlich.'),
        {art: 'fehler', schluessel: kennung});
    }
}

/* Nach einem Erfolg sind ältere Fehlermeldungen zu dieser Eingabe überholt */
export function erfolgMelden(kennung) {
    schliesse(kennung);
    schliesse('anmeldung');
}

// ---------------------------------------------------------------------------
// Formulare
// ---------------------------------------------------------------------------
/* Eingaben eines Formulars als Vergleichstext, ohne technische Felder */
function inhaltVon(form) {
    return JSON.stringify(Array.from(new FormData(form))
        .filter(([name]) => name !== 'Schluessel' && name !== 'csrfmiddlewaretoken'));
}

/* In der ÖEL gibt es dasselbe Formular je Einsatzstelle */
function kennungVon(form) {
    const stelle = form.elements.Einsatzstelle;
    return ['form', form.name, form.getAttribute('action'), stelle ? stelle.value : ''].join('|');
}

function sperren(form, gesperrt) {
    form.querySelectorAll('input[type=submit]').forEach(knopf => { knopf.disabled = gesperrt; });
}

function aufraeumen(form, daten, gesendet) {
    schluesselLeeren(form);
    // Bei langsamer Verbindung tippt man oft schon den nächsten Eintrag
    if (inhaltVon(form) === gesendet) {
        form.reset();
        return;
    }
    // Ein Haken wie "Wichtig" galt dem gesendeten Eintrag, nicht dem nächsten
    form.querySelectorAll('input[type=checkbox]').forEach(haken => {
        if (daten.has(haken.name)) {
            haken.checked = haken.defaultChecked;
        }
    });
}

async function formularAbsenden(form) {
    if (form.dataset.sendet) {
        return;
    }
    const kennung = kennungVon(form);
    const hatteFokus = form.contains(document.activeElement);
    if (form.elements.Schluessel && !form.elements.Schluessel.value) {
        form.elements.Schluessel.value = neueUuid();
    }
    const daten = new FormData(form);
    const gesendet = inhaltVon(form);
    form.dataset.sendet = '1';
    sperren(form, true);

    const ergebnis = await senden(form.action, daten);

    delete form.dataset.sendet;
    sperren(form, false);

    if (ergebnis.status === 'ok') {
        erfolgMelden(kennung);
        if (ergebnis.daten.redirect && !(form.name === 'einsatzende' && hatUngesendetes())) {
            weiterZu(ergebnis.daten.redirect);
            return;
        }
        aufraeumen(form, daten, gesendet);
        // Bereit für den nächsten Eintrag - außer jemand tippt inzwischen woanders
        const erstesFeld = form.querySelector('[data-erstes-feld]');
        const aktiv = document.activeElement;
        if (erstesFeld && hatteFokus && (aktiv === document.body || form.contains(aktiv))) {
            erstesFeld.focus();
        }
    } else {
        if (ergebnis.status === 'abgelehnt') {
            schluesselLeeren(form);
        }
        fehlerMelden(ergebnis, kennung, form.dataset.unklar);
    }
    await refresh();
    if (form.name === 'einsatzende' && getState()) {
        einsatzendePruefen(getState());
    }
}

/* Nach dem Einsatzende geht nichts mehr: vorher alles andere abschließen */
async function einsatzBeenden(form, trotzdem = false) {
    if (form.dataset.wartet || form.dataset.sendet) {
        return;
    }
    const kennung = kennungVon(form);
    schliesse(kennung);
    form.dataset.wartet = '1';
    sperren(form, true);
    await alleGesendet();
    delete form.dataset.wartet;
    sperren(form, false);

    const offen = trotzdem ? [] : ungesendeteFelder();
    if (offen.length) {
        const namen = offen.map(feld => '„' + (feld.getAttribute('aria-label')
            || (feld.labels[0] ? feld.labels[0].textContent.replace(':', '') : feld.name)) + '“');
        toast('Der Einsatz ist noch nicht beendet. Diese Eingaben sind nicht gespeichert und wären danach verloren: '
            + Array.from(new Set(namen)).join(', ') + '.', {
            art: 'fehler',
            schluessel: kennung,
            aktion: {text: 'Trotzdem beenden', klick: () => einsatzBeenden(form, true)}
        });
        offen[0].focus();
        return;
    }
    formularAbsenden(form);
}

document.addEventListener('submit', event => {
    if (event.target.matches('form.js-live-form')) {
        event.preventDefault();
        if (event.target.name === 'einsatzende') {
            einsatzBeenden(event.target);
        } else {
            formularAbsenden(event.target);
        }
    }
});

/*
 * Kurze Notizen: Enter speichert, Umschalt+Enter beginnt eine neue Zeile.
 * Bildschirmtastaturen haben kein Umschalt+Enter, dort speichert der Knopf.
 */
const touchBedienung = window.matchMedia('(hover: none) and (pointer: coarse)');
document.addEventListener('keydown', event => {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing && !touchBedienung.matches
            && event.target.matches('[data-enter-sendet]')) {
        event.preventDefault();
        if (!event.repeat) {
            event.target.form.requestSubmit();
        }
    }
});

// ---------------------------------------------------------------------------
// Einzelfelder der Grunddaten. Kennzeichen am Feld:
//   data-offen   - enthält eine Eingabe, die der Server nicht bestätigt hat
//   data-wartet  - gespeichert als diese Version, der geladene Stand ist älter
// ---------------------------------------------------------------------------
const FELDER = {extENr: 'extNummer', einsatzleiter: 'Einsatzleiter', adresse: 'Adresse'};
const BESTAETIGUNG = 3000;

// Wert, von dem der Benutzer beim Bearbeiten ausgegangen ist
const basis = new WeakMap();
// Wert, dessen Speicherung unklar geblieben ist
const unklar = new WeakMap();

function feldHinweis(feld, text, {fehler = false, aktionen = []} = {}) {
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
    aktionen.forEach(aktion => {
        const knopf = document.createElement('button');
        knopf.type = 'button';
        knopf.textContent = aktion.text;
        knopf.addEventListener('click', aktion.klick);
        hinweis.append(' ', knopf);
    });
}

/* Zwei Geräte haben dasselbe Feld geändert: der Benutzer entscheidet */
function konfliktZeigen(feld, text, aktuell) {
    feldHinweis(feld, 'Nicht gespeichert: ' + text, {fehler: true, aktionen: [{
        text: 'Meine Eingabe speichern',
        klick: () => {
            basis.set(feld, aktuell);
            feldSpeichern(feld);
        }
    }, {
        text: 'Verwerfen',
        klick: () => {
            basis.set(feld, aktuell);
            feld.value = aktuell;
            delete feld.dataset.offen;
            feldHinweis(feld, '');
            felderAbgleichen();
        }
    }]});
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
    const ergebnis = await senden(feld.dataset.liveField, [[feld.name, wert], ['Vorher', basis.get(feld)]]);
    delete feld.dataset.sendet;

    const konflikt = ergebnis.status === 'abgelehnt' && 'aktuell' in ergebnis.daten;
    const nochmal = 'nochmal' in feld.dataset;
    delete feld.dataset.nochmal;
    if (ergebnis.status === 'ok') {
        basis.set(feld, wert);
        feld.dataset.wartet = ergebnis.daten.version;
        schliesse('anmeldung');
        if (feld.value === wert) {
            delete feld.dataset.offen;
        }
    } else if (ergebnis.status === 'unklar') {
        unklar.set(feld, wert.trim());
    } else if (konflikt && ergebnis.daten.aktuell === unklar.get(feld)) {
        // Der vermeintlich fremde Wert ist der eigene, dessen Bestätigung verloren ging
        unklar.delete(feld);
        basis.set(feld, ergebnis.daten.aktuell);
        feldSpeichern(feld);
        return;
    }
    if (nochmal) {
        feldSpeichern(feld);
        return;
    }

    const erneut = [{text: 'Erneut speichern', klick: () => feldSpeichern(feld)}];
    if (ergebnis.status === 'ok') {
        feldHinweis(feld, 'Gespeichert');
        window.setTimeout(() => {
            if (!feld.hasAttribute('aria-invalid')) {
                feldHinweis(feld, '');
            }
        }, BESTAETIGUNG);
        refresh();
    } else if (ergebnis.status === 'abgemeldet') {
        feldHinweis(feld, 'Nicht gespeichert: Anmeldung abgelaufen.', {fehler: true, aktionen: erneut});
        anmeldeHinweis(ergebnis.login);
    } else if (ergebnis.status === 'benutzerwechsel') {
        feldHinweis(feld, 'Nicht gespeichert: ' + ergebnis.benutzer.name + ' ist angemeldet.',
            {fehler: true, aktionen: erneut});
        benutzerHinweis(ergebnis.benutzer);
    } else if (konflikt) {
        konfliktZeigen(feld, ergebnis.text, ergebnis.daten.aktuell);
    } else if (ergebnis.status === 'abgelehnt') {
        feldHinweis(feld, 'Nicht gespeichert: ' + ergebnis.text, {fehler: true});
    } else {
        feldHinweis(feld, 'Keine Antwort vom Server, vermutlich nicht gespeichert.', {fehler: true, aktionen: erneut});
    }
}

/* Eingaben anderer Geräte übernehmen, aber nie über Ungespeichertes schreiben */
function felderAbgleichen() {
    const state = getState();
    if (!state) {
        return;
    }
    document.querySelectorAll('[data-live-field]').forEach(feld => {
        if (feld.dataset.offen || feld.dataset.sendet || state.version < Number(feld.dataset.wartet || 0)) {
            return;
        }
        delete feld.dataset.wartet;
        const wert = String(state.einsatz[FELDER[feld.name]] ?? '');
        basis.set(feld, wert);
        if (feld.value !== wert) {
            feld.value = wert;
        }
    });
}

function initFelder() {
    document.querySelectorAll('[data-live-field]').forEach(feld => {
        basis.set(feld, feld.defaultValue);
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
            if (feld.value === basis.get(feld) && !feld.dataset.sendet && !feld.hasAttribute('aria-invalid')) {
                delete feld.dataset.offen;
            }
            felderAbgleichen();
        });
        // Schon ausgefüllt, bevor dieses Skript geladen war
        if (feld.value !== feld.defaultValue) {
            feld.dataset.offen = '1';
            if (document.activeElement !== feld) {
                feldSpeichern(feld);
            }
        }
    });
    subscribe(felderAbgleichen);
}

// ---------------------------------------------------------------------------
// Einsatzende
// ---------------------------------------------------------------------------
let warBeendet = false;

function einsatzendePruefen(state) {
    const eigenes = document.forms.einsatzende;
    if (eigenes && eigenes.dataset.sendet) {
        // Auf diesem Gerät ausgelöst, die Antwort entscheidet über das Weitere
        return;
    }
    const beendet = Boolean(state.einsatz.Ende);
    // Eingabeformulare gibt es nur, wenn der Einsatz beim Laden der Seite noch lief
    const geradeBeendet = beendet && !warBeendet && document.querySelector('form.js-live-form') !== null;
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
        aktion: {text: 'Seite neu laden', klick: () => { verlassen = true; window.location.reload(); }}
    });
}

export function initEingaben() {
    initFelder();
    subscribe(einsatzendePruefen);
}
