/*
 * Live-Abgleich der ÖEL-Ansicht.
 *
 * Die Seite wird vom Server gerendert. Bei einer Änderung wird sie im
 * Hintergrund neu geholt und nur die mit data-oel-bereich markierten Listen
 * werden ausgetauscht. Geöffnete Einträge, Scrollposition, Fokus und noch
 * nicht gesendete Notizen bleiben erhalten.
 */
import {subscribe, subscribeStatus, start, getState} from './state-store.js';
import {initEingaben} from './formulare.js';
import {zeigeStatus} from './status.js';
import {anfragen} from './api.js';
import {hoeheAnpassen} from './basis.js';

const EINGABEN = 'textarea, select';
const WIEDERHOLUNG = 2000;

let gezeigteVersion = null;
let laeuft = false;
let uhr = null;

function bereiche(dokument) {
    return Array.from(dokument.querySelectorAll('[data-oel-bereich]'));
}

/* Vergleichstext ohne CSRF-Tokens und Bedienzustand */
function abdruck(bereich) {
    const kopie = bereich.cloneNode(true);
    kopie.querySelectorAll('[name=csrfmiddlewaretoken]').forEach(feld => feld.remove());
    kopie.querySelectorAll('details').forEach(eintrag => eintrag.removeAttribute('open'));
    kopie.querySelectorAll('textarea').forEach(feld => feld.removeAttribute('style'));
    return kopie.innerHTML;
}

/* Kennung eines Bedienelements, gültig auch wenn der Eintrag die Liste wechselt */
function kennung(element) {
    const eintrag = element.closest('.Einsatzstelle').querySelector('[data-stelle]');
    const teil = element.form ? element.form.name + '/' + (element.name || element.type) : 'titel';
    return eintrag.dataset.stelle + '|' + teil;
}

function bedienelemente(auswahl) {
    return Array.from(document.querySelectorAll('.Einsatzstelle :is(' + auswahl + ')'));
}

function austauschen(neuesDokument) {
    const paare = bereiche(document)
        .map(alt => [alt, neuesDokument.getElementById(alt.id)])
        .filter(([alt, neu]) => neu && abdruck(alt) !== abdruck(neu));
    if (!paare.length) {
        return;
    }
    // Bedienzustand merken
    const offen = new Set(Array.from(document.querySelectorAll('[data-stelle][open]'),
        eintrag => eintrag.dataset.stelle));
    const entwuerfe = new Map(bedienelemente(EINGABEN).filter(feld => feld.value)
        .map(feld => [kennung(feld), feld.value]));
    const scroll = Array.from(document.querySelectorAll('.Modul'), spalte => [spalte, spalte.scrollTop]);
    const seite = window.scrollY;
    const aktiv = document.activeElement;
    const fokus = aktiv.closest('.Einsatzstelle') ? kennung(aktiv) : null;
    const markierung = aktiv.matches('textarea') ? [aktiv.selectionStart, aktiv.selectionEnd] : null;

    paare.forEach(([alt, neu]) => {
        alt.replaceChildren(...neu.childNodes);
    });

    // ... und wiederherstellen
    document.querySelectorAll('[data-stelle]').forEach(eintrag => {
        eintrag.open = offen.has(eintrag.dataset.stelle);
    });
    bedienelemente(EINGABEN).forEach(feld => {
        const entwurf = entwuerfe.get(kennung(feld));
        if (entwurf && (feld.matches('textarea') || Array.from(feld.options).some(o => o.value === entwurf))) {
            feld.value = entwurf;
        }
        if (feld.matches('textarea')) {
            hoeheAnpassen(feld);
        }
    });
    if (fokus && !document.contains(aktiv)) {
        const ziel = bedienelemente(EINGABEN + ', summary, input[type=submit]')
            .find(element => kennung(element) === fokus);
        if (ziel) {
            ziel.focus({preventScroll: true});
            if (markierung && ziel.matches('textarea')) {
                ziel.setSelectionRange(...markierung);
            }
        }
    }
    scroll.forEach(([spalte, oben]) => { spalte.scrollTop = oben; });
    window.scrollTo(window.scrollX, seite);
}

/* Eine aufgeklappte Auswahlliste oder ein laufendes Absenden nicht stören */
function beschaeftigt() {
    return document.activeElement.matches('[data-oel-bereich] select')
        || document.querySelector('[data-oel-bereich] form[data-sendet]') !== null;
}

async function abgleichen() {
    const state = getState();
    window.clearTimeout(uhr);
    if (laeuft || document.hidden || !state || state.version === gezeigteVersion) {
        return;
    }
    laeuft = true;
    const version = state.version;
    try {
        if (!beschaeftigt()) {
            const {antwort, text} = await anfragen(window.location.pathname, {cache: 'no-store'});
            const dokument = new DOMParser().parseFromString(text, 'text/html');
            // Inzwischen kann jemand eine Auswahlliste geöffnet haben
            if (antwort.ok && bereiche(dokument).length && !beschaeftigt()) {
                austauschen(dokument);
                gezeigteVersion = version;
            }
        }
    } catch (err) {
        console.warn('ÖEL-Ansicht konnte nicht aktualisiert werden', err);
    }
    laeuft = false;
    if (getState().version !== gezeigteVersion) {
        uhr = window.setTimeout(abgleichen, WIEDERHOLUNG);
    }
}

initEingaben();
subscribeStatus(zeigeStatus);
subscribe(abgleichen);
document.addEventListener('visibilitychange', abgleichen);
start();
