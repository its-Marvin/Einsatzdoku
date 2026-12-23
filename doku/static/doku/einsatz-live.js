/*
 * Einsatzansicht: hält Meldungen, Stärken, Fahrzeuge, Personen, Aufgaben und
 * Grunddaten auf dem Stand des zentralen Stores (state-store.js).
 */
import {subscribe, subscribeStatus, start, getState} from './state-store.js';
import {initEingaben} from './formulare.js';
import {zeigeStatus} from './status.js';
import {toast, schliesse} from './toast.js';
import {renderAufgaben} from './aufgaben.js';

const HERVORHEBUNG = 6000;
const ZEITZONE = 'Europe/Berlin';

const tagFormat = new Intl.DateTimeFormat('de-DE',
    {day: '2-digit', month: '2-digit', year: 'numeric', timeZone: ZEITZONE});
const zeitFormat = new Intl.DateTimeFormat('de-DE',
    {hour: '2-digit', minute: '2-digit', timeZone: ZEITZONE});
const zonenFormat = new Intl.DateTimeFormat('de-DE', {timeZoneName: 'short', timeZone: ZEITZONE});

/* Element mit Klasse und Text; Daten landen immer in textContent */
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

function textSetzen(element, text) {
    if (element.textContent !== text) {
        element.textContent = text;
    }
}

/* " MESZ"/" MEZ" in der doppelten Stunde bei der Umstellung auf Winterzeit */
function zeitzusatz(zeitpunkt) {
    const uhr = zeitFormat.format(zeitpunkt);
    const doppelt = [-1, 1].some(richtung =>
        zeitFormat.format(new Date(zeitpunkt.getTime() + richtung * 3600000)) === uhr);
    return doppelt ? ' ' + zonenFormat.formatToParts(zeitpunkt).find(teil => teil.type === 'timeZoneName').value : '';
}

function zeitText(iso) {
    const zeitpunkt = new Date(iso);
    const tag = tagFormat.format(zeitpunkt);
    const uhr = zeitFormat.format(zeitpunkt) + zeitzusatz(zeitpunkt);
    return tag === tagFormat.format(new Date()) ? uhr : tag + ' ' + uhr;
}

// ---------------------------------------------------------------------------
// Meldungen
// ---------------------------------------------------------------------------
const meldungsliste = document.getElementById('Meldungsliste');
// Startzustand vom Server übernehmen, damit nur wirklich Neues auffällt
const meldungselemente = new Map(Array.from(meldungsliste.querySelectorAll('[data-pk]'),
    li => [Number(li.dataset.pk), li]));

function meldungErzeugen(pk) {
    const li = neu('li', 'Meldung neu');
    li.dataset.pk = pk;
    li.append(neu('time', 'Meldung-zeit'), neu('span', 'Meldung-text'),
        neu('strong', 'Meldung-marke'), neu('span', 'Meldung-autor'));
    window.setTimeout(() => li.classList.remove('neu'), HERVORHEBUNG);
    return li;
}

function meldungFuellen(li, meldung) {
    const [zeit, text, marke, autor] = li.children;
    zeit.dateTime = meldung.Erstellt;
    textSetzen(zeit, zeitText(meldung.Erstellt));
    textSetzen(text, meldung.Inhalt);
    textSetzen(marke, meldung.Wichtig ? 'Wichtig' : '');
    textSetzen(autor, meldung.Autor);
    li.classList.toggle('Wichtig', meldung.Wichtig);
    li.style.backgroundColor = !meldung.Wichtig && meldung.Farbe ? meldung.Farbe : '';
}

function renderMeldungen(state) {
    // Neueste zuerst; bei gleichem Zeitstempel entscheidet die pk wie im Modell
    const meldungen = state.meldungen.slice().sort((a, b) =>
        (new Date(b.Erstellt) - new Date(a.Erstellt)) || (b.pk - a.pk));
    const vorhanden = new Set(meldungen.map(meldung => meldung.pk));
    meldungselemente.forEach((li, pk) => {
        if (!vorhanden.has(pk)) {
            li.remove();
            meldungselemente.delete(pk);
        }
    });
    meldungen.forEach((meldung, position) => {
        let li = meldungselemente.get(meldung.pk);
        if (!li) {
            li = meldungErzeugen(meldung.pk);
            meldungselemente.set(meldung.pk, li);
        }
        meldungFuellen(li, meldung);
        if (meldungsliste.children[position] !== li) {
            meldungsliste.insertBefore(li, meldungsliste.children[position] || null);
        }
    });
    document.getElementById('Meldungen-leer').hidden = meldungen.length > 0;
}

// ---------------------------------------------------------------------------
// Grunddaten (Anzeigen; die Eingabefelder übernimmt formulare.js)
// ---------------------------------------------------------------------------
function renderGrunddaten(state) {
    const einsatz = state.einsatz;
    const texte = {
        extNummer: String(einsatz.extNummer || einsatz.Nummer),
        Einsatzleiter: einsatz.Einsatzleiter || 'Kein Einsatzleiter eingetragen!',
        Adresse: einsatz.Adresse
    };
    document.querySelectorAll('[data-live-text]').forEach(element => {
        textSetzen(element, texte[element.dataset.liveText]);
    });

    // Mit dem Einsatzende wird auch die ÖEL gesperrt
    const hinweis = document.getElementById('offene-stellen');
    if (hinweis) {
        const offen = state.einsatzstellen.offen;
        hinweis.hidden = offen === 0;
        textSetzen(hinweis, offen === 0 ? '' : 'Achtung: '
            + (offen === 1 ? '1 Einsatzstelle ist' : offen + ' Einsatzstellen sind')
            + ' noch offen. Nach dem Einsatzende kann die ÖEL nicht mehr bearbeitet werden.');
    }
}

// ---------------------------------------------------------------------------
// Fahrzeuge und Stärken
// ---------------------------------------------------------------------------
function renderFahrzeuge(state) {
    const summen = document.getElementById('Staerkeliste');
    const fahrzeuge = document.getElementById('Fahrzeugliste');
    if (!summen) {
        return;
    }
    const {Gesamt: gesamt, ...zuege} = state.staerken;
    const personal = gesamt.zugfuehrer + gesamt.gruppenfuehrer + gesamt.mannschaft;
    summen.replaceChildren(
        neu('li', 'SummePersonal Gesamt Wichtig', 'Insgesamt ' + personal + ' Einsatzkräfte'),
        neu('li', 'SummePersonal Gesamt Wichtig', 'davon ' + gesamt.atemschutz + ' AGT'),
        ...Object.entries(zuege).map(([name, zug]) => {
            const li = neu('li', 'SummePersonal Wichtig');
            li.append(neu('span', '', name + ':'), ' ', neu('span', '', zug.zugfuehrer + '/' + zug.gruppenfuehrer
                + '/' + zug.mannschaft + ' (' + zug.atemschutz + ' AGT)'));
            return li;
        }));
    fahrzeuge.replaceChildren(...state.fahrzeuge.map(fahrzeug => {
        const li = neu('li', 'Fahrzeug');
        li.style.backgroundColor = fahrzeug.Farbe;
        li.append(neu('span', '', fahrzeug.Funkname + ' - Stärke: ' + fahrzeug.Zugfuehrer + '/'
            + fahrzeug.Gruppenfuehrer + '/' + fahrzeug.Mannschaft + ' (' + fahrzeug.Atemschutz + ' AGT)'),
        neu('small', '', fahrzeug.Typ + ' - ' + fahrzeug.Ort));
        return li;
    }));
}

/*
 * Jede Stärke geht mit dem Stand ab, den der Benutzer vor sich hatte: {Name:
 * "0/1/8/4"}. Der Server lehnt ab, wenn inzwischen jemand anderes korrigiert
 * hat. Beim erneuten Absenden derselben Eingabe gilt weiter der Stand des
 * ersten Versuchs, sonst wäre die fremde Korrektur unbemerkt überschrieben.
 */
function angezeigteStaerken(form) {
    const state = getState();
    const stand = {};
    if (!state) {
        // Bei langsamer Verbindung: der Stand, mit dem die Seite geladen wurde
        return JSON.parse(form.dataset.stand);
    }
    if (form.name === 'neuer_Zug') {
        Object.entries(state.staerken).filter(([name]) => name !== 'Gesamt').forEach(([name, s]) => {
            stand[name] = [s.zugfuehrer, s.gruppenfuehrer, s.mannschaft, s.atemschutz].join('/');
        });
        return stand;
    }
    // In Beständen aus Version 1.1 kann ein Fahrzeug mehrfach vorkommen
    const summen = {};
    state.fahrzeuge.forEach(f => {
        const bisher = summen[f.Funkname] || [0, 0, 0, 0];
        summen[f.Funkname] = [f.Zugfuehrer, f.Gruppenfuehrer, f.Mannschaft, f.Atemschutz].map((n, i) => n + bisher[i]);
        stand[f.Funkname] = summen[f.Funkname].join('/');
    });
    return stand;
}

function initStaerken() {
    ['neues_Fahrzeug', 'neuer_Zug'].map(name => document.forms[name]).filter(Boolean).forEach(form => {
        // Eingabe -> Stand beim ersten Versuch
        const ausgang = new Map();
        // Eigene Änderungen, die der geladene Stand noch nicht enthält
        const eigene = new Map();
        const eingabe = daten => JSON.stringify(['Name', 'Besatzung', 'Atemschutz'].map(name => daten.get(name).trim()));

        form.addEventListener('vorbereiten', ({detail: {daten}}) => {
            const stand = angezeigteStaerken(form);
            const version = getState() ? getState().version : 0;
            eigene.forEach((eintrag, name) => {
                if (eintrag.version > version) {
                    stand[name] = eintrag.wert;
                }
            });
            if (!ausgang.has(eingabe(daten))) {
                ausgang.set(eingabe(daten), JSON.stringify(stand));
            }
            daten.set('Vorher', ausgang.get(eingabe(daten)));
        });
        form.addEventListener('beantwortet', ({detail: {daten, ergebnis}}) => {
            if (ergebnis.status === 'ok') {
                ausgang.clear();
                Object.entries(ergebnis.daten.stand).forEach(([name, wert]) =>
                    eigene.set(name, {wert, version: ergebnis.daten.version}));
            } else if (ergebnis.status === 'abgelehnt' && ergebnis.daten.vorher) {
                // Der Konflikt wurde angezeigt, erneutes Absenden ist dann Absicht
                ausgang.set(eingabe(daten), ergebnis.daten.vorher.Vorher);
            }
        });
    });
}

// ---------------------------------------------------------------------------
// Beteiligte Personen
// ---------------------------------------------------------------------------
const PERSONENFELDER = ['Nachname', 'Vorname', 'Rolle', 'Notizen'];
// Hier steht der Wert, von dem der Benutzer beim Ändern ausgegangen ist
const VORHER = {Rolle: 'VorherRolle', Notizen: 'Vorher'};

/* Ausgangswert eines Felds; gleicher Text gilt dann nicht als ungesendete Eingabe */
function ausgangswert(feld, wert) {
    feld.defaultValue = wert;
    if (feld.name in VORHER) {
        feld.form.elements[VORHER[feld.name]].value = wert;
    }
}

/* Hat jemand im Formular etwas eingegeben, das noch nicht gespeichert ist? */
function personBegonnen() {
    const felder = document.forms.neue_Person.elements;
    return PERSONENFELDER.some(name => felder[name].value.trim() !== felder[name].defaultValue.trim());
}

/* Mit gesetzter "Person" ändert das Formular diese, sonst legt es eine neue an */
function personenmodus(person) {
    const form = document.forms.neue_Person;
    form.elements.Person.value = person ? person.pk : '';
    PERSONENFELDER.forEach(name => ausgangswert(form.elements[name], person ? person[name] : ''));
    form.elements.Nachname.readOnly = Boolean(person);
    form.elements.Vorname.readOnly = Boolean(person);
    form.querySelector('[type=submit]').value = person ? 'Änderung speichern' : 'Hinzufügen';
    form.querySelector('[type=reset]').hidden = !person;
}

function personUebernehmen(pk, verzichtbar = null) {
    const person = getState().personen.find(eine => eine.pk === pk);
    if (!person) {
        return;
    }
    const felder = document.forms.neue_Person.elements;
    const getippt = JSON.stringify(PERSONENFELDER.map(name => felder[name].value));
    // "Verwerfen" gilt nur für den Text, zu dem gefragt wurde
    if (personBegonnen() && getippt !== verzichtbar) {
        if (felder.Person.value === String(person.pk)) {
            // Diese Person wird gerade geändert, der getippte Text bleibt stehen
            felder.Notizen.focus();
            return;
        }
        toast('Bei „Beteiligte Personen“ steht noch eine nicht gespeicherte Eingabe.', {
            art: 'fehler',
            schluessel: 'person-verwerfen',
            aktion: {
                text: 'Verwerfen und „' + person.Nachname + ', ' + person.Vorname + '“ ändern',
                klick: () => personUebernehmen(pk, getippt)
            }
        });
        return;
    }
    schliesse('person-verwerfen');
    const eigene = unklarePersonen.get(String(pk));
    if (eigene && Object.keys(VORHER).every(name => eigene[name].includes(person[name]))) {
        // Angekommen, der angezeigte Stand enthält die eigene Änderung
        unklarePersonen.delete(String(pk));
    }
    personenmodus(person);
    PERSONENFELDER.forEach(name => { felder[name].value = person[name]; });
    felder.Notizen.focus();
}

// Je Person: gesendete Werte, deren Antwort verloren ging. Sie können
// gespeichert sein. Der Server erkennt sie damit als eigene Änderung, die der
// Benutzer auch wieder zurücknehmen darf
const unklarePersonen = new Map();
const UNKLAR = {Rolle: 'UnklarRolle', Notizen: 'Unklar'};

function personVorbereiten({detail: {daten}}) {
    const eigene = unklarePersonen.get(daten.get('Person'));
    Object.entries(UNKLAR).forEach(([name, feld]) => {
        daten.delete(feld);
        (eigene ? eigene[name] : []).forEach(wert => daten.append(feld, wert));
    });
}

/* Nach der Antwort kann im Formular schon weitergetippt worden sein */
function personBeantwortet({detail: {daten, ergebnis}}) {
    const felder = document.forms.neue_Person.elements;
    const pk = daten.get('Person');
    if (ergebnis.status === 'ok') {
        schliesse('person-verwerfen');
    }
    if (pk && ergebnis.status === 'unklar') {
        const eigene = unklarePersonen.get(pk) || {Rolle: [], Notizen: []};
        Object.keys(eigene).forEach(name => eigene[name].push(daten.get(name).trim()));
        unklarePersonen.set(pk, eigene);
    } else if (pk && (ergebnis.status === 'ok' || (ergebnis.daten && ergebnis.daten.aktuell))) {
        unklarePersonen.delete(pk);
    }
    if (!daten.get('Person') || felder.Person.value !== daten.get('Person')) {
        return;
    }
    Object.keys(VORHER).forEach(name => {
        const feld = felder[name];
        if (ergebnis.status === 'ok') {
            ausgangswert(feld, daten.get(name));
        } else if (ergebnis.status === 'abgelehnt' && ergebnis.daten.aktuell) {
            // Der Konflikt wurde angezeigt, erneutes Speichern ist dann Absicht.
            // Nicht angefasste Felder übernehmen den Stand des anderen Geräts
            const unberuehrt = feld.value.trim() === feld.defaultValue.trim();
            ausgangswert(feld, ergebnis.daten.aktuell[name]);
            if (unberuehrt) {
                feld.value = ergebnis.daten.aktuell[name];
            }
        }
    });
}

function initPersonen() {
    const form = document.forms.neue_Person;
    if (form) {
        form.addEventListener('reset', () => personenmodus(null));
        form.addEventListener('vorbereiten', personVorbereiten);
        form.addEventListener('beantwortet', personBeantwortet);
        form.addEventListener('input', () => {
            if (!personBegonnen()) {
                schliesse('person-verwerfen');
            }
        });
    }
}

function renderPersonen(state) {
    const liste = document.getElementById('Personenliste');
    if (!liste) {
        return;
    }
    const fokus = liste.contains(document.activeElement) ? document.activeElement.dataset.pk : null;
    liste.replaceChildren(...state.personen.map(person => {
        const li = neu('li', 'Person');
        li.append(neu('span', '', person.Nachname + ', ' + person.Vorname + ' (' + person.Rolle + ')'));
        if ('bearbeitbar' in liste.dataset) {
            const knopf = neu('button', 'Bearbeiten do-not-print', 'Ändern');
            knopf.type = 'button';
            knopf.dataset.pk = person.pk;
            knopf.setAttribute('aria-label', person.Nachname + ', ' + person.Vorname + ' ändern');
            knopf.addEventListener('click', () => personUebernehmen(person.pk));
            li.append(knopf);
        }
        if (person.Notizen) {
            li.append(neu('small', '', person.Notizen));
        }
        return li;
    }));
    const knopf = fokus && liste.querySelector('[data-pk="' + fokus + '"]');
    if (knopf) {
        knopf.focus();
    }
}

// ---------------------------------------------------------------------------
// Bedienhilfen
// ---------------------------------------------------------------------------
/*
 * Stärke "0/1/5": Schrägstriche ergänzen. Mehr als drei Ziffern bleiben
 * unverändert stehen und werden beim Absenden bemängelt. Weder abschneiden
 * noch ins nächste Feld springen: aus "0/1/12" würde sonst 0/1/1 mit 2 AGT.
 * Wer eine Ziffer in der Mitte löscht oder ersetzt, bekommt keine Hilfe, sonst
 * rücken die übrigen Ziffern an eine andere Stelle.
 */
function initBesatzung() {
    function ergaenzen(feld) {
        const ziffern = feld.value.replace(/[^0-9]/g, '');
        const vollstaendig = feld.value.split('/').slice(0, -1).every(teil => teil.length === 1);
        if (ziffern.length <= 3 && vollstaendig) {
            feld.value = ziffern.split('').join('/');
        }
    }
    document.querySelectorAll('[data-besatzung]').forEach(feld => {
        feld.addEventListener('input', event => {
            const geloescht = (event.inputType || '').startsWith('delete');
            if (!geloescht && feld.selectionStart === feld.value.length) {
                ergaenzen(feld);
            }
        });
        feld.addEventListener('change', () => ergaenzen(feld));
    });
}

/* Nach der Zugauswahl direkt ins Textfeld springen */
function initZugauswahl() {
    const zug = document.getElementById('MeldungZug');
    if (!zug) {
        return;
    }
    // Nicht bei Tastaturbedienung: dort löst schon jede Pfeiltaste ein change aus
    let perTastatur = false;
    zug.addEventListener('keydown', () => { perTastatur = true; });
    zug.addEventListener('pointerdown', () => { perTastatur = false; });
    zug.addEventListener('change', () => {
        if (!perTastatur) {
            document.getElementById('MeldungInhalt').focus();
        }
    });
}

/* Nach dem Einsatzende wird die Dokumentation automatisch heruntergeladen */
function initAutoPdf() {
    const link = document.getElementById('auto-pdf');
    if (link) {
        window.history.replaceState(null, '', window.location.pathname);
        toast('Einsatz beendet. Die Dokumentation wird als PDF heruntergeladen.');
        link.click();
    }
}

/*
 * Am Rechner sofort schreibbereit; auf dem Handy würde das die Tastatur öffnen.
 * Nicht, wenn während des Ladens schon jemand ein anderes Feld ausfüllt.
 */
function initFokus() {
    const inhalt = document.getElementById('MeldungInhalt');
    if (inhalt && document.activeElement === document.body && window.matchMedia('(min-width: 1000px)').matches) {
        inhalt.focus();
    }
}

initEingaben();
initFokus();
initBesatzung();
initPersonen();
initStaerken();
initZugauswahl();
initAutoPdf();
subscribeStatus(zeigeStatus);
[renderMeldungen, renderGrunddaten, renderFahrzeuge, renderPersonen, renderAufgaben].forEach(subscribe);
start();
