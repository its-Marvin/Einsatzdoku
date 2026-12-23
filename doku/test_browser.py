"""Browsertests fuer das Verhalten bei langsamer oder gestoerter Verbindung.

Laufen nur mit PostgreSQL (der Testserver arbeitet mit mehreren Threads) und
installiertem Playwright, siehe requirements-dev.txt. Der Testserver kann keine
Server-Sent-Events, die Seiten fragen deshalb alle drei Sekunden ab.
"""
import os
import re
from unittest import mock, skipUnless
from urllib.parse import parse_qs

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.db import connection
from django.test import Client

from doku.models import Aufgabe, Einheiten, Einsatz, Einsatzstellen, Einstellungen, Fahrzeug, Fahrzeuge, Meldung, Person, ZugExtra
from doku.tests import EinsatzTestMixin

try:
    from playwright.sync_api import Error as PlaywrightError, expect, sync_playwright
except ImportError:
    sync_playwright = None

FETCH = {'HTTP_X_REQUESTED_WITH': 'fetch'}


@skipUnless(sync_playwright and connection.vendor == 'postgresql', "Braucht Playwright und PostgreSQL")
class BrowserTests(EinsatzTestMixin, StaticLiveServerTestCase):
    @classmethod
    def setUpClass(cls):
        # Playwright haelt eine Ereignisschleife offen, Django wuerde sonst jede Abfrage ablehnen
        umgebung = mock.patch.dict(os.environ, {'DJANGO_ALLOW_ASYNC_UNSAFE': "1"})
        umgebung.start()
        cls.addClassCleanup(umgebung.stop)
        super().setUpClass()
        playwright = sync_playwright().start()
        cls.addClassCleanup(playwright.stop)
        # CHROMIUM: Pfad eines vorhandenen Browsers statt des von Playwright installierten
        cls.browser = playwright.chromium.launch(executable_path=os.environ.get('CHROMIUM') or None)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        # Eine letzte Anfrage des vorigen Tests kann sie nach dem Leeren neu angelegt haben
        Einstellungen.objects.all().delete()
        type(self).basisdaten()
        type(self).einsatz_befuellen()
        self.bert = get_user_model().objects.create_user("bert", password="geheim")
        self.kontext, self.seite = self.oeffnen(self.user)

    def client_fuer(self, benutzer):
        client = Client()
        client.force_login(benutzer)
        return client

    def anmelden(self, kontext, benutzer):
        cookie = self.client_fuer(benutzer).cookies[settings.SESSION_COOKIE_NAME].value
        kontext.add_cookies([{'name': settings.SESSION_COOKIE_NAME, 'value': cookie, 'url': self.live_server_url}])

    def oeffnen(self, benutzer, pfad="", vorbereiten=None):
        kontext = self.browser.new_context(viewport={'width': 1366, 'height': 900})
        # Vor dem Leeren der Datenbank schliessen, sonst laufen noch Abfragen
        self.addCleanup(kontext.close)
        kontext.set_default_timeout(8000)
        kontext.route("**/events*", lambda route: route.abort())
        if benutzer:
            self.anmelden(kontext, benutzer)
        seite = kontext.new_page()
        if vorbereiten:
            vorbereiten(seite)
        seite.goto(f"{self.live_server_url}/{self.einsatz.pk}{pfad}")
        expect(seite.locator('#verbindungsstatus')).to_contain_text("Live")
        return kontext, seite

    def senden(self, pfad, daten, benutzer=None):
        """Eine Eingabe von einem anderen Geraet."""
        connection.close()
        antwort = self.client_fuer(benutzer or self.bert).post(f'/{self.einsatz.pk}{pfad}', daten, **FETCH)
        self.assertEqual(antwort.status_code, 200, antwort.content)

    def anhalten(self, muster, seite=None):
        """Haelt Antworten zurueck, bis die zurueckgegebene Funktion aufgerufen wird."""
        wartend, frei = [], []

        def zurueckhalten(route):
            try:
                antwort = route.fetch(max_redirects=0)
            except PlaywrightError:
                # Der Test ist schon zu Ende
                return
            if frei:
                route.fulfill(response=antwort)
            else:
                wartend.append((route, antwort))
        (seite or self.seite).route(muster, zurueckhalten)

        def freigeben():
            frei.append(True)
            for route, antwort in wartend:
                route.fulfill(response=antwort)
        freigeben.wartend = wartend
        return freigeben

    def verlieren(self, muster, seite=None):
        """Die Anfrage kommt an, die Antwort geht verloren."""
        def verlust(route):
            route.fetch(max_redirects=0)
            route.abort()
        (seite or self.seite).route(muster, verlust, times=1)

    def warten_auf(self, bedingung, text):
        for _ in range(100):
            if bedingung():
                return
            self.seite.wait_for_timeout(100)
        self.fail(text)

    def verbindung_kappen(self, muster, seite=None):
        """Die Anfrage bleibt haengen und kommt nie an, bis die zurueckgegebene Funktion sie abbricht."""
        haengend = []
        (seite or self.seite).route(muster, haengend.append, times=1)

        def abbrechen():
            self.warten_auf(lambda: haengend, "Nicht gesendet")
            haengend[0].abort()
        return abbrechen

    def sichtbarkeit(self, seite, versteckt):
        seite.evaluate("""versteckt => {
            Object.defineProperty(document, 'hidden', {configurable: true, get: () => versteckt});
            document.dispatchEvent(new Event('visibilitychange'));
        }""", versteckt)

    def meldungen(self, text):
        return Meldung.objects.filter(Inhalt__contains=text).count()

    def melden(self, text):
        self.seite.fill('#MeldungInhalt', text)
        self.seite.press('#MeldungInhalt', 'Enter')

    def beenden_klicken(self):
        self.seite.check('form[name=einsatzende] [name=sicher]')
        self.seite.click('form[name=einsatzende] input[type=submit]')

    def beendet(self):
        return Einsatz.objects.get(pk=self.einsatz.pk).Ende is not None

    # --- Einsatzende ---------------------------------------------------------
    def test_einsatzende_wartet_auf_laufende_meldung(self):
        freigeben = self.anhalten("**/Meldung/neu")
        self.melden("Person gerettet")
        self.warten_auf(lambda: freigeben.wartend, "Meldung nicht gesendet")
        self.beenden_klicken()
        self.seite.wait_for_timeout(500)
        self.assertFalse(self.beendet())
        freigeben()
        self.warten_auf(self.beendet, "Einsatz nicht beendet")
        self.assertTrue(Meldung.objects.filter(Inhalt__contains="Person gerettet").exists())

    def test_einsatzende_fragt_bei_ungesendetem_text(self):
        self.seite.fill('#MeldungInhalt', "Noch nicht gesendet")
        self.beenden_klicken()
        expect(self.seite.locator('#toasts')).to_contain_text("Neue Meldung")
        self.assertFalse(self.beendet())
        self.assertEqual(self.seite.input_value('#MeldungInhalt'), "Noch nicht gesendet")
        self.seite.click('text=Trotzdem beenden')
        self.warten_auf(self.beendet, "Einsatz nicht beendet")

    def test_verlassen_der_seite_warnt(self):
        dialoge = []
        self.seite.on('dialog', lambda d: (dialoge.append(d.type), d.dismiss()))
        self.seite.fill('#MeldungInhalt', "Noch nicht gesendet")
        self.seite.click('text=ÖEL', no_wait_after=True)
        self.warten_auf(lambda: dialoge == ['beforeunload'], "Keine Warnung")
        self.assertEqual(self.seite.input_value('#MeldungInhalt'), "Noch nicht gesendet")

    def test_ende_vor_dem_ersten_abgleich(self):
        def ende_nach_dem_laden(seite):
            def antworten(route):
                antwort = route.fetch()
                Einsatz.objects.filter(pk=self.einsatz.pk).update(Ende="2026-12-23T10:00Z")
                # Playwright ruft dies in einem eigenen Kontext mit eigener Verbindung auf
                connection.close()
                route.fulfill(response=antwort)
            seite.route(re.compile(rf"/{self.einsatz.pk}$"), antworten, times=1)
        _, seite = self.oeffnen(self.bert, vorbereiten=ende_nach_dem_laden)
        expect(seite.locator('form[name=neue_Meldung]')).to_have_count(0)

    def test_anzeige_ohne_anmeldung_bemerkt_das_ende(self):
        for pfad in ("", "/OEL"):
            Einsatz.objects.filter(pk=self.einsatz.pk).update(Ende=None)
            _, seite = self.oeffnen(None, pfad)
            self.assertIsNone(seite.locator('body').get_attribute('data-beendet'))
            self.senden('/Einsatzende', {})
            seite.locator('body[data-beendet]').wait_for()
            # Und laedt danach nicht staendig neu
            seite.evaluate("window.geladen = true")
            seite.wait_for_timeout(4000)
            self.assertTrue(seite.evaluate("window.geladen"))

    def test_verlorene_antwort_auf_das_einsatzende(self):
        self.verlieren("**/Einsatzende")
        self.beenden_klicken()
        self.seite.locator('body[data-beendet]').wait_for()

    def test_trotzdem_beenden_gilt_nur_fuer_den_gezeigten_text(self):
        toasts = self.seite.locator('#toasts')
        self.seite.fill('#MeldungInhalt', "erste")
        self.beenden_klicken()
        expect(toasts).to_contain_text("Neue Meldung")
        # Abgeschickt: die Rueckfrage ist ueberholt
        self.seite.press('#MeldungInhalt', 'Enter')
        expect(toasts).not_to_contain_text("Trotzdem beenden")
        self.seite.fill('#MeldungInhalt', "zweite")
        self.seite.click('form[name=einsatzende] input[type=submit]')
        expect(toasts).to_contain_text("Trotzdem beenden")
        self.seite.fill('#MeldungInhalt', "zweite, weitergetippt")
        self.seite.click('text=Trotzdem beenden')
        self.seite.wait_for_timeout(500)
        self.assertFalse(self.beendet())
        self.seite.click('text=Trotzdem beenden')
        self.warten_auf(self.beendet, "Einsatz nicht beendet")

    # --- Meldungen -----------------------------------------------------------
    def test_tippen_und_zuruecknehmen_nach_verlorener_antwort(self):
        self.verlieren("**/Meldung/neu")
        self.melden("Lage unverändert")
        expect(self.seite.locator('#toasts')).to_contain_text("nicht doppelt")
        self.seite.press('#MeldungInhalt', 'x')
        self.seite.press('#MeldungInhalt', 'Backspace')
        self.seite.check('[name=Wichtig]')
        self.seite.uncheck('[name=Wichtig]')
        self.seite.press('#MeldungInhalt', 'Enter')
        expect(self.seite.locator('#MeldungInhalt')).to_have_value("")
        self.assertEqual(Meldung.objects.filter(Inhalt__contains="Lage unverändert").count(), 1)
        # Mit anderem Inhalt ist es ein neuer Eintrag, der vorige bleibt derselbe
        self.verlieren("**/Meldung/neu")
        self.melden("Trupp 1 vor")
        expect(self.seite.locator('#toasts')).to_contain_text("nicht doppelt")
        self.seite.press('#MeldungInhalt', '2')
        self.verlieren("**/Meldung/neu")
        self.seite.press('#MeldungInhalt', 'Enter')
        self.warten_auf(lambda: Meldung.objects.filter(Inhalt__contains="Trupp 1 vor").count() == 2, "Nicht gesendet")
        expect(self.seite.locator('form[name=neue_Meldung] input[type=submit]')).to_be_enabled()
        self.seite.press('#MeldungInhalt', 'Backspace')
        self.seite.press('#MeldungInhalt', 'Enter')
        expect(self.seite.locator('#MeldungInhalt')).to_have_value("")
        self.assertEqual(Meldung.objects.filter(Inhalt__contains="Trupp 1 vor").count(), 2)

    def test_komplett_ueberschrieben_ist_ein_neuer_eintrag(self):
        self.verlieren("**/Meldung/neu")
        self.melden("Lage unverändert")
        expect(self.seite.locator('#toasts')).to_contain_text("Keine Antwort")
        self.seite.press('#MeldungInhalt', 'ControlOrMeta+a')
        self.seite.locator('#MeldungInhalt').press_sequentially("Lage unverändert")
        self.seite.press('#MeldungInhalt', 'Enter')
        expect(self.seite.locator('#MeldungInhalt')).to_have_value("")
        self.assertEqual(Meldung.objects.filter(Inhalt__contains="Lage unverändert").count(), 2)

    def test_wichtig_fuer_die_naechste_meldung_bleibt(self):
        freigeben = self.anhalten("**/Meldung/neu")
        self.seite.check('[name=Wichtig]')
        self.melden("Mayday 1")
        self.seite.fill('#MeldungInhalt', "Mayday 2")
        self.seite.uncheck('[name=Wichtig]')
        self.seite.check('[name=Wichtig]')
        freigeben()
        expect(self.seite.locator('#Meldungsliste')).to_contain_text("Mayday 1")
        self.seite.press('#MeldungInhalt', 'Enter')
        expect(self.seite.locator('#MeldungInhalt')).to_have_value("")
        self.assertTrue(Meldung.objects.get(Inhalt__contains="Mayday 2").Wichtig)

    def test_hinweis_auf_anderen_benutzer_verschwindet(self):
        toasts = self.seite.locator('#toasts')
        self.anmelden(self.kontext, self.bert)
        expect(toasts).to_contain_text("ist jetzt bert angemeldet")
        self.anmelden(self.kontext, self.user)
        expect(toasts).not_to_contain_text("bert")

    def test_gleicher_text_nach_verlorener_antwort(self):
        self.verlieren("**/Meldung/neu")
        self.melden("Lage unverändert")
        expect(self.seite.locator('#toasts')).to_contain_text("Keine Antwort")
        # Unveraendert noch einmal: dieselbe Meldung
        self.seite.press('#MeldungInhalt', 'Enter')
        expect(self.seite.locator('#MeldungInhalt')).to_have_value("")
        self.assertEqual(Meldung.objects.filter(Inhalt__contains="Lage unverändert").count(), 1)
        # Geleert und neu getippt: eine neue Meldung
        self.verlieren("**/Meldung/neu")
        self.melden("Lage unverändert")
        expect(self.seite.locator('#toasts')).to_contain_text("Keine Antwort")
        self.seite.fill('#MeldungInhalt', "")
        self.melden("Lage unverändert")
        expect(self.seite.locator('#MeldungInhalt')).to_have_value("")
        self.assertEqual(Meldung.objects.filter(Inhalt__contains="Lage unverändert").count(), 3)

    def test_cursor_bleibt_wo_getippt_wird(self):
        freigeben = self.anhalten("**/Meldung/neu")
        self.melden("erste")
        self.seite.click('#feld-leiter')
        freigeben()
        expect(self.seite.locator('#Meldungsliste')).to_contain_text("erste")
        expect(self.seite.locator('#feld-leiter')).to_be_focused()

    def test_wichtig_gilt_nur_fuer_die_gesendete_meldung(self):
        freigeben = self.anhalten("**/Meldung/neu")
        self.seite.check('[name=Wichtig]')
        self.melden("erste")
        self.seite.fill('#MeldungInhalt', "zweite")
        freigeben()
        expect(self.seite.locator('[name=Wichtig]')).not_to_be_checked()
        self.assertEqual(self.seite.input_value('#MeldungInhalt'), "zweite")

    def test_anderer_benutzer_im_selben_browser(self):
        self.seite.fill('#MeldungInhalt', "Text von Max")
        self.anmelden(self.kontext, self.bert)
        self.seite.press('#MeldungInhalt', 'Enter')
        expect(self.seite.locator('#toasts')).to_contain_text("ist jetzt bert angemeldet")
        self.assertFalse(Meldung.objects.filter(Inhalt__contains="Text von Max").exists())
        self.assertEqual(self.seite.input_value('#MeldungInhalt'), "Text von Max")
        self.seite.click('text=Als bert weiterarbeiten')
        expect(self.seite.locator('#autor-name')).to_have_text("bert")
        self.seite.press('#MeldungInhalt', 'Enter')
        expect(self.seite.locator('#MeldungInhalt')).to_have_value("")
        self.assertEqual(Meldung.objects.get(Inhalt__contains="Text von Max").Autor, self.bert)

    def test_hinweis_auf_abgelaufene_anmeldung_verschwindet(self):
        self.kontext.clear_cookies(name=settings.SESSION_COOKIE_NAME)
        self.melden("nach der Pause")
        expect(self.seite.locator('#toasts')).to_contain_text("abgelaufen")
        self.anmelden(self.kontext, self.user)
        self.seite.press('#MeldungInhalt', 'Enter')
        expect(self.seite.locator('#MeldungInhalt')).to_have_value("")
        expect(self.seite.locator('#toasts')).not_to_contain_text("abgelaufen")

    # --- Grunddaten ----------------------------------------------------------
    def test_eingabe_vor_dem_start_der_skripte(self):
        skripte = []
        Einsatz.objects.filter(pk=self.einsatz.pk).update(Einsatzleiter="")
        kontext, seite = self.oeffnen(self.bert)
        seite.route("**/formulare.js", lambda route: skripte.append(route))
        seite.goto(seite.url, wait_until='commit')
        seite.fill('#feld-leiter', "Müller")
        seite.click('#feld-adresse')
        skripte[0].continue_()
        self.warten_auf(lambda: Einsatz.objects.get(pk=self.einsatz.pk).Einsatzleiter == "Müller", "Nicht gespeichert")
        expect(seite.locator('#feld-leiter')).to_have_value("Müller")

    def test_cursor_springt_beim_laden_nicht_weg(self):
        skripte = []
        self.seite.route("**/toast.js", lambda route: skripte.append(route))
        self.seite.goto(self.seite.url, wait_until='commit')
        self.seite.fill('#feld-leiter', "")
        self.seite.locator('#feld-leiter').press_sequentially("Max Must")
        self.warten_auf(lambda: skripte, "Skript nicht angefordert")
        skripte[0].continue_()
        self.seite.locator('html.live-bereit').wait_for(state='attached')
        self.seite.keyboard.type("ermann")
        expect(self.seite.locator('#feld-leiter')).to_have_value("Max Mustermann")
        expect(self.seite.locator('#MeldungInhalt')).to_have_value("")

    def test_gleiches_feld_auf_zwei_geraeten(self):
        self.seite.fill('#feld-adresse', "Hauptstr. 3")
        self.senden('/Adresse', {'adresse': "Hauptstr. 5, Hinterhof"})
        self.seite.press('#feld-adresse', 'Tab')
        hinweis = self.seite.locator('#feld-adresse-hinweis')
        expect(hinweis).to_contain_text("Hauptstr. 5, Hinterhof")
        self.assertEqual(self.seite.input_value('#feld-adresse'), "Hauptstr. 3")
        self.assertEqual(Einsatz.objects.get(pk=self.einsatz.pk).Adresse, "Hauptstr. 5, Hinterhof")
        hinweis.get_by_text("Meine Eingabe speichern").click()
        expect(hinweis).to_contain_text("Gespeichert")
        self.assertEqual(Einsatz.objects.get(pk=self.einsatz.pk).Adresse, "Hauptstr. 3")
        # Ohne eigene Eingabe erscheint der fremde Wert auch bei gesetztem Cursor
        self.seite.focus('#feld-adresse')
        self.senden('/Adresse', {'adresse': "Nebenweg 1"})
        expect(self.seite.locator('#feld-adresse')).to_have_value("Nebenweg 1")

    def test_verlorene_bestaetigung_ist_kein_konflikt(self):
        self.verlieren("**/Adresse")
        self.seite.fill('#feld-adresse', "Neuer Weg 1")
        self.seite.press('#feld-adresse', 'Tab')
        hinweis = self.seite.locator('#feld-adresse-hinweis')
        expect(hinweis).to_contain_text("Keine Antwort")
        self.seite.fill('#feld-adresse', "Neuer Weg 12")
        self.seite.press('#feld-adresse', 'Tab')
        self.warten_auf(lambda: Einsatz.objects.get(pk=self.einsatz.pk).Adresse == "Neuer Weg 12", "Nicht gespeichert")

    def test_gespeichertes_feld_springt_nicht_zurueck(self):
        self.seite.route("**/state", lambda route: route.abort())
        self.seite.fill('#feld-adresse', "Neuer Weg 1")
        self.seite.press('#feld-adresse', 'Tab')
        expect(self.seite.locator('#feld-adresse-hinweis')).to_contain_text("Gespeichert")
        self.seite.focus('#feld-adresse')
        self.seite.press('#feld-adresse', 'Tab')
        self.assertEqual(self.seite.input_value('#feld-adresse'), "Neuer Weg 1")

    # --- Fahrzeuge und Personen ----------------------------------------------
    def test_staerke_wird_nicht_umgedeutet(self):
        form = self.seite.locator('form[name=neues_Fahrzeug]')
        # Ohne Auswahl wird kein Fahrzeug ueberschrieben
        self.assertEqual(form.locator('select').input_value(), "")
        form.locator('select').select_option("MST 1/44")
        staerke = form.locator('[name=Besatzung]')
        staerke.press_sequentially("0/1/12")
        expect(staerke).to_be_focused()
        self.assertEqual(staerke.input_value(), "0/1/12")
        form.locator('[name=Atemschutz]').fill("0")
        form.locator('input[type=submit]').click()
        self.assertFalse(staerke.evaluate("e => e.checkValidity()"))
        self.assertEqual(Fahrzeug.objects.get().Mannschaft, 5)
        staerke.fill("")
        staerke.press_sequentially("018")
        self.assertEqual(staerke.input_value(), "0/1/8")
        form.locator('input[type=submit]').click()
        self.warten_auf(lambda: Fahrzeug.objects.get().Mannschaft == 8, "Nicht gespeichert")

    def test_person_nur_ueber_aendern_aendern(self):
        form = self.seite.locator('form[name=neue_Person]')
        self.seite.click('#Personenliste button')
        expect(form.locator('[name=Nachname]')).not_to_be_editable()
        form.locator('[name=Notizen]').fill("RTW 1")
        form.locator('input[type=submit]').click()
        self.warten_auf(lambda: Person.objects.get().Notizen == "RTW 1", "Nicht gespeichert")
        expect(form.locator('[name=Nachname]')).to_be_editable()
        # Dieselbe Person noch einmal eingetippt: nichts wird ersetzt
        for name, wert in (('Nachname', "Schmidt"), ('Vorname', "Anna"), ('Rolle', "Zeugin")):
            form.locator(f'[name={name}]').fill(wert)
        form.locator('input[type=submit]').click()
        expect(self.seite.locator('#toasts')).to_contain_text("bereits erfasst")
        self.assertEqual(Person.objects.get().Notizen, "RTW 1")

    def test_staerke_in_der_mitte_korrigieren(self):
        staerke = self.seite.locator('form[name=neues_Fahrzeug] [name=Besatzung]')
        staerke.press_sequentially("018")
        staerke.press('Home')
        staerke.press('ArrowRight')
        staerke.press('ArrowRight')
        staerke.press('Delete')
        staerke.press('2')
        self.assertEqual(staerke.input_value(), "0/2/8")
        staerke.press('End')
        staerke.press('Backspace')
        staerke.press('5')
        self.assertEqual(staerke.input_value(), "0/2/5")
        # Unvollstaendig bleibt stehen und wird bemaengelt, statt umgedeutet zu werden
        staerke.fill("0//8")
        staerke.press('Tab')
        self.assertEqual(staerke.input_value(), "0//8")
        self.assertFalse(staerke.evaluate("e => e.checkValidity()"))
        staerke.fill("")
        staerke.press_sequentially("18")
        staerke.press('Home')
        staerke.press('0')
        staerke.press('Tab')
        self.assertEqual(staerke.input_value(), "01/8")
        self.assertFalse(staerke.evaluate("e => e.checkValidity()"))

    def test_person_auf_zwei_geraeten(self):
        person, form = Person.objects.get(), self.seite.locator('form[name=neue_Person]')
        stand = {'Person': person.pk, 'Rolle': person.Rolle, 'VorherRolle': person.Rolle,
                 'Notizen': person.Notizen, 'Vorher': person.Notizen}
        self.seite.click('#Personenliste button')
        self.senden('/Person/neu', {**stand, 'Rolle': "Verletzte"})
        # Nur die Notizen geaendert: die Rolle des anderen Geraets bleibt
        form.locator('[name=Notizen]').fill("RTW 1")
        form.locator('input[type=submit]').click()
        self.warten_auf(lambda: Person.objects.get().Notizen == "RTW 1", "Nicht gespeichert")
        self.assertEqual(Person.objects.get().Rolle, "Verletzte")
        # Dasselbe Feld: anzeigen, Text behalten, zweites Speichern ist Absicht
        expect(self.seite.locator('#Personenliste')).to_contain_text("RTW 1")
        self.seite.click('#Personenliste button')
        form.locator('[name=Notizen]').fill("RTW 1, Klinikum")
        self.senden('/Person/neu', {**stand, 'Rolle': "Fahrerin", 'VorherRolle': "Verletzte",
                                    'Notizen': "RTW 2", 'Vorher': "RTW 1"})
        form.locator('input[type=submit]').click()
        expect(self.seite.locator('#toasts')).to_contain_text("RTW 2")
        expect(form.locator('[name=Notizen]')).to_have_value("RTW 1, Klinikum")
        form.locator('input[type=submit]').click()
        self.warten_auf(lambda: Person.objects.get().Notizen == "RTW 1, Klinikum", "Nicht gespeichert")
        self.assertEqual(Person.objects.get().Rolle, "Fahrerin")

    def test_person_weitergetippt_waehrend_des_speicherns(self):
        form = self.seite.locator('form[name=neue_Person]')
        self.seite.click('#Personenliste button')
        freigeben = self.anhalten("**/Person/neu")
        form.locator('[name=Notizen]').fill("RTW")
        form.locator('[name=Notizen]').press('Enter')
        self.warten_auf(lambda: freigeben.wartend, "Nicht gesendet")
        form.locator('[name=Notizen]').press_sequentially(" 1")
        freigeben()
        expect(self.seite.locator('#Personenliste')).to_contain_text("RTW")
        expect(form.locator('input[type=submit]')).to_be_enabled()
        form.locator('input[type=submit]').click()
        self.warten_auf(lambda: Person.objects.get().Notizen == "RTW 1", "Eigene Aenderung abgelehnt")

    def test_person_aendern_fragt_bei_begonnener_eingabe(self):
        form, toasts = self.seite.locator('form[name=neue_Person]'), self.seite.locator('#toasts')
        form.locator('[name=Nachname]').fill("Halb getippt")
        self.seite.click('#Personenliste button')
        expect(toasts).to_contain_text("nicht gespeicherte Eingabe")
        expect(form.locator('[name=Nachname]')).to_have_value("Halb getippt")
        toasts.get_by_text("Verwerfen und").click()
        expect(form.locator('[name=Nachname]')).to_have_value(Person.objects.get().Nachname)
        # Unveraendert geoeffnet ist nichts, was verloren gehen koennte
        self.beenden_klicken()
        self.warten_auf(self.beendet, "Einsatzende aufgehalten")

    # --- Notizen und Aufgaben ------------------------------------------------
    def test_aufgabe_direkt_nach_dem_speichern_wieder_aendern(self):
        Aufgabe.objects.create(Einsatz=self.einsatz, Autor=self.user, Text="alt")
        self.seite.click('#Aufgabenliste button')
        self.seite.route("**/state", lambda route: route.abort())
        self.seite.fill('.Aufgabenform textarea', "neu")
        self.seite.press('.Aufgabenform textarea', 'Enter')
        expect(self.seite.locator('.Aufgabenform')).to_have_count(0)
        self.seite.click('#Aufgabenliste button')
        self.assertEqual(self.seite.input_value('.Aufgabenform textarea'), "neu")
        self.seite.unroute("**/state")
        expect(self.seite.locator('#verbindungsstatus')).to_contain_text("Live")
        expect(self.seite.locator('.Aufgabenform .Feldhinweis')).to_be_hidden()

    def test_abgelehnter_haken_bleibt_sichtbar(self):
        Aufgabe.objects.create(Einsatz=self.einsatz, Autor=self.user, Text="Pumpe holen")
        haken = self.seite.locator('#Aufgabenliste input')
        haken.wait_for()
        self.senden('/Einsatzende', {})
        haken.click()
        toasts = self.seite.locator('#toasts')
        expect(toasts).to_contain_text("Der Haken bei „Pumpe holen“ wurde nicht gespeichert")
        self.seite.wait_for_timeout(3500)
        expect(toasts).to_contain_text("Der Haken bei „Pumpe holen“ wurde nicht gespeichert")
        expect(toasts).to_contain_text("wurde beendet")

    def test_aufgabe_konflikt_waehrend_des_speicherns(self):
        aufgabe = Aufgabe.objects.create(Einsatz=self.einsatz, Autor=self.user, Text="alt")
        self.seite.click('#Aufgabenliste button')
        self.senden(f'/Aufgabe/{aufgabe.pk}', {'Text': "fremd", 'Vorher': "alt"})
        freigeben = self.anhalten(f"**/Aufgabe/{aufgabe.pk}")
        self.seite.fill('.Aufgabenform textarea', "eigen")
        self.seite.press('.Aufgabenform textarea', 'Enter')
        self.warten_auf(lambda: self.seite.locator('#Aufgabenliste .Aufgabe-text').text_content() == "fremd",
                        "Stand des anderen Geraets nicht geladen")
        freigeben()
        expect(self.seite.locator('.Aufgabenform .Feldhinweis')).to_contain_text("fremd")
        self.seite.press('.Aufgabenform textarea', 'Enter')
        self.warten_auf(lambda: Aufgabe.objects.get().Text == "eigen", "Konflikt nicht aufloesbar")

    def test_haken_zeigt_den_wahren_stand(self):
        aufgabe = Aufgabe.objects.create(Einsatz=self.einsatz, Autor=self.user, Text="alt")
        haken = self.seite.locator('#Aufgabenliste input')
        haken.wait_for()
        freigeben = self.anhalten(f"**/Aufgabe/{aufgabe.pk}")
        haken.click()
        self.warten_auf(lambda: freigeben.wartend, "Nicht gesendet")
        self.senden(f'/Aufgabe/{aufgabe.pk}', {'Erledigt': "0"})
        self.seite.wait_for_timeout(3500)
        freigeben()
        expect(haken).not_to_be_checked()

    # --- Weitertippen, waehrend eine Anfrage laeuft ---------------------------
    def test_naechste_meldung_und_fehlgeschlagener_versand(self):
        toasts = self.seite.locator('#toasts')
        abbrechen = self.verbindung_kappen("**/Meldung/neu")
        self.seite.select_option('#MeldungZug', label="Zug 1")
        self.melden("Person im 2. OG vermisst")
        self.seite.fill('#MeldungInhalt', "Drehleiter angefordert")
        abbrechen()
        expect(toasts).to_contain_text("Zug 1, Person im 2. OG vermisst")
        # Eine spaetere Meldung raeumt die Anzeige nicht weg
        self.seite.press('#MeldungInhalt', 'Enter')
        expect(self.seite.locator('#Meldungsliste')).to_contain_text("Drehleiter angefordert")
        expect(toasts).to_contain_text("Person im 2. OG vermisst")
        # Sie zaehlt als ungesendet
        self.beenden_klicken()
        expect(toasts).to_contain_text("Der Einsatz ist noch nicht beendet")
        self.assertFalse(self.beendet())
        # Auch ein zweiter Fehlschlag verliert nichts, und es entsteht keine Dublette
        self.verlieren("**/Meldung/neu")
        toasts.get_by_text("Erneut senden").click()
        self.warten_auf(lambda: self.meldungen("Zug 1: Person im 2. OG vermisst") == 1, "Nicht gesendet")
        toasts.get_by_text("Erneut senden").click()
        expect(toasts).not_to_contain_text("vermisst")
        self.assertEqual((self.meldungen("vermisst"), self.meldungen("Drehleiter angefordert")), (1, 1))
        # Damit ist auch die Rueckfrage ueberholt
        expect(toasts).not_to_contain_text("noch nicht beendet")

    def test_naechste_meldung_und_abgelaufene_anmeldung(self):
        toasts = self.seite.locator('#toasts')
        self.kontext.clear_cookies(name=settings.SESSION_COOKIE_NAME)
        freigeben = self.anhalten("**/Meldung/neu")
        self.melden("Person vermisst")
        self.warten_auf(lambda: freigeben.wartend, "Nicht gesendet")
        self.seite.fill('#MeldungInhalt', "Naechste")
        freigeben()
        expect(toasts).to_contain_text("Zug 1, Person vermisst")
        self.anmelden(self.kontext, self.user)
        toasts.get_by_text("Erneut senden").click()
        self.warten_auf(lambda: self.meldungen("Person vermisst") == 1, "Nicht gesendet")
        expect(self.seite.locator('#MeldungInhalt')).to_have_value("Naechste")

    def test_ausgelagerten_eintrag_verwerfen(self):
        toasts = self.seite.locator('#toasts')
        abbrechen = self.verbindung_kappen("**/Meldung/neu")
        self.melden("Tippfehler")
        self.seite.fill('#MeldungInhalt', "")
        abbrechen()
        toasts.get_by_text("Verwerfen").click()
        expect(toasts).to_contain_text("Tippfehler")
        toasts.get_by_text("Wirklich verwerfen?").click()
        expect(toasts).not_to_contain_text("Tippfehler")
        self.beenden_klicken()
        self.warten_auf(self.beendet, "Einsatzende aufgehalten")

    def test_naechstes_fahrzeug_und_fehlgeschlagener_versand(self):
        Fahrzeuge.objects.create(Funkname="LF 2", Ort=self.ort, Typ="LF", Zug=self.fahrzeugtyp.Zug)
        self.seite.reload()
        form, toasts = self.seite.locator('form[name=neues_Fahrzeug]'), self.seite.locator('#toasts')
        abbrechen = self.verbindung_kappen("**/Fahrzeug/neu")
        self.fahrzeug_senden("MST 1/44", "0/1/8", "3")
        form.locator('select').select_option("LF 2")
        abbrechen()
        expect(toasts).to_contain_text("0/1/8, 3 AGT")
        # Nur das neu gewaehlte Fahrzeug bleibt stehen
        self.assertEqual([form.locator(f'[name={n}]').input_value() for n in ('Name', 'Besatzung', 'Atemschutz')],
                         ["LF 2", "", ""])
        toasts.get_by_text("Erneut senden").click()
        self.warten_auf(lambda: Fahrzeug.objects.get().Mannschaft == 8, "Nicht gespeichert")

    def fahrzeug_senden(self, name, staerke, agt, seite=None):
        form = (seite or self.seite).locator('form[name=neues_Fahrzeug]')
        form.locator('select').select_option(name)
        form.locator('[name=Besatzung]').fill(staerke)
        form.locator('[name=Atemschutz]').fill(agt)
        form.locator('input[type=submit]').click()

    def test_gesendete_werte_bleiben_nicht_stehen(self):
        Fahrzeuge.objects.create(Funkname="LF 2", Ort=self.ort, Typ="LF", Zug=self.fahrzeugtyp.Zug)
        self.seite.reload()
        # Meldung: waehrend des Sendens schon einen anderen Zug gewaehlt
        freigeben = self.anhalten("**/Meldung/neu")
        self.melden("Lage erkundet")
        self.warten_auf(lambda: freigeben.wartend, "Nicht gesendet")
        self.seite.select_option('#MeldungZug', label="Kein Zug")
        self.seite.select_option('#MeldungZug', label="Zug 1")
        freigeben()
        expect(self.seite.locator('#MeldungInhalt')).to_have_value("")
        self.assertEqual(self.seite.input_value('#MeldungZug'), "Zug 1: ")
        # Fahrzeug
        form = self.seite.locator('form[name=neues_Fahrzeug]')
        freigeben = self.anhalten("**/Fahrzeug/neu")
        self.fahrzeug_senden("MST 1/44", "0/1/8", "3")
        self.warten_auf(lambda: freigeben.wartend, "Nicht gesendet")
        form.locator('select').select_option("LF 2")
        freigeben()
        expect(form.locator('[name=Besatzung]')).to_have_value("")
        expect(form.locator('[name=Atemschutz]')).to_have_value("")
        self.assertEqual(form.locator('select').input_value(), "LF 2")
        # Person
        form = self.seite.locator('form[name=neue_Person]')
        freigeben = self.anhalten("**/Person/neu")
        for name, wert in (('Nachname', "Kern"), ('Vorname', "Ida"), ('Notizen', "Tel 1"), ('Rolle', "Zeugin")):
            form.locator(f'[name={name}]').fill(wert)
        form.locator('[name=Rolle]').press('Enter')
        self.warten_auf(lambda: freigeben.wartend, "Nicht gesendet")
        form.locator('[name=Nachname]').fill("Lang")
        freigeben()
        expect(form.locator('[name=Notizen]')).to_have_value("")
        self.assertEqual([form.locator(f'[name={n}]').input_value() for n in ('Nachname', 'Vorname', 'Rolle')],
                         ["Lang", "", ""])

    def test_zweite_meldung_waehrend_die_erste_gesendet_wird(self):
        freigeben = self.anhalten("**/Meldung/neu")
        self.melden("erste")
        self.warten_auf(lambda: freigeben.wartend, "Nicht gesendet")
        # Doppelt gedrueckt ist kein zweiter Eintrag
        self.seite.press('#MeldungInhalt', 'Enter')
        self.seite.click('form[name=neue_Meldung] input[type=submit]')
        for text in ("zweite", "dritte"):
            self.melden(text)
            expect(self.seite.locator('#MeldungInhalt')).to_have_value("")
            expect(self.seite.locator('#toasts')).to_contain_text(f"Zug 1, {text}“")
        # Geleert und gleich noch einmal getippt ist dagegen einer
        self.seite.fill('#MeldungInhalt', "x")
        self.melden("dritte")
        self.seite.locator('#MeldungInhalt').press_sequentially("vier")
        # Auch das Einsatzende wartet auf die Schlange
        freigeben()
        self.warten_auf(lambda: self.meldungen("dritte") == 2, "Nicht gesendet")
        self.assertEqual(self.seite.input_value('#MeldungInhalt'), "vier")
        expect(self.seite.locator('#toasts .Toast')).to_have_count(0)
        self.assertEqual([m.Inhalt[-6:] for m in Meldung.objects.order_by('-pk')[:4][::-1]],
                         [" erste"[-6:], "zweite", "dritte", "dritte"])

    def test_einsatzende_wartet_auf_die_schlange(self):
        freigeben = self.anhalten("**/Meldung/neu")
        self.melden("erste")
        self.warten_auf(lambda: freigeben.wartend, "Nicht gesendet")
        self.melden("zweite")
        self.beenden_klicken()
        self.seite.wait_for_timeout(300)
        self.assertFalse(self.beendet())
        freigeben()
        self.warten_auf(self.beendet, "Einsatz nicht beendet")
        self.assertEqual((self.meldungen("erste"), self.meldungen("zweite")), (1, 1))

    def test_fahrzeug_waehrend_des_sendens_korrigiert(self):
        freigeben = self.anhalten("**/Fahrzeug/neu")
        self.fahrzeug_senden("MST 1/44", "0/1/8", "3")
        self.warten_auf(lambda: freigeben.wartend, "Nicht gesendet")
        self.seite.fill('form[name=neues_Fahrzeug] [name=Besatzung]', "0/1/7")
        self.seite.press('form[name=neues_Fahrzeug] [name=Besatzung]', 'Enter')
        freigeben()
        self.warten_auf(lambda: Fahrzeug.objects.get().Mannschaft == 7, "Korrektur nicht gesendet")
        expect(self.seite.locator('form[name=neues_Fahrzeug] [name=Besatzung]')).to_have_value("")
        expect(self.seite.locator('#toasts .Toast')).to_have_count(0)

    # --- Spaete und verlorene Antworten, zwei Geraete ------------------------
    def test_wiederholte_staerke_ueberschreibt_keine_korrektur(self):
        form, toasts = self.seite.locator('form[name=neues_Fahrzeug]'), self.seite.locator('#toasts')
        self.verlieren("**/Fahrzeug/neu")
        self.fahrzeug_senden("MST 1/44", "0/1/8", "4")
        expect(toasts).to_contain_text("Bitte erneut absenden")
        self.senden('/Fahrzeug/neu', {'Name': "MST 1/44", 'Besatzung': "0/1/6", 'Atemschutz': "2"})
        expect(self.seite.locator('#Fahrzeugliste')).to_contain_text("0/1/6 (2 AGT)")
        form.locator('input[type=submit]').click()
        expect(toasts).to_contain_text("wurde inzwischen 0/1/6 (2 AGT) eingetragen")
        self.assertEqual(Fahrzeug.objects.get().Mannschaft, 6)
        # Erst jetzt ist es Absicht
        form.locator('input[type=submit]').click()
        self.warten_auf(lambda: Fahrzeug.objects.get().Mannschaft == 8, "Nicht gespeichert")
        # Die eigene Aenderung ist kein Konflikt, auch bevor die Anzeige nachzieht
        expect(toasts.locator('.Toast')).to_have_count(0)
        self.seite.route("**/state", lambda route: route.abort())
        for mannschaft in (3, 2):
            self.fahrzeug_senden("MST 1/44", f"0/1/{mannschaft}", "0")
            self.warten_auf(lambda: Fahrzeug.objects.get().Mannschaft == mannschaft, "Abgelehnt")
            expect(form.locator('select')).to_have_value("")

    def test_wiederholter_zug_ueberschreibt_keine_korrektur(self):
        form, toasts = self.seite.locator('form[name=neuer_Zug]'), self.seite.locator('#toasts')
        self.verlieren("**/Zug")
        for name, wert in (('Name', "zug 1"), ('Besatzung', "0/1/18"), ('Atemschutz', "4")):
            form.locator(f'[name={name}]').fill(wert)
        form.locator('input[type=submit]').click()
        expect(toasts).to_contain_text("Bitte erneut absenden")
        self.senden('/Zug', {'Name': "Zug 1", 'Besatzung': "0/1/12", 'Atemschutz': "2"})
        expect(self.seite.locator('#Staerkeliste')).to_contain_text("0/1/12 (2 AGT)")
        form.locator('input[type=submit]').click()
        expect(toasts).to_contain_text("wurde inzwischen 0/1/12 (2 AGT) eingetragen")

    def test_staerke_senden_bevor_der_erste_stand_geladen_ist(self):
        """Bei langsamer Verbindung dauert das viele Sekunden; es ist kein Konflikt."""
        self.seite.route("**/state", lambda route: None)
        self.seite.reload()
        self.fahrzeug_senden("MST 1/44", "0/1/8", "3")
        self.warten_auf(lambda: Fahrzeug.objects.get().Mannschaft == 8, "Faelschlich als Konflikt abgelehnt")
        form = self.seite.locator('form[name=neuer_Zug]')
        for name, wert in (('Name', "Rettungsdienst"), ('Besatzung', "0/0/9"), ('Atemschutz', "0")):
            form.locator(f'[name={name}]').fill(wert)
        form.locator('input[type=submit]').click()
        self.warten_auf(lambda: ZugExtra.objects.get().Mannschaft == 9, "Faelschlich als Konflikt abgelehnt")

    def test_person_zuruecknehmen_nach_verlorener_antwort(self):
        form = self.seite.locator('form[name=neue_Person]')
        notizen, vorher = form.locator('[name=Notizen]'), Person.objects.get().Notizen
        self.seite.route("**/state", lambda route: route.abort())
        self.seite.click('#Personenliste button')
        self.verlieren("**/Person/neu")
        notizen.fill("Tel 0170-1")
        notizen.press('Enter')
        self.warten_auf(lambda: Person.objects.get().Notizen == "Tel 0170-1", "Nicht gespeichert")
        expect(self.seite.locator('#toasts')).to_contain_text("Keine Antwort")
        notizen.fill(vorher)
        notizen.press('Enter')
        self.warten_auf(lambda: Person.objects.get().Notizen == vorher, "Zuruecknahme verschluckt")

    def test_spaete_antwort_verdeckt_keine_neuere_aenderung(self):
        aufgabe = Aufgabe.objects.create(Einsatz=self.einsatz, Autor=self.user, Text="alt")
        self.seite.click('#Aufgabenliste button')
        freigeben = self.anhalten(f"**/Aufgabe/{aufgabe.pk}")
        self.seite.fill('.Aufgabenform textarea', "Nord")
        self.seite.press('.Aufgabenform textarea', 'Enter')
        self.warten_auf(lambda: freigeben.wartend, "Nicht gesendet")
        self.senden(f'/Aufgabe/{aufgabe.pk}', {'Text': "SUED", 'Vorher': "Nord"})
        text = self.seite.locator('#Aufgabenliste .Aufgabe-text')
        expect(text).to_have_text("SUED")
        freigeben()
        expect(self.seite.locator('.Aufgabenform')).to_have_count(0)
        expect(text).to_have_text("SUED")
        # Grunddaten
        freigeben = self.anhalten("**/Adresse")
        self.seite.fill('#feld-adresse', "Nordweg")
        self.seite.press('#feld-adresse', 'Tab')
        self.warten_auf(lambda: freigeben.wartend, "Nicht gesendet")
        self.senden('/Adresse', {'adresse': "Suedweg", 'Vorher': "Nordweg"})
        self.senden('/Meldung/neu', {'Inhalt': "Stand geladen"})
        expect(self.seite.locator('#Meldungsliste')).to_contain_text("Stand geladen")
        freigeben()
        expect(self.seite.locator('#feld-adresse')).to_have_value("Suedweg")
        expect(self.seite.locator('#feld-adresse-hinweis')).to_contain_text("anderen Gerät geändert")

    def test_kein_zug_ist_dasselbe_wie_keine_auswahl(self):
        self.verlieren("**/Meldung/neu")
        # Wie bei einem Freitext-Ort: nichts vorausgewaehlt
        self.seite.eval_on_selector('#MeldungZug', "e => { e.selectedIndex = 0; }")
        self.melden("Lage unverändert")
        expect(self.seite.locator('#toasts')).to_contain_text("nicht doppelt")
        self.seite.select_option('#MeldungZug', label="Kein Zug")
        self.seite.press('#MeldungInhalt', 'Enter')
        expect(self.seite.locator('#MeldungInhalt')).to_have_value("")
        self.assertEqual(self.meldungen("Lage unverändert"), 1)

    def test_400_ohne_json_ist_unklar(self):
        """So antwortet Django, wenn die Sitzung waehrend der Anfrage endet."""
        def antworten(route):
            route.fetch()
            route.fulfill(status=400, body="<h1>Bad Request</h1>", content_type="text/html")
        self.seite.route("**/Meldung/neu", antworten, times=1)
        self.melden("Trupp 1 vor")
        expect(self.seite.locator('#toasts')).to_contain_text("nicht doppelt")
        self.seite.press('#MeldungInhalt', 'Enter')
        expect(self.seite.locator('#MeldungInhalt')).to_have_value("")
        self.assertEqual(self.meldungen("Trupp 1 vor"), 1)

    def test_vergebener_schluessel_wird_ersetzt(self):
        self.seite.route("**/Meldung/neu", lambda route: route.fulfill(
            status=400, json={'ok': False, 'error': "Bitte noch einmal absenden.", 'schluesselVergeben': True}), times=1)
        gesendet = []
        self.seite.on('request', lambda r: gesendet.append(parse_qs(r.post_data)['Schluessel'][0])
                      if r.url.endswith('/Meldung/neu') else None)
        self.melden("Trupp 1 vor")
        expect(self.seite.locator('#toasts')).to_contain_text("noch einmal")
        self.seite.press('#MeldungInhalt', 'Enter')
        expect(self.seite.locator('#MeldungInhalt')).to_have_value("")
        self.assertEqual((len(gesendet), len(set(gesendet))), (2, 2))

    # --- Verbindung ----------------------------------------------------------
    def test_aufwachen_im_funkloch_ist_nicht_live(self):
        for pfad in (f"/{self.einsatz.pk}", f"/{self.einsatz.pk}/OEL", "/"):
            with self.subTest(pfad):
                self.seite.goto(self.live_server_url + pfad)
                status = self.seite.locator('#verbindungsstatus')
                expect(status).to_contain_text("Live")
                # Eine Abfrage laeuft noch, wenn der Bildschirm ausgeht
                muster = re.compile(r"/state$|/Einsatz/liste")
                self.sichtbarkeit(self.seite, True)
                expect(status).to_have_attribute('data-zustand', 'verbinde')
                self.seite.route(muster, lambda route: None)
                self.sichtbarkeit(self.seite, False)
                self.seite.wait_for_timeout(300)
                expect(status).to_have_attribute('data-zustand', 'verbinde')
                self.seite.unroute(muster)

    def test_antwort_im_hintergrund_macht_nicht_live(self):
        freigeben = self.anhalten("**/state")
        self.warten_auf(lambda: freigeben.wartend, "Nicht abgefragt")
        self.sichtbarkeit(self.seite, True)
        freigeben()
        self.seite.wait_for_timeout(300)
        expect(self.seite.locator('#verbindungsstatus')).to_have_attribute('data-zustand', 'verbinde')
        self.sichtbarkeit(self.seite, False)
        expect(self.seite.locator('#verbindungsstatus')).to_contain_text("Live")

    def test_antwort_von_vor_der_pause_ist_nicht_live(self):
        """Beim Aufwachen wird zuerst verarbeitet, was vor dem Einschlafen ankam."""
        for pfad, muster in ((f"/{self.einsatz.pk}", "**/state"), ("/", "**/Einsatz/liste*")):
            with self.subTest(pfad):
                self.seite.goto(self.live_server_url + pfad)
                status = self.seite.locator('#verbindungsstatus')
                expect(status).to_contain_text("Live")
                freigeben = self.anhalten(muster)
                self.warten_auf(lambda: freigeben.wartend, "Nicht abgefragt")
                self.seite.route(muster, lambda route: None)
                self.sichtbarkeit(self.seite, True)
                self.sichtbarkeit(self.seite, False)
                freigeben()
                self.seite.wait_for_timeout(500)
                expect(status).to_have_attribute('data-zustand', 'verbinde')
                self.seite.unroute(muster)

    def test_stream_kommt_nach_der_neuanmeldung_zurueck(self):
        def nachgebauter_stream(seite):
            seite.add_init_script("""window.streams = []; window.EventSource = class extends EventTarget {
                constructor() { super(); window.streams.push(this); setTimeout(() => this.onopen(), 0); }
                close() { this.zu = true; }
            }""")
        kontext, seite = self.oeffnen(self.user, vorbereiten=nachgebauter_stream)
        status = seite.locator('#verbindungsstatus')
        expect(status).to_have_attribute('data-zustand', 'live')
        # Eine Nachricht im Stream holt den Stand sofort, nicht erst die Kontrolle nach 20 Sekunden
        self.senden('/Meldung/neu', {'Inhalt': "ueber den Stream"})
        melden = "window.streams.at(-1).dispatchEvent(new MessageEvent('change', {data: '{\"version\": 999999}'}))"
        seite.evaluate(melden)
        expect(seite.locator('#Meldungsliste')).to_contain_text("ueber den Stream", timeout=3000)
        kontext.clear_cookies(name=settings.SESSION_COOKIE_NAME)
        seite.evaluate(melden)
        expect(status).to_have_attribute('data-zustand', 'abgemeldet')
        self.anmelden(kontext, self.user)
        expect(status).to_have_attribute('data-zustand', 'live')
        self.assertFalse(seite.evaluate("Boolean(window.streams.at(-1).zu)"))

    # --- Kleinigkeiten in der Bedienung --------------------------------------
    def test_mausrad_aendert_die_agt_nicht(self):
        for name in ('neues_Fahrzeug', 'neuer_Zug'):
            agt = self.seite.locator(f'form[name={name}] [name=Atemschutz]')
            agt.fill("4")
            agt.hover()
            self.seite.mouse.wheel(0, 100)
            self.seite.wait_for_timeout(100)
            self.assertEqual(agt.input_value(), "4")
            # Zu lange Zahlen werden bemaengelt, nicht gekuerzt
            agt.fill("")
            agt.press_sequentially("1234")
            self.assertFalse(agt.evaluate("e => e.checkValidity()"))

    def test_ueberholte_hinweise_verschwinden(self):
        Aufgabe.objects.create(Einsatz=self.einsatz, Autor=self.user, Text="alt")
        toasts = self.seite.locator('#toasts')
        self.seite.click('#Aufgabenliste button')
        self.seite.fill('.Aufgabenform textarea', "neu")
        self.beenden_klicken()
        expect(toasts).to_contain_text("noch nicht beendet")
        self.seite.click('.Aufgabenform >> text=Abbrechen')
        expect(toasts.locator('.Toast')).to_have_count(0)
        nachname = self.seite.locator('form[name=neue_Person] [name=Nachname]')
        nachname.fill("Halb")
        self.seite.click('#Personenliste button')
        expect(toasts).to_contain_text("Verwerfen und")
        nachname.fill("")
        expect(toasts.locator('.Toast')).to_have_count(0)

    def test_verwerfen_gilt_nur_fuer_den_gezeigten_text(self):
        toasts, nachname = self.seite.locator('#toasts'), self.seite.locator('form[name=neue_Person] [name=Nachname]')
        nachname.fill("Halb")
        self.seite.click('#Personenliste button')
        nachname.fill("Halb getippt")
        toasts.get_by_text("Verwerfen und").click()
        expect(nachname).to_have_value("Halb getippt")
        toasts.get_by_text("Verwerfen und").click()
        expect(nachname).to_have_value(Person.objects.get().Nachname)

    def test_ziffern_vorne_ergaenzen_verschiebt_nichts(self):
        staerke = self.seite.locator('form[name=neues_Fahrzeug] [name=Besatzung]')
        staerke.press_sequentially("8")
        staerke.press('Home')
        staerke.press_sequentially("01")
        staerke.press('Tab')
        self.assertEqual(staerke.input_value(), "0/1/8")

    def test_alter_stand_verdeckt_die_eigene_aenderung_nicht(self):
        Aufgabe.objects.create(Einsatz=self.einsatz, Autor=self.user, Text="alt")
        self.seite.click('#Aufgabenliste button')
        # Unterwegs ist noch ein Stand von vor dem Speichern
        self.seite.route("**/state", lambda route: route.abort())
        self.senden('/Meldung/neu', {'Inhalt': "neuer Stand"})
        freigeben = self.anhalten("**/state")
        self.warten_auf(lambda: freigeben.wartend, "Nicht abgefragt")
        self.seite.fill('.Aufgabenform textarea', "neu")
        self.seite.press('.Aufgabenform textarea', 'Enter')
        expect(self.seite.locator('.Aufgabenform')).to_have_count(0)
        self.seite.route("**/state", lambda route: route.abort())
        freigeben()
        expect(self.seite.locator('#Meldungsliste')).to_contain_text("neuer Stand")
        expect(self.seite.locator('#Aufgabenliste .Aufgabe-text')).to_have_text("neu")

    def test_meldungen_auf_dem_handy(self):
        _, seite = self.oeffnen(self.user)
        seite.set_viewport_size({'width': 390, 'height': 700})
        lang = "Person im 2. OG vermisst, Angriffstrupp geht vor. " * 30
        abbrechen = self.verbindung_kappen("**/Meldung/neu", seite)
        seite.fill('#MeldungInhalt', lang)
        seite.press('#MeldungInhalt', 'Enter')
        seite.fill('#MeldungInhalt', "naechste")
        abbrechen()
        expect(seite.locator('#toasts')).to_contain_text("vermisst")
        self.assertLessEqual(seite.locator('#toasts').bounding_box()['height'], 700 * 0.41)
        seite.evaluate("window.scrollTo(0, 0)")
        seite.click('[data-menue=menue-benutzer]')
        knopf = seite.get_by_text("Abmelden")
        self.assertTrue(knopf.evaluate("""e => { const r = e.getBoundingClientRect();
            return document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2) === e; }"""))

    # --- OEL und Startwarnung ------------------------------------------------
    def stelle(self, name):
        return Einsatzstellen.objects.create(Einsatz=self.einsatz, Ort=self.ort, Name=name)

    def test_oel_behaelt_entwuerfe_nach_dem_ende(self):
        self.stelle("Keller")
        _, seite = self.oeffnen(self.user, "/OEL")
        seite.click('#oel-offen summary')
        seite.fill('[name=Notiz]', "Pumpe läuft")
        self.senden('/Einsatzende', {})
        expect(seite.locator('#toasts')).to_contain_text("wurde beendet")
        seite.wait_for_timeout(2500)
        self.assertEqual(seite.input_value('[name=Notiz]'), "Pumpe läuft")

    def test_oel_abgelaufene_anmeldung_sperrt_die_listen_nicht(self):
        self.stelle("Keller")
        kontext, seite = self.oeffnen(self.user, "/OEL")
        seite.click('#oel-offen summary')
        seite.fill('[name=Notiz]', "Pumpe läuft")
        # Die Sitzung endet zwischen der Abfrage des Stands und dem Laden der Listen
        verloren = []

        def ohne_sitzung(route):
            verloren.append(True)
            antwort = Client().get(f'/{self.einsatz.pk}/OEL')
            connection.close()
            route.fulfill(status=200, body=antwort.content.decode(), content_type="text/html")
        seite.route("**/OEL", ohne_sitzung, times=1)
        self.stelle("Garage")
        self.warten_auf(lambda: verloren, "Listen nicht geladen")
        expect(seite.locator('#oel-offen')).to_contain_text("Garage")
        self.assertEqual(seite.locator('[name=Notiz]').first.input_value(), "Pumpe läuft")
        expect(seite.locator('#verbindungsstatus')).to_contain_text("Live")

    def test_oel_haengende_anfrage_ist_nicht_live(self):
        _, seite = self.oeffnen(self.user, "/OEL")
        # Der erste Abgleich nach dem Laden soll durch sein
        seite.wait_for_timeout(2500)
        expect(seite.locator('#verbindungsstatus')).to_contain_text("Live")
        freigeben = self.anhalten("**/OEL", seite)
        self.stelle("Garage")
        self.warten_auf(lambda: freigeben.wartend, "Listen nicht angefordert")
        expect(seite.locator('#verbindungsstatus')).to_contain_text("nicht aktuell")
        freigeben()
        expect(seite.locator('#oel-offen')).to_contain_text("Garage")
        expect(seite.locator('#verbindungsstatus')).to_contain_text("Live")

    def test_funkloch_bei_offenem_stream(self):
        """Der Stream bleibt stehen, es kommen aber keine Lebenszeichen mehr."""
        def stummer_stream(seite):
            seite.clock.install()
            seite.add_init_script("""window.EventSource = class extends EventTarget {
                constructor() { super(); setTimeout(() => this.onopen(), 0); }
                close() {}
            }""")
        _, seite = self.oeffnen(self.user, vorbereiten=stummer_stream)
        status = seite.locator('#verbindungsstatus')
        seite.clock.run_for(1000)
        expect(status).to_have_attribute('data-zustand', 'live')
        seite.route("**/state", lambda route: None)
        seite.clock.run_for(12000)
        expect(status).to_have_attribute('data-zustand', 'live')
        seite.clock.run_for(8000)
        expect(status).to_have_attribute('data-zustand', 'unterbrochen')

    def test_oel_auswahlliste_haelt_die_anzeige_nicht_auf(self):
        self.stelle("Keller")
        einheit = Einheiten.objects.create(Einsatz=self.einsatz, Name="Nord")
        _, seite = self.oeffnen(self.user, "/OEL")
        seite.click('#oel-offen summary')
        auswahl = seite.locator('#oel-offen select').first
        auswahl.select_option(str(einheit.pk))
        auswahl.focus()
        self.stelle("Garage")
        expect(seite.locator('#verbindungsstatus')).to_contain_text("nicht aktuell")
        expect(seite.locator('#oel-offen')).to_contain_text("Garage", timeout=20000)
        self.assertEqual(seite.locator('#oel-offen select').first.input_value(), str(einheit.pk))
        expect(seite.locator('#verbindungsstatus')).to_contain_text("Live")

    def test_oel_meldungen_je_einsatzstelle(self):
        for name in ("Keller", "Garage"):
            self.stelle(name)
        _, seite = self.oeffnen(self.user, "/OEL")
        for eintrag in seite.locator('#oel-offen summary').all():
            eintrag.click()
        formulare = seite.locator('form[name=neueNotiz]')
        self.verlieren("**/notiz", seite)
        formulare.nth(0).locator('textarea').fill("eins")
        formulare.nth(0).locator('input[type=submit]').click()
        expect(seite.locator('#toasts')).to_contain_text("unklar, ob die Notiz")
        formulare.nth(1).locator('textarea').fill("zwei")
        formulare.nth(1).locator('input[type=submit]').click()
        expect(seite.locator('#oel-offen .Notizen')).to_have_count(2)
        expect(seite.locator('#toasts')).to_contain_text("unklar, ob die Notiz")

    def test_warnung_wenn_skripte_fehlen(self):
        # Animation vorspulen statt 20 Sekunden zu warten
        vorspulen = "document.getAnimations().forEach(a => a.finish())"
        self.seite.evaluate(vorspulen)
        expect(self.seite.locator('.Startwarnung')).to_be_hidden()
        self.seite.route("**/status.js", lambda route: route.abort())
        self.seite.reload()
        self.seite.evaluate(vorspulen)
        expect(self.seite.locator('.Startwarnung')).to_be_visible()
        # Die Uebersicht braucht auch basis.js
        self.seite.route("**/basis.js", lambda route: route.abort())
        self.seite.goto(self.live_server_url)
        self.seite.evaluate(vorspulen)
        expect(self.seite.locator('.Startwarnung')).to_be_visible()
