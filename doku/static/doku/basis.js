/*
 * Grundfunktionen für jede Seite: Menüs, Ortsauswahl, mitwachsende Textfelder.
 * Alle Formular-Handler sind delegiert, damit sie auch für später
 * ausgetauschte Bereiche (ÖEL) gelten.
 */
document.documentElement.classList.add('js');

// ---------------------------------------------------------------------------
// Menüs: Maus (Hover), Antippen/Klick und Tastatur
// ---------------------------------------------------------------------------
function menueSetzen(knopf, offen, art) {
    knopf.setAttribute('aria-expanded', offen ? 'true' : 'false');
    document.getElementById(knopf.dataset.menue).classList.toggle('offen', offen);
    knopf.dataset.art = offen ? art : '';
}

function istOffen(knopf) {
    return knopf.getAttribute('aria-expanded') === 'true';
}

document.querySelectorAll('[data-menue]').forEach(knopf => {
    const bereich = knopf.closest('.dropdown');

    knopf.addEventListener('click', () => {
        // Per Hover geöffnet: der Klick hält das Menü offen, statt es zu schließen
        const schliessen = istOffen(knopf) && knopf.dataset.art === 'klick';
        menueSetzen(knopf, !schliessen, 'klick');
    });
    bereich.addEventListener('pointerenter', event => {
        if (event.pointerType === 'mouse' && !istOffen(knopf)) {
            menueSetzen(knopf, true, 'hover');
        }
    });
    bereich.addEventListener('pointerleave', event => {
        if (event.pointerType === 'mouse' && knopf.dataset.art === 'hover') {
            menueSetzen(knopf, false);
        }
    });
    bereich.addEventListener('focusout', event => {
        if (event.relatedTarget && !bereich.contains(event.relatedTarget)) {
            menueSetzen(knopf, false);
        }
    });
    bereich.addEventListener('keydown', event => {
        if (event.key === 'Escape' && istOffen(knopf)) {
            menueSetzen(knopf, false);
            knopf.focus();
        }
    });
    document.addEventListener('pointerdown', event => {
        if (!bereich.contains(event.target)) {
            menueSetzen(knopf, false);
        }
    });
});

// ---------------------------------------------------------------------------
// Ortsauswahl: Freitextfeld nur beim Sonder-Ort "Freitext" (PLZ 0) zeigen
// ---------------------------------------------------------------------------
function freitextAbgleichen(auswahl) {
    const feld = auswahl.form && auswahl.form.elements.Freitext;
    if (feld) {
        const noetig = auswahl.value === '0';
        feld.hidden = !noetig;
        feld.required = noetig;
    }
}

document.querySelectorAll('[data-ortauswahl]').forEach(freitextAbgleichen);
document.addEventListener('change', event => {
    if (event.target.matches('[data-ortauswahl]')) {
        freitextAbgleichen(event.target);
    }
});

/* Nachdem Feldwerte per Skript oder durch Zurücksetzen geändert wurden */
export function formularAnpassen(form) {
    form.querySelectorAll('[data-ortauswahl]').forEach(freitextAbgleichen);
    form.querySelectorAll('textarea').forEach(hoeheAnpassen);
}

document.addEventListener('reset', event => {
    // Die Feldwerte sind erst nach dem Ereignis zurückgesetzt
    window.setTimeout(() => formularAnpassen(event.target), 0);
});

// ---------------------------------------------------------------------------
// Textfelder wachsen mit dem Inhalt
// ---------------------------------------------------------------------------
export function hoeheAnpassen(feld) {
    feld.style.height = 'auto';
    if (feld.scrollHeight) {
        feld.style.height = feld.scrollHeight + 'px';
    }
}

document.addEventListener('input', event => {
    if (event.target.matches('textarea')) {
        hoeheAnpassen(event.target);
    }
});
