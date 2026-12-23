/*
 * Verbindungsanzeige im Kopfbereich. Zustände:
 *   verbinde     - noch kein Stand geladen
 *   live         - Änderungen kommen von selbst an
 *   abfrage      - Stand ist aktuell, wird aber nur regelmäßig abgefragt
 *   veraltet     - Server erreichbar, aber die Anzeige hinkt noch hinterher
 *   unterbrochen - angezeigter Stand kann veraltet sein
 *   abgemeldet   - Sitzung abgelaufen
 */
const SYMBOLE = {verbinde: '…', live: '●', abfrage: '◐', veraltet: '⚠', unterbrochen: '⚠', abgemeldet: '⚠'};

export function zeigeStatus({zustand, stand}) {
    const anzeige = document.getElementById('verbindungsstatus');
    const zusatz = stand
        ? ' – Stand ' + stand.toLocaleTimeString('de-DE', {hour: '2-digit', minute: '2-digit'})
        : '';
    const text = {
        verbinde: 'Verbindung wird aufgebaut',
        live: 'Live',
        abfrage: 'Live (regelmäßige Abfrage)',
        veraltet: 'Anzeige nicht aktuell',
        unterbrochen: 'Verbindung unterbrochen' + zusatz,
        abgemeldet: 'Abgemeldet' + zusatz
    }[zustand];
    const feld = anzeige.querySelector('.Verbindung-text');
    // Nur bei echter Änderung schreiben, sonst liest der Screenreader ständig vor
    if (anzeige.dataset.zustand !== zustand || feld.textContent !== text) {
        anzeige.dataset.zustand = zustand;
        anzeige.querySelector('.Verbindung-symbol').textContent = SYMBOLE[zustand];
        feld.textContent = text;
    }
}
