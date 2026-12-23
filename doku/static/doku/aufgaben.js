/*
 * Notizen und Aufgaben in der rechten Spalte: anzeigen, ändern, abhaken.
 * Wer gerade tippt, wird durch Änderungen anderer Geräte nicht gestört.
 */
import {senden} from './api.js';
import {hoeheAnpassen} from './basis.js';
import {endeHinweisPruefen, erfolgMelden, fehlerMelden} from './formulare.js';
import {schliesse} from './toast.js';
import {getState, refresh} from './state-store.js';

const uhrzeit = new Intl.DateTimeFormat('de-DE', {
    day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit', timeZone: 'Europe/Berlin'
});

const liste = document.getElementById('Aufgabenliste');
const eintraege = new Map();

function neu(tag, klasse, text) {
    const element = document.createElement(tag);
    element.className = klasse;
    element.textContent = text || '';
    return element;
}

function knopf(klasse, text) {
    const element = neu('button', klasse, text);
    element.type = 'button';
    return element;
}

class Eintrag {
    constructor(aufgabe) {
        this.aufgabe = aufgabe;
        this.adresse = liste.dataset.url.replace(/0$/, aufgabe.pk);
        this.kennung = 'aufgabe-' + aufgabe.pk;
        // Mit dieser Version hat das eigene Gerät zuletzt gespeichert
        this.version = 0;

        this.li = neu('li', 'Aufgabe');
        this.haken = document.createElement('input');
        this.haken.type = 'checkbox';
        this.text = neu('span', 'Aufgabe-text');
        this.info = neu('small', 'Aufgabe-info');
        this.li.append(this.haken, this.text);
        if ('bearbeitbar' in liste.dataset) {
            this.haken.addEventListener('click', event => this.abhaken(event));
            this.aendern = knopf('Bearbeiten do-not-print', 'Ändern');
            this.aendern.addEventListener('click', () => this.oeffnen());
            this.li.append(this.aendern);
        } else {
            this.haken.disabled = true;
        }
        this.li.append(this.info);
    }

    zeigen(aufgabe) {
        this.aufgabe = aufgabe;
        this.li.classList.toggle('erledigt', Boolean(aufgabe.Erledigt));
        if (!this.sendet) {
            this.haken.checked = Boolean(aufgabe.Erledigt);
        }
        this.haken.setAttribute('aria-label', 'Erledigt: ' + aufgabe.Text);
        if (this.aendern) {
            this.aendern.setAttribute('aria-label', aufgabe.Text + ' ändern');
        }
        this.text.textContent = aufgabe.Text;
        this.info.textContent = aufgabe.Autor
            + (aufgabe.Erledigt ? ' – erledigt ' + uhrzeit.format(new Date(aufgabe.Erledigt)) : '');
        if (this.form && !this.speichert && aufgabe.Text !== this.vorher) {
            if (aufgabe.Text === this.feld.value.trim()) {
                // Eigene Änderung, deren Bestätigung verloren ging
                this.schliessen();
                return;
            }
            // Erst nach diesem Hinweis darf der fremde Text überschrieben werden
            this.vorher = aufgabe.Text;
            this.hinweis.textContent = 'Inzwischen auf einem anderen Gerät geändert: „' + aufgabe.Text
                + '“. Speichern ersetzt diesen Text.';
            this.hinweis.hidden = false;
        }
    }

    async abhaken(event) {
        if (this.sendet) {
            event.preventDefault();
            return;
        }
        this.sendet = true;
        const ergebnis = await senden(this.adresse, [['Erledigt', this.haken.checked ? '1' : '0']]);
        this.sendet = false;
        if (ergebnis.status === 'ok') {
            this.version = ergebnis.daten.version;
            erfolgMelden(this.kennung);
            // Inzwischen kann ein anderes Gerät den Haken wieder geändert haben
            if (getState().version >= ergebnis.daten.version) {
                this.zeigen(this.aufgabe);
            }
        } else {
            // Zurück auf den zuletzt bekannten Stand, der Haken wäre sonst eine Behauptung
            this.haken.checked = Boolean(this.aufgabe.Erledigt);
            fehlerMelden(ergebnis.status === 'abgelehnt'
                ? {...ergebnis, text: 'Der Haken bei „' + this.aufgabe.Text + '“ wurde nicht gespeichert. ' + ergebnis.text}
                : ergebnis, this.kennung);
        }
        refresh();
    }

    oeffnen() {
        if (this.form) {
            return;
        }
        this.vorher = this.aufgabe.Text;
        this.form = neu('form', 'Aufgabenform js-eingabe');
        this.feld = document.createElement('textarea');
        this.feld.defaultValue = this.vorher;
        this.feld.maxLength = Number(liste.dataset.maxlaenge);
        this.feld.required = true;
        this.feld.dataset.enterSendet = '';
        this.feld.setAttribute('aria-label', 'Notiz ändern');
        this.hinweis = neu('p', 'Feldhinweis Fehler');
        this.hinweis.setAttribute('role', 'status');
        this.hinweis.hidden = true;
        this.sichern = document.createElement('input');
        this.sichern.type = 'submit';
        this.sichern.value = 'Speichern';
        const abbrechen = knopf('Knopf', 'Abbrechen');
        abbrechen.addEventListener('click', () => this.schliessen());
        const zeile = neu('div', 'Aufgabenknoepfe');
        zeile.append(this.sichern, abbrechen);
        this.form.append(this.feld, this.hinweis, zeile);
        this.form.addEventListener('submit', event => {
            event.preventDefault();
            this.speichern();
        });
        this.form.addEventListener('keydown', event => {
            if (event.key === 'Escape') {
                this.schliessen();
            }
        });
        this.li.classList.add('bearbeitet');
        this.li.append(this.form);
        hoeheAnpassen(this.feld);
        this.feld.focus();
        this.feld.setSelectionRange(this.feld.value.length, this.feld.value.length);
    }

    schliessen() {
        if (!this.form || this.speichert) {
            return;
        }
        const hatteFokus = this.form.contains(document.activeElement);
        this.form.remove();
        this.form = null;
        this.li.classList.remove('bearbeitet');
        schliesse(this.kennung);
        endeHinweisPruefen();
        if (hatteFokus) {
            // Nicht der Knopf "Ändern": ein gehaltenes Enter würde ihn auslösen
            this.haken.focus();
        }
    }

    async speichern() {
        if (this.speichert) {
            return;
        }
        this.speichert = true;
        this.feld.readOnly = true;
        this.sichern.disabled = true;
        const ergebnis = await senden(this.adresse, [['Text', this.feld.value], ['Vorher', this.vorher]]);
        this.speichert = false;
        this.feld.readOnly = false;
        this.sichern.disabled = false;
        if (ergebnis.status === 'ok') {
            // Gilt ab sofort als Ausgangstext, nicht erst mit dem nächsten Abgleich.
            // Kam die Antwort spät, ist der geladene Stand schon neuer
            this.version = ergebnis.daten.version;
            if (getState().version < ergebnis.daten.version) {
                this.aufgabe = {...this.aufgabe, Text: this.feld.value.trim()};
            }
            this.schliessen();
            this.zeigen(this.aufgabe);
            erfolgMelden(this.kennung);
        } else {
            fehlerMelden(ergebnis, this.kennung);
            // Holt den Hinweis auf eine fremde Änderung nach, die währenddessen ankam
            this.zeigen(this.aufgabe);
        }
        refresh();
    }
}

/* Offene in der Reihenfolge der Eingabe, darunter Erledigte, zuletzt Erledigte zuerst */
function sortiert(aufgaben) {
    const offen = aufgaben.filter(aufgabe => !aufgabe.Erledigt).sort((a, b) => a.pk - b.pk);
    const erledigt = aufgaben.filter(aufgabe => aufgabe.Erledigt)
        .sort((a, b) => (new Date(b.Erledigt) - new Date(a.Erledigt)) || (b.pk - a.pk));
    return offen.concat(erledigt);
}

function anordnen(elemente) {
    if (elemente.length === liste.children.length && elemente.every((li, i) => liste.children[i] === li)) {
        return;
    }
    // Der Eintrag mit dem Cursor bleibt stehen, die anderen werden um ihn herum
    // gesetzt: ein verschobenes Element verliert den Fokus mitten im Tippen
    const anker = elemente.find(li => li.contains(document.activeElement));
    Array.from(liste.children).filter(li => !elemente.includes(li)).forEach(li => li.remove());
    let vorAnker = Boolean(anker);
    elemente.forEach(li => {
        if (li === anker) {
            vorAnker = false;
        } else if (vorAnker) {
            liste.insertBefore(li, anker);
        } else {
            liste.append(li);
        }
    });
}

export function renderAufgaben(state) {
    if (!liste) {
        // Ohne Anmeldung gibt es keine Notizen
        return;
    }
    const vorhanden = new Set(state.aufgaben.map(aufgabe => aufgabe.pk));
    Array.from(eintraege.keys()).filter(pk => !vorhanden.has(pk)).forEach(pk => eintraege.delete(pk));
    state.aufgaben.forEach(aufgabe => {
        if (!eintraege.has(aufgabe.pk)) {
            eintraege.set(aufgabe.pk, new Eintrag(aufgabe));
        }
        // Ein Stand von vor der eigenen Änderung ist überholt
        if (state.version >= eintraege.get(aufgabe.pk).version) {
            eintraege.get(aufgabe.pk).zeigen(aufgabe);
        }
    });
    anordnen(sortiert(state.aufgaben).map(aufgabe => eintraege.get(aufgabe.pk).li));
    document.getElementById('Aufgaben-leer').hidden = state.aufgaben.length > 0;
}
