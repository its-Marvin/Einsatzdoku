/*
 * Einsatzansicht: hält Meldungen, Stärken, Fahrzeuge, Personen und Grunddaten
 * auf dem Stand des zentralen Stores (state-store.js).
 */
import {subscribe, subscribeStatus, start} from './state-store.js';
import {initEingaben} from './formulare.js';
import {zeigeStatus} from './status.js';
import {toast} from './toast.js';

const HERVORHEBUNG = 6000;
const ZEITZONE = 'Europe/Berlin';

const tagFormat = new Intl.DateTimeFormat('de-DE',
    {day: '2-digit', month: '2-digit', year: 'numeric', timeZone: ZEITZONE});
const zeitFormat = new Intl.DateTimeFormat('de-DE',
    {hour: '2-digit', minute: '2-digit', timeZone: ZEITZONE});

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

function zeitText(iso) {
    const zeitpunkt = new Date(iso);
    const tag = tagFormat.format(zeitpunkt);
    const uhr = zeitFormat.format(zeitpunkt);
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

// ---------------------------------------------------------------------------
// Beteiligte Personen
// ---------------------------------------------------------------------------
function personUebernehmen(person) {
    const felder = document.forms.neue_Person.elements;
    ['Nachname', 'Vorname', 'Rolle', 'Notizen'].forEach(name => {
        felder[name].value = person[name];
    });
    felder.Notizen.focus();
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
            knopf.addEventListener('click', () => personUebernehmen(person));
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
/* Stärke "0/1/5": Schrägstriche ergänzen und am Ende ins nächste Feld gehen */
function initBesatzung() {
    document.querySelectorAll('[data-besatzung]').forEach(feld => {
        feld.addEventListener('input', event => {
            const amEnde = feld.selectionStart === feld.value.length;
            feld.value = feld.value.replace(/[^0-9]/g, '').slice(0, 3).split('').join('/');
            // Nur beim Tippen weiterspringen, nicht beim Zurückkehren mit Tab
            if (amEnde && feld.value.length === feld.maxLength && !(event.inputType || '').startsWith('delete')) {
                feld.form.elements.Atemschutz.focus();
            }
        });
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

/* Am Rechner sofort schreibbereit; auf dem Handy würde das die Tastatur öffnen */
function initFokus() {
    const inhalt = document.getElementById('MeldungInhalt');
    if (inhalt && window.matchMedia('(min-width: 1000px)').matches) {
        inhalt.focus();
    }
}

initEingaben();
initFokus();
initBesatzung();
initZugauswahl();
initAutoPdf();
subscribeStatus(zeigeStatus);
[renderMeldungen, renderGrunddaten, renderFahrzeuge, renderPersonen].forEach(subscribe);
start();
