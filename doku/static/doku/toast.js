/*
 * Einblendungen statt alert(). Fehler bleiben stehen, bis sie geschlossen
 * werden; einfache Hinweise verschwinden von selbst.
 */
const DAUER = 6000;

/*
 * "dauerhaft": bleibt stehen und lässt sich nicht wegklicken, nur über die
 * eigenen Aktionen beenden.
 */
export function toast(text, {art = 'info', aktion = null, aktionen = aktion ? [aktion] : [], schluessel = null,
    dauerhaft = false} = {}) {
    const bereich = document.getElementById('toasts');
    // Gleichartige Einblendung ersetzen, statt sie zu stapeln
    if (schluessel) {
        schliesse(schluessel);
    }
    const element = document.createElement('div');
    element.className = 'Toast Toast-' + art;
    if (art === 'fehler') {
        element.setAttribute('role', 'alert');
    }
    if (schluessel) {
        element.dataset.schluessel = schluessel;
    }
    if (aktionen.length > 1) {
        element.classList.add('Toast-mehrzeilig');
    }
    const inhalt = document.createElement('span');
    inhalt.textContent = text;
    element.append(inhalt);

    aktionen.forEach(aktion => {
        const knopf = document.createElement(aktion.href ? 'a' : 'button');
        if (aktion.href) {
            // Neuer Tab, damit nicht gespeicherte Eingaben erhalten bleiben
            knopf.href = aktion.href;
            knopf.target = '_blank';
            knopf.rel = 'noopener';
        } else {
            knopf.type = 'button';
            knopf.addEventListener('click', () => aktion.klick(knopf));
        }
        knopf.className = 'Toast-aktion';
        knopf.textContent = aktion.text;
        element.append(knopf);
    });
    if (!dauerhaft) {
        const zu = document.createElement('button');
        zu.type = 'button';
        zu.className = 'Toast-zu';
        zu.setAttribute('aria-label', 'Hinweis schließen');
        zu.textContent = '×';
        zu.addEventListener('click', () => element.remove());
        element.append(zu);
    }

    bereich.append(element);
    // Bei vielen Einblendungen ist der Bereich begrenzt, die neueste zählt
    bereich.scrollTop = bereich.scrollHeight;
    if (art !== 'fehler' && !dauerhaft) {
        window.setTimeout(() => element.remove(), DAUER);
    }
}

export function schliesse(schluessel) {
    document.querySelectorAll('#toasts [data-schluessel]').forEach(element => {
        if (element.dataset.schluessel === schluessel) {
            element.remove();
        }
    });
}

export function anmeldeHinweis(login) {
    toast('Die Anmeldung ist abgelaufen. Nicht gespeicherte Eingaben bleiben hier stehen: neu anmelden und danach noch einmal absenden.', {
        art: 'fehler',
        schluessel: 'anmeldung',
        aktion: {text: 'Anmelden', href: login || '/Benutzer/login/'}
    });
}

/* Im selben Browser hat sich jemand anderes angemeldet, der Text steht noch da */
export function benutzerHinweis({pk, name}) {
    toast('In diesem Browser ist jetzt ' + name + ' angemeldet. Neue Eingaben auf dieser Seite würden unter diesem Namen gespeichert und werden deshalb angehalten.', {
        art: 'fehler',
        schluessel: 'benutzer',
        aktion: {
            text: 'Als ' + name + ' weiterarbeiten',
            klick: () => {
                document.body.dataset.benutzer = pk;
                document.getElementById('autor-name').textContent = name;
                schliesse('benutzer');
            }
        }
    });
}
