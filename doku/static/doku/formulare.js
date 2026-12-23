/*
 * Eingaben per fetch speichern. Grundsatz: Eine Eingabe verschwindet erst,
 * wenn der Server sie bestätigt hat, und jeder Fehler wird mit Grund
 * angezeigt.
 */
import {senden, alleGesendet, wirdGesendet} from './api.js';
import {toast, schliesse, anmeldeHinweis, benutzerHinweis} from './toast.js';
import {refresh, getState, subscribe} from './state-store.js';
import {formularAnpassen} from './basis.js';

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

// Je Formular: abgeschickter Inhalt -> Schlüssel, solange kein Erfolg bestätigt
// ist. Derselbe Inhalt bekommt wieder denselben Schlüssel, auch wenn
// dazwischen jemand etwas getippt und zurückgenommen hat
const versuche = new WeakMap();

function schluesselSetzen(form, inhalt) {
    if (!versuche.has(form)) {
        versuche.set(form, new Map());
    }
    const bekannt = versuche.get(form);
    if (!bekannt.has(inhalt)) {
        bekannt.set(inhalt, neueUuid());
    }
    form.elements.Schluessel.value = bekannt.get(inhalt);
}

document.addEventListener('input', event => {
    const feld = event.target;
    // Geleert oder komplett überschrieben: das wird ein neuer Eintrag, auch
    // wenn am Ende derselbe Text dasteht
    if (feld.form && feld.matches('[data-erstes-feld]') && feld.value.trim().length < 2) {
        versuche.delete(feld.form);
    }
    // Während des Sendens bewusst gewählt oder neu getippt: gilt schon dem
    // nächsten Eintrag, auch wenn derselbe Wert dasteht
    if (feld.form && feld.form.dataset.sendet && (!feld.matches(TEXTFELDER) || feld.value.trim().length < 2)) {
        feld.dataset.beruehrt = '1';
    }
    endeHinweisPruefen();
});
// Die Feldwerte sind erst nach dem Ereignis zurückgesetzt
document.addEventListener('reset', () => window.setTimeout(endeHinweisPruefen, 0));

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

/* Alles, was beim Verlassen der Seite verloren wäre: Felder und ausgelagerte Einträge */
function offeneEingaben() {
    return ungesendeteFelder().map(feld => ({
        quelle: feld,
        wert: feld.value,
        name: feld.getAttribute('aria-label')
            || (feld.labels[0] ? feld.labels[0].textContent.replace(':', '') : feld.name)
    })).concat(Array.from(ausgelagert, eintrag => ({quelle: eintrag, wert: eintrag.text, name: eintrag.titel})));
}

export function hatUngesendetes() {
    return wirdGesendet() || offeneEingaben().length > 0;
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
function fehlertext(ergebnis, unklar) {
    if (ergebnis.status === 'abgelehnt') {
        return ergebnis.text;
    }
    if (ergebnis.status === 'abgemeldet') {
        return 'Die Anmeldung ist abgelaufen.';
    }
    if (ergebnis.status === 'benutzerwechsel') {
        return 'In diesem Browser ist jetzt ' + ergebnis.benutzer.name + ' angemeldet.';
    }
    return 'Keine Antwort vom Server. ' + (unklar
        || 'Es ist unklar, ob die Eingabe gespeichert wurde. Erneutes Absenden ist unschädlich.');
}

/* Anmeldung abgelaufen oder jemand anderes angemeldet: eigene Einblendung mit dem Weg zurück */
function kontoHinweis(ergebnis) {
    if (ergebnis.status === 'abgemeldet') {
        anmeldeHinweis(ergebnis.login);
    } else if (ergebnis.status === 'benutzerwechsel') {
        benutzerHinweis(ergebnis.benutzer);
    } else {
        return false;
    }
    return true;
}

/* Zeigt an, warum nicht gespeichert wurde */
export function fehlerMelden(ergebnis, kennung, unklar) {
    if (!kontoHinweis(ergebnis)) {
        toast(fehlertext(ergebnis, unklar), {art: 'fehler', schluessel: kennung});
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
const TECHNISCHE_FELDER = ['Schluessel', 'csrfmiddlewaretoken', 'Vorher', 'VorherRolle'];

function einheitlich(wert) {
    return (wert || '').replace(/\r\n/g, '\n').trim();
}

/*
 * Eingaben eines Formulars als Vergleichstext, ohne technische Felder.
 * Leerzeichen am Rand entfernt auch der Server, und eine nicht getroffene
 * Auswahl ist dasselbe wie "Kein Zug".
 */
function inhaltVon(form) {
    return JSON.stringify(Array.from(new FormData(form))
        .map(([name, wert]) => [name, einheitlich(wert)])
        .filter(([name, wert]) => wert && !TECHNISCHE_FELDER.includes(name)));
}

function eingabefelder(form) {
    return Array.from(form.elements).filter(feld => feld.name && feld.type !== 'hidden' && feld.type !== 'submit');
}

/* Der Eintrag in Worten, z.B. "Zug 1: Person vermisst, Wichtig" */
function beschreibung(form) {
    return eingabefelder(form).filter(feld => feld.type === 'checkbox' ? feld.checked : feld.value.trim())
        .map(feld => {
            if (feld.type === 'checkbox') {
                return feld.labels[0].textContent.trim();
            }
            const text = feld.matches('select') ? feld.selectedOptions[0].textContent.trim() : feld.value.trim();
            return feld.dataset.zusatz ? text + ' ' + feld.dataset.zusatz : text;
        }).join(', ');
}

/* In der ÖEL gibt es dasselbe Formular je Einsatzstelle */
function kennungVon(form) {
    const stelle = form.elements.Einsatzstelle;
    return ['form', form.name, form.getAttribute('action'), stelle ? stelle.value : ''].join('|');
}

function sperren(form, gesperrt) {
    form.querySelectorAll('input[type=submit]').forEach(knopf => { knopf.disabled = gesperrt; });
}

/* Daten zum Absenden; "vorbereiten" ergänzt, wovon der Benutzer ausgegangen ist (einsatz-live.js) */
function datenVon(form, inhalt) {
    if (form.elements.Schluessel) {
        schluesselSetzen(form, inhalt);
    }
    const daten = new FormData(form);
    form.dispatchEvent(new CustomEvent('vorbereiten', {detail: {daten}}));
    return daten;
}

/* Steht im Formular schon etwas anderes als das Gesendete? */
function neuBegonnen(form, gesendet) {
    return inhaltVon(form) !== gesendet
        || eingabefelder(form).some(feld => feld.matches(TEXTFELDER) && 'beruehrt' in feld.dataset);
}

/*
 * data-ziel nennt die Felder, die den Eintrag bezeichnen, z.B. das Fahrzeug.
 * Sind sie gleich, ist die neuere Eingabe eine Korrektur der gesendeten und
 * ersetzt sie. Ohne data-ziel ist jede Eingabe ein eigener Eintrag.
 */
function gleichesZiel(form, daten) {
    return 'ziel' in form.dataset && form.dataset.ziel.split(' ').filter(Boolean)
        .every(name => einheitlich(form.elements[name].value) === einheitlich(daten.get(name)));
}

/*
 * Nimmt den gesendeten Eintrag aus dem Formular. Bei langsamer Verbindung
 * steht dort oft schon ein Teil des nächsten: zurückgesetzt wird nur, was noch
 * den gesendeten Wert hat und seitdem nicht angefasst wurde.
 */
function aufraeumen(form, daten, gesendet) {
    if (inhaltVon(form) === gesendet && !form.querySelector('[data-beruehrt]')) {
        form.reset();
        return true;
    }
    eingabefelder(form).forEach(feld => {
        const unveraendert = feld.type === 'checkbox' ? feld.checked === daten.has(feld.name)
            : einheitlich(feld.value) === einheitlich(daten.get(feld.name));
        if (!unveraendert || 'beruehrt' in feld.dataset) {
            return;
        }
        if (feld.type === 'checkbox') {
            feld.checked = feld.defaultChecked;
        } else if (feld.matches('select')) {
            feld.selectedIndex = Math.max(0, Array.from(feld.options).findIndex(option => option.defaultSelected));
        } else {
            feld.value = feld.defaultValue;
        }
    });
    formularAnpassen(form);
    return false;
}

// ---------------------------------------------------------------------------
// Ausgelagerte Einträge: ihr Formular enthält schon den nächsten. Sie stehen
// mit vollem Text in einer eigenen Einblendung, bis der Server sie bestätigt
// oder der Benutzer sie verwirft
// ---------------------------------------------------------------------------
const ausgelagert = new Set();
let zaehler = 0;

class Ausgelagert {
    constructor(form, daten, text) {
        this.form = form;
        this.adresse = form.action;
        this.daten = daten;
        this.text = text;
        this.titel = form.dataset.titel || 'Eingabe';
        this.unklar = form.dataset.unklar;
        this.kennung = 'ausgelagert-' + (zaehler += 1);
        ausgelagert.add(this);
        this.melden('Wird gesendet, sobald die vorige Eingabe beantwortet ist.');
    }

    melden(hinweis, optionen = {}) {
        toast(hinweis + '\n' + this.titel + ': „' + this.text + '“',
            {schluessel: this.kennung, dauerhaft: true, ...optionen});
    }

    entfernen() {
        ausgelagert.delete(this);
        schliesse(this.kennung);
        endeHinweisPruefen();
    }

    fehlgeschlagen(ergebnis) {
        if (ergebnis.status === 'abgelehnt') {
            if (ergebnis.daten.schluesselVergeben) {
                this.daten.set('Schluessel', neueUuid());
            }
            // Der Konflikt wird angezeigt, erneutes Senden ist dann Absicht
            Object.entries(ergebnis.daten.vorher || {}).forEach(([name, wert]) => this.daten.set(name, wert));
        }
        this.melden((ergebnis.status === 'unklar' ? '' : 'Nicht gespeichert: ') + fehlertext(ergebnis, this.unklar), {art: 'fehler', aktionen: [
            {text: 'Erneut senden', klick: () => this.senden()},
            {text: 'Verwerfen', klick: knopf => {
                if ('sicher' in knopf.dataset) {
                    this.entfernen();
                } else {
                    knopf.dataset.sicher = '';
                    knopf.textContent = 'Wirklich verwerfen?';
                }
            }}
        ]});
        kontoHinweis(ergebnis);
    }

    async senden() {
        this.melden('Wird gesendet …');
        const ergebnis = await senden(this.adresse, this.daten);
        this.form.dispatchEvent(new CustomEvent('beantwortet', {detail: {daten: this.daten, ergebnis}}));
        if (ergebnis.status === 'ok') {
            this.entfernen();
            schliesse('anmeldung');
        } else {
            this.fehlgeschlagen(ergebnis);
        }
        refresh();
    }
}

// ---------------------------------------------------------------------------
// Absenden. Je Formular läuft nur eine Anfrage, weitere Einträge warten: sonst
// könnte eine spätere Meldung vor der früheren im Verlauf stehen
// ---------------------------------------------------------------------------
const schlangen = new Map();
const unterwegs = new WeakMap();

function naechster(kennung) {
    const eintrag = schlangen.get(kennung).shift();
    if (eintrag) {
        eintrag.senden().finally(() => naechster(kennung));
    } else {
        schlangen.delete(kennung);
    }
}

/* Abgeschickt, während noch eine Anfrage desselben Formulars läuft */
function vormerken(form, kennung) {
    const laufend = unterwegs.get(form);
    if (laufend && !neuBegonnen(form, laufend.inhalt)) {
        // Doppelklick
        return;
    }
    if (laufend && gleichesZiel(form, laufend.daten)) {
        form.dataset.nochmal = '1';
        return;
    }
    const inhalt = inhaltVon(form);
    const eintrag = new Ausgelagert(form, datenVon(form, inhalt), beschreibung(form));
    // Der Schlüssel gehört jetzt dem ausgelagerten Eintrag
    if (versuche.has(form)) {
        versuche.get(form).delete(inhalt);
    }
    schlangen.get(kennung).push(eintrag);
    form.reset();
    form.querySelectorAll('[data-beruehrt]').forEach(feld => { delete feld.dataset.beruehrt; });
    const erstesFeld = form.querySelector('[data-erstes-feld]');
    if (erstesFeld && form.contains(document.activeElement)) {
        erstesFeld.focus();
    }
}

async function formularAbsenden(form) {
    const kennung = kennungVon(form);
    if (schlangen.has(kennung)) {
        vormerken(form, kennung);
        return;
    }
    const hatteFokus = form.contains(document.activeElement);
    const inhalt = inhaltVon(form);
    const text = beschreibung(form);
    const daten = datenVon(form, inhalt);
    form.querySelectorAll('[data-beruehrt]').forEach(feld => { delete feld.dataset.beruehrt; });
    form.dataset.sendet = '1';
    unterwegs.set(form, {inhalt, daten});
    schlangen.set(kennung, []);

    const ergebnis = await senden(form.action, daten);

    delete form.dataset.sendet;
    unterwegs.delete(form);
    const nochmal = 'nochmal' in form.dataset;
    delete form.dataset.nochmal;
    // Für Formulare mit eigenem Verhalten, z.B. beim Ändern einer Person. Vor
    // dem Aufräumen, weil sich dabei die Ausgangswerte der Felder ändern
    form.dispatchEvent(new CustomEvent('beantwortet', {detail: {daten, ergebnis}}));

    if (ergebnis.status === 'ok') {
        erfolgMelden(kennung);
        if (ergebnis.daten.redirect && !(form.name === 'einsatzende' && hatUngesendetes())) {
            weiterZu(ergebnis.daten.redirect);
            return;
        }
        versuche.delete(form);
        // Bereit für den nächsten Eintrag - außer jemand hat schon damit
        // begonnen oder tippt inzwischen woanders
        const erstesFeld = form.querySelector('[data-erstes-feld]');
        if (!nochmal && aufraeumen(form, daten, inhalt) && erstesFeld && hatteFokus
                && (document.activeElement === document.body || form.contains(document.activeElement))) {
            erstesFeld.focus();
        }
    } else if (neuBegonnen(form, inhalt) && !gleichesZiel(form, daten)) {
        // Der gesendete Text steht nicht mehr im Formular und wäre sonst verloren
        const eintrag = new Ausgelagert(form, daten, text);
        if (versuche.has(form)) {
            versuche.get(form).delete(inhalt);
        }
        aufraeumen(form, daten, inhalt);
        eintrag.fehlgeschlagen(ergebnis);
    } else {
        if (ergebnis.status === 'abgelehnt' && ergebnis.daten.schluesselVergeben) {
            versuche.delete(form);
        }
        fehlerMelden(ergebnis, kennung, form.dataset.unklar);
    }
    naechster(kennung);
    if (nochmal && ergebnis.status === 'ok') {
        form.requestSubmit();
    }
    endeHinweisPruefen();
    await refresh();
    if (form.name === 'einsatzende' && getState()) {
        einsatzendePruefen(getState());
    }
}

/* Die Rückfrage vor dem Einsatzende ist überholt, sobald alles gesendet ist */
export function endeHinweisPruefen() {
    const form = document.forms.einsatzende;
    if (form && 'rueckfrage' in form.dataset && !offeneEingaben().length) {
        delete form.dataset.rueckfrage;
        schliesse(kennungVon(form));
    }
}

/*
 * Nach dem Einsatzende geht nichts mehr: vorher alles andere abschließen.
 * "verzichtbar": Felder oder Einträge mit ihrem Text, zu denen der Benutzer "Trotzdem" gesagt hat.
 */
async function einsatzBeenden(form, verzichtbar = new Map()) {
    if (form.dataset.wartet || form.dataset.sendet) {
        return;
    }
    const kennung = kennungVon(form);
    schliesse(kennung);
    delete form.dataset.rueckfrage;
    form.dataset.wartet = '1';
    sperren(form, true);
    await alleGesendet();
    delete form.dataset.wartet;
    sperren(form, false);

    const offen = offeneEingaben();
    if (offen.some(({quelle, wert}) => verzichtbar.get(quelle) !== wert)) {
        const gezeigt = new Map(offen.map(({quelle, wert}) => [quelle, wert]));
        const namen = offen.map(({name}) => '„' + name + '“');
        toast('Der Einsatz ist noch nicht beendet. Diese Eingaben sind nicht gespeichert und wären danach verloren: '
            + Array.from(new Set(namen)).join(', ') + '.', {
            art: 'fehler',
            schluessel: kennung,
            aktion: {text: 'Trotzdem beenden', klick: () => einsatzBeenden(form, gezeigt)}
        });
        form.dataset.rueckfrage = '';
        // Wer inzwischen woanders weitertippt, behält den Cursor
        const feld = ungesendeteFelder()[0];
        if (feld && (document.activeElement === document.body || form.contains(document.activeElement))) {
            feld.focus();
        }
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
            endeHinweisPruefen();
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
            endeHinweisPruefen();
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
        // Kam die Antwort spät, kann ein anderes Gerät das Feld schon wieder
        // geändert haben. Den Stand gibt es dann bereits, er kommt nicht noch einmal
        felderAbgleichen();
        feldHinweis(feld, feld.value.trim() === wert.trim() || feld.dataset.offen ? 'Gespeichert'
            : 'Gespeichert, inzwischen auf einem anderen Gerät geändert');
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
                endeHinweisPruefen();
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
let endeGemeldet = false;

function einsatzendePruefen(state) {
    const eigenes = document.forms.einsatzende;
    if (eigenes && eigenes.dataset.sendet) {
        // Auf diesem Gerät ausgelöst, die Antwort entscheidet über das Weitere
        return;
    }
    // data-beendet: der Einsatz war schon beim Laden der Seite beendet. An den
    // Formularen ist das nicht zu erkennen, ohne Anmeldung gibt es nie welche
    if (!state.einsatz.Ende || 'beendet' in document.body.dataset || endeGemeldet) {
        return;
    }
    endeGemeldet = true;
    if (eigenes) {
        // Rückfrage oder "unklar, ob der Einsatz beendet wurde" sind damit beantwortet
        schliesse(kennungVon(eigenes));
    }
    // Eine offene Fehlermeldung nicht wegwischen, z.B. zu einem Haken, der
    // nicht mehr gespeichert werden konnte
    if (!hatUngesendetes() && !document.querySelector('#toasts .Toast-fehler')) {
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
