/*
 * Live-Abgleich der ÖEL-Ansicht.
 *
 * Die Seite wird vom Server gerendert. Bei einer Änderung wird sie im
 * Hintergrund neu geholt und nur die mit data-oel-bereich markierten Listen
 * werden ausgetauscht. Geöffnete Einträge, Scrollposition, Fokus und noch
 * nicht gesendete Notizen bleiben erhalten.
 */
import {subscribe, subscribeStatus, start, getState} from './state-store.js';
import {hatUngesendetes, initEingaben} from './formulare.js';
import {zeigeStatus} from './status.js';
import {anfragen} from './api.js';
import {hoeheAnpassen} from './basis.js';

const EINGABEN = 'textarea, select';
const WIEDERHOLUNG = 2000;
// Länger hält auch eine offene Auswahlliste die Anzeige nicht auf
const MAX_RUECKSICHT = 10000;

let gezeigteVersion = null;
let laeuft = false;
let uhr = null;
let auswahlSeit = null;
let veraltet = false;
let beendet = false;
let status = null;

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
    if (!document.activeElement.matches('[data-oel-bereich] select')) {
        auswahlSeit = null;
    } else if (auswahlSeit === null) {
        auswahlSeit = Date.now();
    }
    return (auswahlSeit !== null && Date.now() - auswahlSeit < MAX_RUECKSICHT)
        || document.querySelector('[data-oel-bereich] form[data-sendet]') !== null;
}

/* "Live" nur, wenn die Listen wirklich dem gemeldeten Stand entsprechen */
function statusZeigen() {
    const {zustand} = status;
    zeigeStatus(veraltet && (zustand === 'live' || zustand === 'abfrage') ? {...status, zustand: 'veraltet'} : status);
}

/* Nach dem Einsatzende enthält die neue Fassung keine Eingabefelder mehr */
function wuerdeEntwuerfeLoeschen() {
    return Boolean(getState().einsatz.Ende) && document.forms.neue_Einheit && hatUngesendetes();
}

/* Sitzung abgelaufen: die neue Fassung hat keine Eingabefelder, bis zur Anmeldung warten */
function ohneAnmeldung(dokument) {
    return 'benutzer' in document.body.dataset && !('benutzer' in dokument.body.dataset);
}

async function abgleichen() {
    const state = getState();
    window.clearTimeout(uhr);
    if (laeuft || beendet || document.hidden || !state || state.version === gezeigteVersion) {
        return;
    }
    laeuft = true;
    const version = state.version;
    // Bei hängender Anfrage nicht bis zum Zeitlimit "Live" behaupten
    const warnung = window.setTimeout(() => {
        veraltet = true;
        statusZeigen();
    }, WIEDERHOLUNG);
    try {
        if (!beschaeftigt() && status.zustand !== 'abgemeldet') {
            const {antwort, text} = await anfragen(window.location.pathname, {cache: 'no-store'});
            const dokument = new DOMParser().parseFromString(text, 'text/html');
            // Inzwischen kann jemand eine Auswahlliste geöffnet haben
            if (antwort.ok && wuerdeEntwuerfeLoeschen()) {
                // Es kommt nichts Neues mehr; formulare.js bietet das Neuladen an
                beendet = true;
            } else if (antwort.ok && bereiche(dokument).length && !ohneAnmeldung(dokument) && !beschaeftigt()) {
                austauschen(dokument);
                gezeigteVersion = version;
            }
        }
    } catch (err) {
        console.warn('ÖEL-Ansicht konnte nicht aktualisiert werden', err);
    }
    window.clearTimeout(warnung);
    laeuft = false;
    veraltet = getState().version !== gezeigteVersion;
    statusZeigen();
    if (veraltet && !beendet) {
        uhr = window.setTimeout(abgleichen, WIEDERHOLUNG);
    }
}

/* Eine erneut geöffnete Auswahlliste bekommt wieder die volle Zeit */
['pointerdown', 'keydown'].forEach(art => document.addEventListener(art, event => {
    if (event.target.matches('[data-oel-bereich] select')) {
        auswahlSeit = Date.now();
    }
}));

initEingaben();
subscribeStatus(neu => {
    status = neu;
    statusZeigen();
});
subscribe(abgleichen);
document.addEventListener('visibilitychange', abgleichen);
start();
