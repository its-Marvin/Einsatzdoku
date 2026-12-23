"""Browsertests fuer das Verhalten bei langsamer oder gestoerter Verbindung.

Laufen nur mit PostgreSQL (der Testserver arbeitet mit mehreren Threads) und
installiertem Playwright, siehe requirements-dev.txt. Der Testserver kann keine
Server-Sent-Events, die Seiten fragen deshalb alle drei Sekunden ab.
"""
import os
import re
from unittest import mock, skipUnless

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.db import connection
from django.test import Client

from doku.models import Aufgabe, Einheiten, Einsatz, Einsatzstellen, Fahrzeug, Meldung, Person
from doku.tests import EinsatzTestMixin

try:
    from playwright.sync_api import expect, sync_playwright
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
        self.anmelden(kontext, benutzer)
        seite = kontext.new_page()
        if vorbereiten:
            vorbereiten(seite)
        seite.goto(f"{self.live_server_url}/{self.einsatz.pk}{pfad}")
        expect(seite.locator('#verbindungsstatus')).to_contain_text("Live")
        return kontext, seite

    def senden(self, pfad, daten, benutzer=None):
        """Eine Eingabe von einem anderen Geraet."""
        antwort = self.client_fuer(benutzer or self.bert).post(f'/{self.einsatz.pk}{pfad}', daten, **FETCH)
        self.assertEqual(antwort.status_code, 200, antwort.content)

    def anhalten(self, muster, seite=None):
        """Haelt Antworten zurueck, bis die zurueckgegebene Funktion aufgerufen wird."""
        wartend, frei = [], []

        def zurueckhalten(route):
            antwort = route.fetch(max_redirects=0)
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

    # --- Meldungen -----------------------------------------------------------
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

    # --- Notizen und Aufgaben ------------------------------------------------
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
        # Animation vorspulen statt zehn Sekunden zu warten
        vorspulen = "document.getAnimations().forEach(a => a.finish())"
        self.seite.evaluate(vorspulen)
        expect(self.seite.locator('.Startwarnung')).to_be_hidden()
        self.seite.route("**/status.js", lambda route: route.abort())
        self.seite.reload()
        self.seite.evaluate(vorspulen)
        expect(self.seite.locator('.Startwarnung')).to_be_visible()
