"""Regressionstests fuer Sicherheit, Zuverlaessigkeit und Mehrbenutzerbetrieb."""
import asyncio
import datetime
import importlib
import io
import json
import os
import re
import threading
from unittest import mock, skipUnless

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, transaction
from django.db.models import ProtectedError
from django.templatetags.static import static
from django.test import Client, SimpleTestCase, TestCase, TransactionTestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from doku import live, pdf
from doku.anmeldung import MAX_FEHLVERSUCHE
from doku.forms import ZugForm
from doku.models import (
    Aufgabe, Einheiten, Einsatz, EinsatzRevision, Einsatzstellen, Einsatzstellen_Notizen, Einstellungen, Fahrzeug, Fahrzeuge,
    Logo, Meldung, Ort, Person, Zug, ZugExtra,
)
from doku.pdf import MAX_BLOCK_ZEICHEN, _lokal, _textbloecke
from doku.tests import EinsatzTestMixin
from einsatzdoku import env

FETCH = {'HTTP_X_REQUESTED_WITH': 'fetch', 'HTTP_ACCEPT': 'application/json'}


class Basis(EinsatzTestMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.basisdaten()
        cls.einsatz_befuellen()

    def setUp(self):
        cache.clear()
        self.client.force_login(self.user)
        self.anonym = Client()

    def url(self, name, *args):
        return reverse(f'doku:{name}', args=args or [self.einsatz.pk])

    def senden(self, name, daten=None, *args):
        return self.client.post(self.url(name, *args), daten or {}, **FETCH)

    def beenden(self):
        Einsatz.objects.filter(pk=self.einsatz.pk).update(Ende=timezone.now())


class StaerkeTests(Basis):
    def test_aehnliche_zugnamen_werden_nicht_doppelt_gezaehlt(self):
        zug10 = Zug.objects.create(Name="Zug 10")
        typ = Fahrzeuge.objects.create(Funkname="X 10", Ort=self.ort, Typ="LF", Zug=zug10)
        Fahrzeug.objects.create(Name=typ, Zugfuehrer=0, Gruppenfuehrer=1, Mannschaft=8, Atemschutz=2,
                                Einsatz=self.einsatz, Autor=self.user)
        summe = self.client.get(self.url('einsatzState')).json()['staerken']
        self.assertEqual(summe["Zug 1"]['mannschaft'], 5)
        self.assertEqual(summe["Zug 10"]['mannschaft'], 8)
        self.assertEqual(summe['Gesamt']['mannschaft'], 5 + 8 + 3)

    def test_externer_zug_mit_gleichem_namen_ersetzt_eigenen_nicht(self):
        ZugExtra.objects.create(Name="Zug 1", Zugfuehrer=0, Gruppenfuehrer=0, Mannschaft=2, Atemschutz=0,
                                Einsatz=self.einsatz)
        summe = self.client.get(self.url('einsatzState')).json()['staerken']
        self.assertEqual(summe["Zug 1"]['mannschaft'], 5)
        self.assertEqual(summe["Zug 1 (extern)"]['mannschaft'], 2)

    def test_name_gesamt_ist_reserviert(self):
        self.assertEqual(self.senden('neuerZug', {'Name': "Gesamt", 'Besatzung': "0/1/2", 'Atemschutz': "0"}).status_code, 400)


class EingabeTests(Basis):
    def test_ungueltige_staerken(self):
        for besatzung, agt in (("-5/1/2", "0"), ("0/1/500", "0"), ("0/1", "0"), ("0/1/5", "abc"), ("", "0"), ("0/1/²", "0")):
            with self.subTest(besatzung=besatzung, agt=agt):
                antwort = self.senden('neuesFahrzeug',
                                      {'Name': self.fahrzeugtyp.pk, 'Besatzung': besatzung, 'Atemschutz': agt})
                self.assertEqual(antwort.status_code, 400)
                self.assertTrue(antwort.json()['error'])
        self.fahrzeug.refresh_from_db()
        self.assertEqual(self.fahrzeug.Mannschaft, 5)

    def test_leere_meldung_wird_abgelehnt(self):
        anzahl = Meldung.objects.count()
        self.assertEqual(self.senden('neueMeldung', {'Inhalt': "  \n ", 'Zug': "Zug 1: "}).status_code, 400)
        self.assertEqual(Meldung.objects.count(), anzahl)

    def test_zu_langer_name(self):
        antwort = self.senden('neuePerson', {'Nachname': "N" * 51, 'Vorname': "V", 'Rolle': "R"})
        self.assertEqual(antwort.status_code, 400)

    def test_einsatznummer(self):
        for eingabe, status, erwartet in (("202612345678901234", 200, 202612345678901234), ("", 200, None),
                                          ("1" * 19, 400, None), ("-1", 400, None)):
            with self.subTest(eingabe=eingabe):
                self.assertEqual(self.senden('einsatznummer', {'extENr': eingabe}).status_code, status)
                self.einsatz.refresh_from_db()
                self.assertEqual(self.einsatz.extNummer, erwartet)

    def test_ort_per_plz_trotz_doppeltem_kuerzel(self):
        Ort.objects.create(PLZ=54321, Kurzname="MST", Langname="Musterstedt")
        antwort = self.client.post(reverse('doku:neuerEinsatz'),
                                   {'Ort': "54321", 'Stichwort': "B3", 'Adresse': ""}, **FETCH)
        self.assertEqual(antwort.status_code, 200)
        self.assertEqual(Einsatz.objects.latest('pk').Ort_id, 54321)

    def test_umbenannter_freitext_ort_legt_startseite_nicht_lahm(self):
        Ort.objects.filter(PLZ=0).update(Langname="Sonstiges", Kurzname="SON")
        self.assertEqual(self.client.get(reverse('doku:index')).status_code, 200)


class EinsatzendeTests(Basis):
    def test_get_beendet_keinen_einsatz(self):
        self.assertEqual(self.client.get(self.url('einsatzende')).status_code, 405)
        self.einsatz.refresh_from_db()
        self.assertIsNone(self.einsatz.Ende)

    def test_schreibende_adressen_nur_per_post(self):
        for name in ('neueMeldung', 'neuePerson', 'neuesFahrzeug', 'neuerZug', 'adresse', 'einsatzleiter'):
            self.assertEqual(self.client.get(self.url(name)).status_code, 405, name)

    def test_zweites_ende_verschiebt_zeitstempel_nicht(self):
        self.senden('einsatzende')
        self.einsatz.refresh_from_db()
        ende = self.einsatz.Ende
        self.assertEqual(self.senden('einsatzende').status_code, 200)
        self.einsatz.refresh_from_db()
        self.assertEqual(self.einsatz.Ende, ende)

    def test_nach_ende_ist_alles_gesperrt(self):
        stelle = Einsatzstellen.objects.create(Einsatz=self.einsatz, Ort=self.ort, Name="Keller")
        self.beenden()
        anzahl = Meldung.objects.count()
        for name, daten in (('neueMeldung', {'Inhalt': "x"}), ('adresse', {'adresse': "x"}),
                            ('einsatzleiter', {'einsatzleiter': "x"}), ('einsatznummer', {'extENr': "1"}),
                            ('neuePerson', {'Nachname': "x", 'Vorname': "x", 'Rolle': "x"}),
                            ('oel', {'Name': "Einheit"}),
                            ('oel', {'neueEinsatzstelle': "1", 'Name': "x", 'Ort': "12345"})):
            with self.subTest(name=name):
                antwort = self.senden(name, daten)
                self.assertEqual(antwort.status_code, 403)
                self.assertIn("beendet", antwort.json()['error'])
        self.assertEqual(self.senden('neueNotiz', {'Notiz': "x"}, self.einsatz.pk, stelle.pk).status_code, 403)
        self.assertEqual(Meldung.objects.count(), anzahl)

    def test_luecken_duerfen_nach_ende_gefuellt_werden(self):
        Einsatz.objects.filter(pk=self.einsatz.pk).update(Einsatzleiter="")
        self.beenden()
        self.assertEqual(self.senden('einsatzleiter', {'einsatzleiter': "Nachtrag"}).status_code, 200)


class WiederholungTests(Basis):
    SCHLUESSEL = "0b7c1c1e-3a53-4d0e-9d0a-1f6d2a7f0001"

    def test_wiederholte_meldung_entsteht_nur_einmal(self):
        daten = {'Inhalt': "Wasser marsch", 'Schluessel': self.SCHLUESSEL}
        for _ in range(2):
            self.assertEqual(self.senden('neueMeldung', daten).status_code, 200)
        self.assertEqual(Meldung.objects.filter(Inhalt="Wasser marsch").count(), 1)

    def test_wiederholung_nach_einsatzende_ist_kein_fehler(self):
        daten = {'Inhalt': "Feuer aus", 'Schluessel': self.SCHLUESSEL}
        self.senden('neueMeldung', daten)
        self.beenden()
        self.assertEqual(self.senden('neueMeldung', daten).status_code, 200)

    def test_wiederholte_einsatzstelle_entsteht_nur_einmal(self):
        daten = {'neueEinsatzstelle': "1", 'Name': "Keller", 'Ort': "12345", 'Schluessel': self.SCHLUESSEL}
        for _ in range(2):
            self.assertEqual(self.senden('oel', daten).status_code, 200)
        self.assertEqual(Einsatzstellen.objects.count(), 1)


class AufgabenTests(Basis):
    def setUp(self):
        super().setUp()
        self.aufgabe = Aufgabe.objects.create(Einsatz=self.einsatz, Autor=self.user, Text="Bauhof anrufen")

    def aendern(self, **daten):
        antwort = self.senden('aufgabe', daten, self.einsatz.pk, self.aufgabe.pk)
        self.aufgabe.refresh_from_db()
        return antwort

    def test_anlegen_erscheint_im_zustand_und_auf_der_seite(self):
        daten = {'Text': " Kanal <b>prüfen</b>\r\nNordseite ", 'Schluessel': WiederholungTests.SCHLUESSEL}
        vorher = EinsatzRevision.get_version(self.einsatz.pk)
        for _ in range(2):
            self.assertEqual(self.senden('neueAufgabe', daten).status_code, 200)
        self.assertEqual(EinsatzRevision.get_version(self.einsatz.pk), vorher + 1)
        aufgaben = self.client.get(self.url('einsatzState')).json()['aufgaben']
        self.assertEqual([a['Text'] for a in aufgaben], ["Bauhof anrufen", "Kanal <b>prüfen</b>\nNordseite"])
        self.assertContains(self.client.get(self.url('einsatz')), "Kanal &lt;b&gt;prüfen&lt;/b&gt;")

    def test_ungueltiger_text_wird_abgelehnt(self):
        for text in ("", "  ", "x" * 501):
            self.assertEqual(self.senden('neueAufgabe', {'Text': text}).status_code, 400)
            self.assertEqual(self.aendern(Text=text, Vorher="Bauhof anrufen").status_code, 400)
        self.assertEqual(self.aendern().status_code, 400)
        self.assertEqual([a.Text for a in Aufgabe.objects.all()], ["Bauhof anrufen"])

    def test_abhaken_und_wieder_oeffnen(self):
        self.assertEqual(self.aendern(Erledigt="1").status_code, 200)
        zeitpunkt = self.aufgabe.Erledigt
        self.assertIsNotNone(zeitpunkt)
        # Ein zweites Geraet hakt dieselbe Aufgabe ab: der Zeitpunkt bleibt
        self.aendern(Erledigt="1")
        self.assertEqual(self.aufgabe.Erledigt, zeitpunkt)
        self.aendern(Erledigt="0")
        self.assertIsNone(self.aufgabe.Erledigt)

    def test_erledigte_stehen_unten(self):
        self.aendern(Erledigt="1")
        self.senden('neueAufgabe', {'Text': "offen"})
        aufgaben = self.client.get(self.url('einsatzState')).json()['aufgaben']
        self.assertEqual([a['Text'] for a in aufgaben], ["offen", "Bauhof anrufen"])

    def test_fremde_aenderung_wird_nicht_ueberschrieben(self):
        self.assertEqual(self.aendern(Text="Bauhof informiert", Vorher="Bauhof anrufen").status_code, 200)
        self.assertEqual(self.aendern(Text="THW anrufen", Vorher="Bauhof anrufen").status_code, 400)
        self.assertEqual(self.aufgabe.Text, "Bauhof informiert")
        # Wiederholung nach verlorener Antwort ist kein Konflikt
        self.assertEqual(self.aendern(Text="Bauhof informiert", Vorher="Bauhof anrufen").status_code, 200)

    def test_nur_im_eigenen_einsatz_angemeldet_und_vor_dem_ende(self):
        fremd = Einsatz.objects.create(Stichwort=self.einsatz.Stichwort, Ort=self.ort)
        self.assertEqual(self.senden('aufgabe', {'Erledigt': "1"}, fremd.pk, self.aufgabe.pk).status_code, 404)
        self.assertEqual(self.anonym.post(self.url('neueAufgabe'), {'Text': "x"}, **FETCH).status_code, 401)
        self.beenden()
        self.assertEqual(self.aendern(Erledigt="1").status_code, 403)
        self.assertEqual(self.senden('neueAufgabe', {'Text': "x"}).status_code, 403)
        self.assertIsNone(self.aufgabe.Erledigt)
        self.assertNotContains(self.client.get(self.url('einsatz')), 'name="neue_Aufgabe"')


class OelAbsicherungTests(Basis):
    def setUp(self):
        super().setUp()
        self.fremder = Einsatz.objects.create(Stichwort=self.stichwort, Adresse="Anderswo", Ort=self.ort)
        self.stelle = Einsatzstellen.objects.create(Einsatz=self.einsatz, Ort=self.ort, Name="Keller")
        self.einheit = Einheiten.objects.create(Einsatz=self.einsatz, Name="A")

    def test_objekte_fremder_einsaetze_sind_tabu(self):
        fremde_einheit = Einheiten.objects.create(Einsatz=self.fremder, Name="F")
        faelle = (
            self.senden('oel', {'Einsatzstelle': self.stelle.pk, 'Einheit': self.einheit.pk}, self.fremder.pk),
            self.senden('oel', {'Einsatzstelle': self.stelle.pk, 'Einheit': fremde_einheit.pk}),
        )
        self.assertEqual([f.status_code for f in faelle], [400, 400])
        self.assertEqual(self.senden('neueNotiz', {'Notiz': "x"}, self.fremder.pk, self.stelle.pk).status_code, 404)
        self.stelle.refresh_from_db()
        self.assertIsNone(self.stelle.Einheit)

    def test_ohne_einheit_nicht_abschliessbar(self):
        antwort = self.senden('oel', {'Einsatzstelle': self.stelle.pk, 'DONE': "1"})
        self.assertEqual(antwort.status_code, 400)
        self.assertNotIn("NoneType", antwort.json()['error'])

    def test_doppelte_aktionen_erzeugen_keine_doppelten_meldungen(self):
        vorher = Meldung.objects.count()
        for _ in range(2):
            self.senden('oel', {'Einsatzstelle': self.stelle.pk, 'Einheit': self.einheit.pk})
        for _ in range(2):
            self.senden('oel', {'Einsatzstelle': self.stelle.pk, 'DONE': "1"})
        self.assertEqual(Meldung.objects.count(), vorher + 2)

    def test_zweite_einheit_verdraengt_erste_nicht(self):
        andere = Einheiten.objects.create(Einsatz=self.einsatz, Name="B")
        self.senden('oel', {'Einsatzstelle': self.stelle.pk, 'Einheit': self.einheit.pk})
        antwort = self.senden('oel', {'Einsatzstelle': self.stelle.pk, 'Einheit': andere.pk})
        self.assertEqual(antwort.status_code, 400)
        self.stelle.refresh_from_db()
        self.assertEqual(self.stelle.Einheit, self.einheit)

    def test_sonderzeichen_werden_nicht_doppelt_maskiert(self):
        self.senden('oel', {'neueEinsatzstelle': "1", 'Name': "Halle", 'Ort': "0", 'Freitext': "Müller & Söhne"})
        self.assertIn("Müller & Söhne", Meldung.objects.latest('pk').Inhalt)
        self.assertNotContains(self.client.get(self.url('oel')), "&amp;amp;")

    def test_migration_demaskiert_altbestand(self):
        notiz = Einsatzstellen_Notizen.objects.create(Einsatz=self.einsatz, Einsatzstelle=self.stelle,
                                                      Notiz="A &amp; B &#x27;C&#x27; &amp;lt;")
        migration = importlib.import_module('doku.migrations.0005_oel_texte_ohne_maskierung')
        migration.vorwaerts(apps, None)
        notiz.refresh_from_db()
        self.assertEqual(notiz.Notiz, "A & B 'C' &lt;")
        migration.rueckwaerts(apps, None)
        notiz.refresh_from_db()
        self.assertEqual(notiz.Notiz, "A &amp; B &#x27;C&#x27; &amp;lt;")


class LesezugriffTests(Basis):
    def test_personen_nur_mit_anmeldung(self):
        self.assertEqual(self.anonym.get(self.url('einsatzState')).json()['personen'], [])
        self.assertEqual(len(self.client.get(self.url('einsatzState')).json()['personen']), 1)

    def test_zustand_meldet_abgelaufene_anmeldung(self):
        """Der Browser erkennt daran, dass die Personenliste nur wegen der Sitzung leer ist."""
        self.assertEqual(self.client.get(self.url('einsatzState')).json()['benutzer'],
                         {'pk': self.user.pk, 'name': "Max Müller"})
        self.assertIsNone(self.anonym.get(self.url('einsatzState')).json()['benutzer'])
        self.assertNotContains(self.anonym.get(self.url('einsatz')), "Schmidt")

    def test_pdf_nur_mit_anmeldung(self):
        antwort = self.anonym.get(self.url('einsatzPDFExport'))
        self.assertEqual(antwort.status_code, 302)
        self.assertIn('/Benutzer/login', antwort['Location'])

    def test_abgeschaltetes_lesen_sperrt_alle_leseadressen(self):
        Einstellungen.objects.update(LesenOhneAnmeldung=False)
        adressen = [self.url(n) for n in ('einsatz', 'einsatzState', 'einsatzEvents', 'oel', 'Meldung', 'summePersonal')]
        adressen += [reverse(f'doku:{n}') for n in ('index', 'index_training', 'einsatzListe', 'alleEinsaetze',
                                                    'alleTrainingsEinsaetze')]
        adressen += [reverse('doku:einsatzArchiv', args=[2026]), reverse('doku:getOrt', args=[12345]),
                     reverse('doku:getZug', args=[self.zug.pk]), reverse('doku:getStichwort', args=["B3"])]
        for adresse in adressen:
            with self.subTest(adresse=adresse):
                self.assertEqual(self.anonym.get(adresse).status_code, 302)
                self.assertEqual(self.anonym.get(adresse, **FETCH).status_code, 401)
                # Der Stream selbst ist in EinsatzEventsTests abgedeckt; ihn hier zu
                # schliessen wuerde die Testverbindung zur Datenbank beenden
                if not adresse.endswith('/events'):
                    self.assertEqual(self.client.get(adresse).status_code, 200)

    def test_unbekannter_einsatz_ist_404(self):
        for name in ('einsatz', 'oel', 'einsatzPDFExport', 'einsatzEvents'):
            self.assertEqual(self.client.get(self.url(name, 999999)).status_code, 404, name)

    def test_abgelaufene_sitzung_nennt_anmeldeseite(self):
        antwort = self.anonym.post(self.url('neueMeldung'), {'Inhalt': "x"}, **FETCH)
        self.assertEqual(antwort.status_code, 401)
        self.assertIn('login', antwort.json())

    def test_kein_script_aus_eingaben(self):
        Einsatz.objects.filter(pk=self.einsatz.pk).update(OrtFrei="${alert(1)}`</script><script>alert(2)")
        for name in ('einsatz', 'oel'):
            html = self.client.get(self.url(name)).content.decode()
            self.assertNotIn("<script>", html)


class EffizienzTests(Basis):
    def test_abfragen_haengen_nicht_von_der_zahl_der_meldungen_ab(self):
        def zaehlen():
            zahlen = []
            for name in ('einsatz', 'einsatzState', 'einsatzPDFExport', 'oel'):
                with CaptureQueriesContext(connection) as z:
                    self.client.get(self.url(name))
                zahlen.append(len(z))
            return zahlen
        def anlegen(anzahl):
            for i in range(anzahl):
                Meldung.objects.create(Inhalt=str(i), Einsatz=self.einsatz, Autor=self.user, Zug=self.zug)
                stelle = Einsatzstellen.objects.create(Einsatz=self.einsatz, Ort=self.ort, Name=str(i))
                Einsatzstellen_Notizen.objects.create(Einsatz=self.einsatz, Einsatzstelle=stelle, Notiz="n")
                Aufgabe.objects.create(Einsatz=self.einsatz, Autor=self.user, Text=str(i))

        anlegen(1)
        vorher = zaehlen()
        anlegen(30)
        self.assertEqual(zaehlen(), vorher)

    def test_unveraenderter_zustand_ist_304(self):
        for adresse in (self.url('einsatzState'), reverse('doku:einsatzListe'),
                        reverse('doku:einsatzArchiv', args=[2026])):
            etag = self.client.get(adresse)['ETag']
            self.assertEqual(self.client.get(adresse, HTTP_IF_NONE_MATCH=etag).status_code, 304, adresse)
        etag = self.client.get(self.url('einsatzState'))['ETag']
        self.senden('neueMeldung', {'Inhalt': "neu"})
        self.assertEqual(self.client.get(self.url('einsatzState'), HTTP_IF_NONE_MATCH=etag).status_code, 200)

    def test_archiv_trennt_training_und_laufende(self):
        self.beenden()
        jahr = int(self.einsatz.getYear())
        self.einsatz.refresh_from_db()
        liste = self.client.get(reverse('doku:einsatzArchiv', args=[jahr])).json()['einsaetze']
        self.assertEqual([e['nummer'] for e in liste], [self.einsatz.pk])
        training = self.client.get(reverse('doku:einsatzArchiv', args=[jahr]), {'training': 1}).json()['einsaetze']
        self.assertEqual(training, [])


class PdfRobustheitTests(Basis):
    def test_sehr_lange_meldungen_brechen_um(self):
        for inhalt in ("Lage " * 2000, "x" * 9000, "\n".join("Zeile" for _ in range(400))):
            Meldung.objects.create(Inhalt=inhalt, Wichtig=True, Einsatz=self.einsatz, Autor=self.user)
        antwort = self.client.get(self.url('einsatzPDFExport'))
        self.assertEqual(antwort.status_code, 200)
        self.assertTrue(antwort.content.startswith(b'%PDF'))

    def test_aufteilung_verliert_keinen_text(self):
        for text in ("Lage " * 2000, "x" * 9000, "a\n\nb", "", "\n".join(str(i) for i in range(400))):
            bloecke = _textbloecke(text)
            self.assertEqual("".join("".join(bloecke).split()), "".join(text.split()))
            self.assertTrue(all(len(b) <= MAX_BLOCK_ZEICHEN + 25 for b in bloecke))


class AnmeldungTests(Basis):
    ADRESSE = '/Benutzer/login/'

    def test_sperre_nach_zu_vielen_fehlversuchen(self):
        for _ in range(MAX_FEHLVERSUCHE):
            self.anonym.post(self.ADRESSE, {'username': "tester", 'password': "falsch"})
        antwort = self.anonym.post(self.ADRESSE, {'username': "tester", 'password': "geheim"})
        self.assertContains(antwort, "Zu viele Fehlversuche")
        # Andere Geraete sind nicht betroffen
        antwort = self.anonym.post(self.ADRESSE, {'username': "tester", 'password': "geheim"}, REMOTE_ADDR='192.0.2.7')
        self.assertEqual(antwort.status_code, 302)

    def test_gross_kleinschreibung_egal(self):
        self.assertEqual(self.anonym.post(self.ADRESSE, {'username': "Tester", 'password': "geheim"}).status_code, 302)

    def test_passwort_aendern(self):
        antwort = self.client.post('/Benutzer/password_change/', {
            'old_password': "geheim", 'new_password1': "Drehleiter-23", 'new_password2': "Drehleiter-23"})
        self.assertRedirects(antwort, reverse('doku:password_change_done'))

    def test_schwaches_passwort_bei_ersteinrichtung(self):
        with mock.patch('doku.views.User.objects.exists', return_value=False):
            antwort = self.anonym.post(reverse('doku:neuerBenutzer'), {'username': "chef", 'password': "12345678"})
        self.assertEqual(antwort.status_code, 400)
        self.assertFalse(get_user_model().objects.filter(username="chef").exists())

    def test_healthz(self):
        self.assertEqual(self.anonym.get('/healthz').content, b"ok")


class WaechterTests(SimpleTestCase):
    """Ein gemeinsamer Waechter bedient beliebig viele Live-Verbindungen."""

    def test_eine_abfrage_fuer_viele_verbindungen(self):
        versionen, aufrufe = {1: 5, 2: 1}, []

        def lesen(ids):
            aufrufe.append(sorted(ids))
            return dict(versionen)

        async def ablauf():
            w = live.Waechter()
            with w.abonnieren(1) as a, w.abonnieren(1) as b, w.abonnieren(2) as c:
                self.assertEqual(await asyncio.gather(a.naechste(0), b.naechste(0), c.naechste(0)), [5, 5, 1])
                anzahl = len(aufrufe)
                versionen[1] = 6
                self.assertEqual(await asyncio.gather(a.naechste(5), b.naechste(5)), [6, 6])
                self.assertLessEqual(len(aufrufe), anzahl + 2)
                task = w._task
            # Laeuft ohne Fehler aus, sobald niemand mehr zuhoert
            await asyncio.wait_for(task, 2)
            self.assertIsNone(w._task)
            # Nach einer Pause muss der Waechter wieder anlaufen
            with w.abonnieren(2) as d:
                self.assertEqual(await asyncio.wait_for(d.naechste(0), 2), 1)

        with mock.patch.object(live, 'lese_versionen', lesen), mock.patch.object(live, 'ABFRAGE_INTERVALL', 0.01):
            asyncio.run(ablauf())
        self.assertEqual(aufrufe[0], [1, 2])

    def test_datenbankfehler_beendet_den_waechter_nicht(self):
        antworten = [RuntimeError("weg"), {1: 3}]

        def lesen(ids):
            antwort = antworten.pop(0) if len(antworten) > 1 else antworten[0]
            if isinstance(antwort, Exception):
                raise antwort
            return antwort

        async def ablauf():
            with live.Waechter().abonnieren(1) as abo:
                self.assertEqual(await asyncio.wait_for(abo.naechste(0), 2), 3)

        with mock.patch.object(live, 'lese_versionen', lesen), mock.patch.object(live, 'FEHLER_INTERVALL', 0.01), \
                self.assertLogs('doku.live', 'ERROR'):
            asyncio.run(ablauf())


class ZweiteDurchsichtTests(Basis):
    """Fehler aus der Durchsicht vom 23.12.2026."""
    SCHLUESSEL = WiederholungTests.SCHLUESSEL

    def zweiter_einsatz(self):
        return Einsatz.objects.create(Stichwort=self.einsatz.Stichwort, Ort=self.ort)

    def admin(self):
        chef = get_user_model().objects.create_superuser("chef", password="geheim")
        client = Client()
        client.force_login(chef)
        return client

    def test_schluessel_gilt_nur_fuer_denselben_eintrag(self):
        daten = {'Inhalt': "Lage unverändert", 'Schluessel': self.SCHLUESSEL}
        self.senden('neueMeldung', daten)
        self.assertEqual(self.senden('neueMeldung', {**daten, 'Inhalt': "anders"}).status_code, 400)
        self.assertEqual(self.senden('neueMeldung', {**daten, 'Wichtig': "on"}).status_code, 400)
        self.assertEqual(self.senden('neueMeldung', daten, self.zweiter_einsatz().pk).status_code, 400)
        self.assertEqual(self.senden('neueMeldung', daten).status_code, 200)

    def test_anderer_benutzer_im_selben_browser(self):
        antwort = self.client.post(self.url('neueMeldung'), {'Inhalt': "Text von Anna"},
                                   HTTP_X_BENUTZER="99999", **FETCH)
        self.assertEqual((antwort.status_code, antwort.json()['benutzer']['pk']), (409, self.user.pk))
        self.assertFalse(Meldung.objects.filter(Inhalt="Text von Anna").exists())
        antwort = self.client.post(self.url('neueMeldung'), {'Inhalt': "Text von Max"},
                                   HTTP_X_BENUTZER=str(self.user.pk), **FETCH)
        self.assertEqual(antwort.status_code, 200)

    def test_zustand_wird_je_benutzer_unterschieden(self):
        etag = self.client.get(self.url('einsatzState'))['ETag']
        anderer = Client()
        anderer.force_login(get_user_model().objects.create_user("bert"))
        antwort = anderer.get(self.url('einsatzState'), HTTP_IF_NONE_MATCH=etag)
        self.assertEqual((antwort.status_code, antwort.json()['benutzer']['name']), (200, "bert"))

    def test_leere_agt_wird_nicht_als_null_gespeichert(self):
        for name, daten in (('neuesFahrzeug', {'Name': "MST 1/44", 'Besatzung': "0/1/6"}),
                            ('neuerZug', {'Name': "Rettungsdienst", 'Besatzung': "1/0/4"})):
            self.assertEqual(self.senden(name, daten).status_code, 400)
        self.fahrzeug.refresh_from_db()
        self.assertEqual((self.fahrzeug.Mannschaft, self.fahrzeug.Atemschutz), (5, 4))

    def test_mehrfache_eintraege_aus_altbestand_zaehlen_nicht_doppelt(self):
        Fahrzeug.objects.create(Name=self.fahrzeugtyp, Zugfuehrer=0, Gruppenfuehrer=1, Mannschaft=5, Atemschutz=4,
                                Einsatz=self.einsatz, Autor=self.user)
        ZugExtra.objects.create(Name="Rettungsdienst", Zugfuehrer=1, Gruppenfuehrer=0, Mannschaft=3, Atemschutz=0,
                                Einsatz=self.einsatz)
        self.senden('neuesFahrzeug', {'Name': "MST 1/44", 'Besatzung': "0/1/2", 'Atemschutz': "2"})
        self.senden('neuerZug', {'Name': "Rettungsdienst", 'Besatzung': "0/0/2", 'Atemschutz': "0"})
        gesamt = self.client.get(self.url('einsatzState')).json()['staerken']['Gesamt']
        self.assertEqual(gesamt, {'zugfuehrer': 0, 'gruppenfuehrer': 1, 'mannschaft': 4, 'atemschutz': 2})

    def test_externe_einheiten(self):
        def eintragen(name, staerke):
            return self.senden('neuerZug', {'Name': name, 'Besatzung': staerke, 'Atemschutz': "0"}).status_code
        # Gross-/Kleinschreibung ist egal
        self.assertEqual(eintragen("rettungsdienst", "1/0/5"), 200)
        self.assertEqual(ZugExtra.objects.filter(Einsatz=self.einsatz).count(), 1)
        # Gleicher Name wie ein eigener Zug: wird getrennt ausgewiesen
        eintragen("Zug 1", "0/1/2")
        staerken = self.client.get(self.url('einsatzState')).json()['staerken']
        self.assertEqual((staerken['Zug 1']['mannschaft'], staerken['Zug 1 (extern)']['mannschaft']), (5, 2))
        # "Gesamt" ist reserviert, ein Eintrag aus 1.1 bleibt aber korrigierbar
        self.assertEqual(eintragen("gesamt", "0/0/1"), 400)
        ZugExtra.objects.create(Name="Gesamt", Zugfuehrer=0, Gruppenfuehrer=0, Mannschaft=9, Atemschutz=0,
                                Einsatz=self.einsatz)
        self.assertEqual(eintragen("Gesamt", "0/0/0"), 200)
        self.assertEqual(self.client.get(self.url('einsatzState')).json()['staerken']['Gesamt']['mannschaft'], 12)

    def test_grunddaten_konflikt_wird_gemeldet(self):
        self.senden('adresse', {'adresse': "Hauptstr. 5, Hinterhof", 'Vorher': "Hauptstraße 1"})
        antwort = self.senden('adresse', {'adresse': "Hauptstr. 3", 'Vorher': "Hauptstraße 1"})
        self.assertEqual((antwort.status_code, antwort.json()['aktuell']), (400, "Hauptstr. 5, Hinterhof"))
        self.einsatz.refresh_from_db()
        self.assertEqual(self.einsatz.Adresse, "Hauptstr. 5, Hinterhof")
        self.assertEqual(self.senden('einsatznummer', {'extENr': "7", 'Vorher': "2026001"}).status_code, 200)
        self.assertEqual(self.senden('einsatznummer', {'extENr': "8", 'Vorher': "2026001"}).json()['aktuell'], "7")

    def test_nachtrag_nach_dem_ende_darf_wiederholt_werden(self):
        Einsatz.objects.filter(pk=self.einsatz.pk).update(Einsatzleiter="")
        self.beenden()
        for _ in range(2):
            self.assertEqual(self.senden('einsatzleiter', {'einsatzleiter': "Müller", 'Vorher': ""}).status_code, 200)
        self.assertEqual(self.senden('einsatzleiter', {'einsatzleiter': "Meier", 'Vorher': "Müller"}).status_code, 403)

    def test_ungueltiger_altwert_blockiert_andere_felder_nicht(self):
        Einsatz.objects.filter(pk=self.einsatz.pk).update(extNummer=-5)
        self.assertEqual(self.senden('adresse', {'adresse': "Neue Straße 1"}).status_code, 200)

    def test_notizen_einer_person_gehen_nicht_verloren(self):
        name = {'Nachname': "Schmidt", 'Vorname': "Anna"}
        self.assertEqual(self.senden('neuePerson', {**name, 'Rolle': "Zeugin"}).status_code, 400)
        # Wiederholung nach verlorener Antwort
        daten = {**name, 'Rolle': "Eigentümerin", 'Notizen': "vor Ort angetroffen"}
        self.assertEqual(self.senden('neuePerson', daten).status_code, 200)
        # Bewusste Aenderung, danach dieselbe von einem Geraet mit altem Stand
        daten = {'Person': self.person.pk, 'Rolle': "Zeugin", 'Notizen': "", 'Vorher': "vor Ort angetroffen"}
        self.assertEqual(self.senden('neuePerson', daten).status_code, 200)
        self.assertEqual(self.senden('neuePerson', {**daten, 'Notizen': "RTW 1"}).status_code, 400)
        self.person.refresh_from_db()
        self.assertEqual((self.person.Rolle, self.person.Notizen), ("Zeugin", ""))
        fremd = self.zweiter_einsatz()
        self.assertEqual(self.senden('neuePerson', daten, fremd.pk).status_code, 400)

    def test_notizen_nur_mit_anmeldung(self):
        Aufgabe.objects.create(Einsatz=self.einsatz, Autor=self.user, Text="Frau Meier 0171 anrufen")
        self.assertEqual(self.anonym.get(self.url('einsatzState')).json()['aufgaben'], [])
        self.assertNotContains(self.anonym.get(self.url('einsatz')), "Frau Meier")
        self.assertContains(self.client.get(self.url('einsatz')), "Frau Meier")

    def test_unsinnige_eingaben_sind_kein_serverfehler(self):
        ziffern = "9" * 5000
        for name, daten in (('neuesFahrzeug', {'Name': "MST 1/44", 'Besatzung': f"0/1/{ziffern}", 'Atemschutz': "0"}),
                            ('neueMeldung', {'Inhalt': "a\x00b"}), ('neuesFahrzeug', {'Name': "a\x00"}),
                            ('oel', {'Einsatzstelle': ziffern, 'DONE': "1"}), ('neuePerson', {'Person': ziffern})):
            self.assertEqual(self.senden(name, daten).status_code, 400, name)
        for adresse in (reverse('doku:einsatzArchiv', args=[10 ** 30]), '/Stichwort/a%00b'):
            self.assertEqual(self.client.get(adresse).status_code, 404, adresse)

    def test_stammdaten_erreichen_laufende_einsaetze(self):
        beendet = self.zweiter_einsatz()
        Einsatz.objects.filter(pk=beendet.pk).update(Ende=timezone.now())
        vorher = [EinsatzRevision.get_version(e.pk) for e in (self.einsatz, beendet)]
        self.fahrzeugtyp.Zug = Zug.objects.create(Name="Zug 2")
        self.fahrzeugtyp.save()
        nachher = [EinsatzRevision.get_version(e.pk) for e in (self.einsatz, beendet)]
        self.assertGreater(nachher[0], vorher[0])
        self.assertEqual(nachher[1], vorher[1])

    def test_zug_mit_meldungen_ist_nicht_loeschbar(self):
        zug = Zug.objects.create(Name="Zug 9")
        Meldung.objects.create(Inhalt="Zug 9: da", Einsatz=self.einsatz, Autor=self.user, Zug=zug)
        with self.assertRaises(ProtectedError):
            zug.delete()

    def test_schluessel_der_stammdaten_sind_im_admin_fest(self):
        Ort.objects.create(PLZ=22222, Kurzname="ADO", Langname="Adorf")
        admin = self.admin()
        daten = {'PLZ': "12345", 'Kurzname': "ADO", 'Langname': "Adorf 2", 'Farbe': "#bbbbbb"}
        self.assertEqual(admin.post('/admin/doku/ort/22222/change/', daten).status_code, 302)
        self.assertEqual(Ort.objects.get(PLZ=22222).Langname, "Adorf 2")
        self.assertEqual(Ort.objects.get(PLZ=12345).Langname, "Musterstadt")
        # Neu anlegen geht weiterhin, aber nicht ueber einen vorhandenen Ort
        self.assertEqual(admin.post('/admin/doku/ort/add/', daten).status_code, 200)
        self.assertEqual(admin.post('/admin/doku/ort/add/', {**daten, 'PLZ': "33333"}).status_code, 302)
        for pfad in ('stichwort/B3', 'fahrzeuge/MST 1_2F44'):
            self.assertContains(admin.get(f'/admin/doku/{pfad}/change/'), 'class="readonly"')

    def test_admin_anmeldung_ist_begrenzt(self):
        self.admin()
        def anmelden(passwort):
            return self.anonym.post('/admin/login/', {'username': "chef", 'password': passwort})
        for _ in range(MAX_FEHLVERSUCHE):
            anmelden("falsch")
        self.assertContains(anmelden("geheim"), "Zu viele Fehlversuche")
        cache.clear()
        self.assertEqual(anmelden("geheim").status_code, 302)

    def test_admin_anmeldung_nur_fuer_mitarbeiter(self):
        antwort = self.anonym.post('/admin/login/', {'username': "tester", 'password': "geheim"})
        self.assertEqual(antwort.status_code, 200)

    def test_gefaelschte_adresse_umgeht_die_begrenzung_nicht(self):
        def versuch(i):
            return self.anonym.post(reverse('doku:login'), {'username': "tester", 'password': "falsch"},
                                    HTTP_X_FORWARDED_FOR=f"10.0.0.{i}")
        for i in range(MAX_FEHLVERSUCHE):
            versuch(i)
        self.assertContains(versuch(99), "Zu viele Fehlversuche")
        with self.settings(HINTER_PROXY=True):
            self.assertNotContains(versuch(100), "Zu viele Fehlversuche")

    def test_archivstand_aendert_sich_bei_nachtraegen(self):
        Einsatz.objects.filter(pk=self.einsatz.pk).update(extNummer=None)
        self.beenden()
        etag = self.client.get(reverse('doku:einsatzListe'))['ETag']
        self.senden('einsatznummer', {'extENr': "77"})
        self.assertEqual(self.client.get(reverse('doku:einsatzListe'), HTTP_IF_NONE_MATCH=etag).status_code, 200)

    def test_doppelte_stunde_nennt_die_zeitzone(self):
        for utc, text in ((0, "02:30 MESZ"), (1, "02:30 MEZ"), (2, "03:30")):
            zeitpunkt = datetime.datetime(2026, 10, 25, utc, 30, tzinfo=datetime.UTC)
            self.assertEqual(_lokal(zeitpunkt), f"25.10.2026 {text}")

    def test_pdf_mit_sehr_breiten_woertern(self):
        for text in ("W" * 21 + " ", "W" * 200, "\n", "W " * 3):
            for wichtig in (True, False):
                Meldung.objects.create(Inhalt=(text * 5000)[:10000], Wichtig=wichtig, Einsatz=self.einsatz,
                                       Autor=self.user)
        self.assertEqual(self.client.get(self.url('einsatzPDFExport')).content[:4], b"%PDF")


class DritteDurchsichtTests(Basis):
    """Fehler aus der dritten Durchsicht vom 23.12.2026."""
    SCHLUESSEL = WiederholungTests.SCHLUESSEL

    def staerken(self):
        return self.client.get(self.url('einsatzState')).json()['staerken']

    def test_externe_einheit_unter_angezeigtem_namen_korrigieren(self):
        """Der Bildschirm zeigt "Zug 1 (extern)", gespeichert ist "Zug 1"."""
        def eintragen(name, mannschaft):
            antwort = self.senden('neuerZug', {'Name': name, 'Besatzung': f"0/0/{mannschaft}", 'Atemschutz': "0"})
            self.assertEqual(antwort.status_code, 200, antwort.content)
        vorher, anzahl = self.staerken()['Gesamt']['mannschaft'], ZugExtra.objects.count()
        eintragen("Zug 1", 18)
        for name in ("Zug 1 (extern)", "zug 1 (EXTERN)", "Zug 1  (extern)", "Zug 1"):
            eintragen(name, 12)
            self.assertEqual(self.staerken()['Gesamt']['mannschaft'], vorher + 12, name)
            self.assertEqual(self.staerken()['Zug 1 (extern)']['mannschaft'], 12)
        self.assertEqual(ZugExtra.objects.count(), anzahl + 1)

    def test_externe_einheiten_aus_altbestand(self):
        ZugExtra.objects.all().delete()
        for name in ("Zug 1", "Zug 1 (extern)", "DRK ", "THW", "THW (extern)"):
            ZugExtra.objects.create(Einsatz=self.einsatz, Name=name, Zugfuehrer=0, Gruppenfuehrer=0, Mannschaft=5,
                                    Atemschutz=0)
        for name in ("Zug 1 (extern)", "DRK", "THW (extern)"):
            self.senden('neuerZug', {'Name': name, 'Besatzung': "0/0/2", 'Atemschutz': "0"})
        staerken = self.staerken()
        self.assertEqual({n: staerken[n]['mannschaft'] for n in ("Zug 1 (extern)", "DRK", "THW", "THW (extern)")},
                         {"Zug 1 (extern)": 2, "DRK": 2, "THW": 5, "THW (extern)": 2})
        self.assertEqual(ZugExtra.objects.count(), 5)

    def test_gesamt_auch_mit_zusatz_reserviert(self):
        for name in ("Gesamt", "gesamt (extern)"):
            antwort = self.senden('neuerZug', {'Name': name, 'Besatzung': "0/0/2", 'Atemschutz': "0"})
            self.assertEqual(antwort.status_code, 400)
        self.assertFalse(ZugForm({'Name': "GESAMT", 'Farbe': "#bbbbbb"}).is_valid())
        self.assertTrue(ZugForm({'Name': "Zug 9", 'Farbe': "#bbbbbb"}).is_valid())

    def person_aendern(self, **daten):
        return self.senden('neuePerson', {'Person': self.person.pk, 'Rolle': "Zeugin", 'VorherRolle': "Zeugin",
                                          'Notizen': "", 'Vorher': "", **daten})

    def test_person_von_zwei_geraeten(self):
        self.person = Person.objects.create(Einsatz=self.einsatz, Nachname="Kern", Vorname="Ida", Rolle="Zeugin")
        # A hat noch "Zeugin" vor sich und ergaenzt nur die Notizen
        self.assertEqual(self.person_aendern(Rolle="Verletzte").status_code, 200)
        self.assertEqual(self.person_aendern(Notizen="RTW 1").status_code, 200)
        self.person.refresh_from_db()
        self.assertEqual((self.person.Rolle, self.person.Notizen), ("Verletzte", "RTW 1"))
        # Beide haben die Rolle geaendert
        antwort = self.person_aendern(Rolle="Fahrerin", Notizen="RTW 1", Vorher="RTW 1")
        self.assertEqual(antwort.status_code, 400)
        self.assertIn("Rolle „Verletzte“", antwort.json()['error'])
        self.assertEqual(antwort.json()['aktuell'], {'Rolle': "Verletzte", 'Notizen': "RTW 1"})
        self.person.refresh_from_db()
        self.assertEqual(self.person.Rolle, "Verletzte")

    def test_altbestand_mit_leerzeichen_am_rand(self):
        """Version 1.1 hat Eingaben ungekuerzt gespeichert."""
        Einsatz.objects.filter(pk=self.einsatz.pk).update(Adresse="Hauptstr. 3 ", Einsatzleiter=" Meier", extNummer=-5)
        for name, feld, alt, neu in (('adresse', 'adresse', "Hauptstr. 3 ", "Hauptstr. 5"),
                                     ('einsatzleiter', 'einsatzleiter', " Meier", "Schulze"),
                                     ('einsatznummer', 'extENr', "-5", "17")):
            self.assertEqual(self.senden(name, {feld: neu, 'Vorher': "fremd" if feld != 'extENr' else "4"}).status_code, 400)
            antwort = self.senden(name, {feld: neu, 'Vorher': alt})
            self.assertEqual(antwort.status_code, 200, antwort.content)
        self.einsatz.refresh_from_db()
        self.assertEqual((self.einsatz.Adresse, self.einsatz.Einsatzleiter, self.einsatz.extNummer),
                         ("Hauptstr. 5", "Schulze", 17))
        self.person = Person.objects.create(Einsatz=self.einsatz, Nachname="Kern ", Vorname="Ida", Rolle="Zeugin ",
                                            Notizen="RTW 1 ")
        self.assertEqual(self.person_aendern(Rolle="Fahrerin", VorherRolle="Zeugin ", Notizen="RTW 2",
                                             Vorher="RTW 1 ").status_code, 200)
        # Keine zweite Kern, Ida
        daten = {'Nachname': "Kern", 'Vorname': "Ida", 'Rolle': "Zeugin"}
        self.assertEqual(self.senden('neuePerson', daten).status_code, 400)

    def test_wiederholung_einer_inzwischen_geaenderten_aufgabe(self):
        daten = {'Text': "Pumpe holen", 'Schluessel': self.SCHLUESSEL}
        self.senden('neueAufgabe', daten)
        Aufgabe.objects.update(Text="Pumpe ist da")
        self.assertEqual(self.senden('neueAufgabe', daten).status_code, 200)
        self.assertEqual(Aufgabe.objects.get().Text, "Pumpe ist da")
        self.client.force_login(get_user_model().objects.create_user("bert"))
        self.assertEqual(self.senden('neueAufgabe', daten).status_code, 400)

    def test_wiederholung_einer_einsatzstelle_nach_dem_ende(self):
        daten = {'neueEinsatzstelle': "1", 'Name': "Keller", 'Ort': str(self.ort.PLZ), 'Schluessel': self.SCHLUESSEL}
        self.assertEqual(self.senden('oel', daten).status_code, 200)
        self.beenden()
        self.assertEqual(self.senden('oel', daten).status_code, 200)
        self.assertEqual(self.senden('oel', {**daten, 'Schluessel': ""}).status_code, 403)
        self.assertEqual(self.senden('oel', {'Name': "Nord"}).status_code, 403)
        self.assertEqual(Einsatzstellen.objects.count(), 1)

    def test_seite_nennt_ihren_stand_beim_laden(self):
        """Daran erkennt auch eine Anzeige ohne Anmeldung das Einsatzende."""
        for seite in ('einsatz', 'oel'):
            self.assertNotContains(Client().get(self.url(seite)), "data-beendet")
        self.beenden()
        for seite in ('einsatz', 'oel'):
            self.assertContains(Client().get(self.url(seite)), "data-beendet")


class VierteDurchsichtTests(Basis):
    """Fehler aus der vierten Durchsicht vom 23.12.2026."""

    def staerken(self):
        return self.client.get(self.url('einsatzState')).json()['staerken']

    def staerke(self, view, name, staerke, agt="0", **weitere):
        return self.senden(view, {'Name': name, 'Besatzung': staerke, 'Atemschutz': agt, **weitere})

    def test_korrektur_der_staerke_wird_nicht_ueberschrieben(self):
        ZugExtra.objects.create(Name="Zug 1", Zugfuehrer=0, Gruppenfuehrer=1, Mannschaft=5, Atemschutz=4,
                                Einsatz=self.einsatz)
        for view, eingabe, name in (('neuesFahrzeug', "MST 1/44", "MST 1/44"), ('neuerZug', "zug 1", "Zug 1 (extern)")):
            with self.subTest(view):
                alt = json.dumps({name: "0/1/5/4"})
                self.assertEqual(self.staerke(view, eingabe, "0/1/8", "4", Vorher=alt).json()['stand'], {name: "0/1/8/4"})
                self.assertEqual(self.staerke(view, eingabe, "0/1/6", "2", Vorher=json.dumps({name: "0/1/8/4"})).status_code, 200)
                # Die Wiederholung der ersten Eingabe
                antwort = self.staerke(view, eingabe, "0/1/8", "4", Vorher=alt)
                self.assertEqual(antwort.status_code, 400)
                self.assertIn(f"Für „{name}“ wurde inzwischen 0/1/6 (2 AGT) eingetragen", antwort.json()['error'])
                # Mit dem gemeldeten Stand ist es Absicht
                self.assertEqual(self.staerke(view, eingabe, "0/1/8", "4", **antwort.json()['vorher']).status_code, 200)
                self.assertEqual(self.staerke(view, eingabe, "0/1/8", "4", Vorher=alt).status_code, 200)
        self.assertEqual(self.staerke('neuesFahrzeug', "MST 1/44", "0/1/1", Vorher="[1]").status_code, 400)
        # Noch nicht eingetragen: es gibt nichts zu ueberschreiben
        self.assertEqual(self.staerke('neuerZug', "DLRG", "0/1/1", Vorher="{}").status_code, 200)

    def test_gleich_aussehende_einheiten_zaehlen_einmal(self):
        ZugExtra.objects.all().delete()
        for alt, neu in (("DRK  Ost", "DRK Ost"), ("Zug 1", "Zug 1(extern)"), ("THW (extern)", "THW(extern)"),
                         ("Lo\u0308schzug", "L\u00f6schzug")):
            ZugExtra.objects.create(Name=alt, Zugfuehrer=0, Gruppenfuehrer=0, Mannschaft=6, Atemschutz=0, Einsatz=self.einsatz)
            self.assertEqual(self.staerke('neuerZug', neu, "0/0/5").status_code, 200)
        self.assertEqual(ZugExtra.objects.count(), 4)
        self.assertEqual(self.staerken()['Gesamt']['mannschaft'], 5 + 4 * 5)

    def test_altbestand_mit_abweichender_schreibweise(self):
        ZugExtra.objects.all().delete()
        for name in ("zug 1", "zug 1 (extern)"):
            ZugExtra.objects.create(Name=name, Zugfuehrer=0, Gruppenfuehrer=0, Mannschaft=8, Atemschutz=0, Einsatz=self.einsatz)
        self.staerke('neuerZug', "Zug 1", "0/0/5")
        self.assertEqual(self.staerken()['Gesamt']['mannschaft'], 5 + 5)

    def test_zurueckgenommene_aenderung_einer_person(self):
        def aendern(notizen, vorher="", **weitere):
            return self.senden('neuePerson', {'Person': person.pk, 'Rolle': "Zeugin", 'VorherRolle': "Zeugin",
                                              'Notizen': notizen, 'Vorher': vorher, **weitere}).status_code

        def notizen():
            return Person.objects.get(pk=person.pk).Notizen
        person = Person.objects.create(Einsatz=self.einsatz, Nachname="Kern", Vorname="Ida", Rolle="Zeugin")
        # Gespeichert, Antwort verloren, danach zurueckgenommen
        self.assertEqual(aendern("Tel 0170-1"), 200)
        self.assertEqual((aendern("", Unklar="Tel 0170-1"), notizen()), (200, ""))
        # Mehrere verlorene Antworten, die letzte Eingabe gewinnt
        aendern("Tel 1")
        self.assertEqual((aendern("Tel 3", Unklar=["Tel 1", "Tel 2"]), notizen()), (200, "Tel 3"))
        # Etwas Fremdes bleibt: unveraendert eingereicht wird es nicht angefasst, sonst gemeldet
        self.assertEqual((aendern("", Unklar="Tel 1"), notizen()), (200, "Tel 3"))
        self.assertEqual((aendern("Tel 4", Unklar="Tel 1"), notizen()), (400, "Tel 3"))
        # Nicht angekommen und zurueckgenommen
        self.assertEqual((aendern("Tel 3", vorher="Tel 3", Unklar="Tel 9"), notizen()), (200, "Tel 3"))

    def test_wiederholung_nach_dem_ende_ist_kein_fehler(self):
        stelle = Einsatzstellen.objects.create(Einsatz=self.einsatz, Ort=self.ort, Name="Keller")
        nord = Einheiten.objects.create(Einsatz=self.einsatz, Name="Nord")
        aufgabe = Aufgabe.objects.create(Einsatz=self.einsatz, Autor=self.user, Text="Pumpe holen")
        person = {'Nachname': "Kern", 'Vorname': "Ida", 'Rolle': "Zeugin"}
        eingaben = (('neuesFahrzeug', {'Name': "MST 1/44", 'Besatzung': "0/1/8", 'Atemschutz': "4"}, ()),
                    ('neuerZug', {'Name': "THW", 'Besatzung': "0/1/8", 'Atemschutz': "4"}, ()),
                    ('neuePerson', person, ()),
                    ('neuePerson', {'Person': self.person.pk, 'Rolle': "Zeuge", 'Notizen': "x"}, ()),
                    ('aufgabe', {'Text': "Pumpe ist da", 'Vorher': "Pumpe holen"}, (self.einsatz.pk, aufgabe.pk)),
                    ('aufgabe', {'Erledigt': "1"}, (self.einsatz.pk, aufgabe.pk)),
                    ('oel', {'Einsatzstelle': stelle.pk, 'Einheit': nord.pk}, ()),
                    ('oel', {'Einsatzstelle': stelle.pk, 'DONE': "1"}, ()),
                    ('oel', {'Name': "Nord"}, ()))
        for view, daten, args in eingaben:
            self.assertEqual(self.senden(view, daten, *args).status_code, 200, view)
        self.beenden()
        version = EinsatzRevision.get_version(self.einsatz.pk)
        for view, daten, args in eingaben:
            self.assertEqual(self.senden(view, daten, *args).status_code, 200, view)
        self.assertEqual(EinsatzRevision.get_version(self.einsatz.pk), version)
        # Etwas anderes ist weiterhin gesperrt
        for view, daten, args in (('neuesFahrzeug', {**eingaben[0][1], 'Besatzung': "0/1/7"}, ()),
                                  ('neuerZug', {**eingaben[1][1], 'Name': "DRK"}, ()),
                                  ('neuePerson', {**person, 'Rolle': "Fahrerin"}, ()),
                                  ('neuePerson', {**eingaben[3][1], 'Rolle': "Fahrer"}, ()),
                                  ('aufgabe', {'Text': "y", 'Vorher': "Pumpe ist da"}, (self.einsatz.pk, aufgabe.pk)),
                                  ('aufgabe', {'Erledigt': "0"}, (self.einsatz.pk, aufgabe.pk)),
                                  ('oel', {'Name': "Ost"}, ())):
            self.assertEqual(self.senden(view, daten, *args).status_code, 403, view)

    def test_konflikt_bei_ungueltigem_altwert(self):
        self.senden('einsatznummer', {'extENr': "17"})
        antwort = self.senden('einsatznummer', {'extENr': "18", 'Vorher': "-5"})
        self.assertEqual((antwort.status_code, antwort.json().get('aktuell')), (400, "17"))

    def test_pdf_nennt_den_zusatz_einmal(self):
        ZugExtra.objects.create(Name="Zug 1 (extern)", Zugfuehrer=0, Gruppenfuehrer=0, Mannschaft=2, Atemschutz=0,
                                Einsatz=self.einsatz)
        with mock.patch('doku.pdf._fahrzeugzeile', side_effect=pdf._fahrzeugzeile) as zeile:
            self.client.get(self.url('einsatzPDFExport'))
        texte = [aufruf.args[0] for aufruf in zeile.call_args_list]
        self.assertTrue(any("<b>Zug 1 (extern)</b>" in text for text in texte), texte)

    def test_einstellungen_sind_im_admin_nicht_loeschbar(self):
        Einstellungen.load()
        Einstellungen.objects.update(LesenOhneAnmeldung=False)
        admin = Client()
        admin.force_login(get_user_model().objects.create_superuser("chef", password="geheim"))
        admin.post('/admin/doku/einstellungen/', {'action': "delete_selected", '_selected_action': "1", 'post': "yes"})
        self.assertFalse(Einstellungen.objects.get().LesenOhneAnmeldung)
        # Neu anlegen wuerde den Datensatz mit den Voreinstellungen ersetzen
        self.assertEqual(admin.get('/admin/doku/einstellungen/add/').status_code, 403)
        self.assertEqual(admin.get('/admin/doku/einstellungen/1/change/').status_code, 200)


class LogoTests(Basis):
    ADRESSE = '/admin/doku/einstellungen/1/change/'

    def setUp(self):
        super().setUp()
        self.admin = Client()
        self.admin.force_login(get_user_model().objects.create_superuser("chef", password="geheim"))

    @staticmethod
    def bild(farbe="red", groesse=(1200, 800), format='PNG', **weitere):
        puffer = io.BytesIO()
        Image.new('RGB', groesse, farbe).save(puffer, format, **weitere)
        return puffer.getvalue()

    def speichern(self, inhalt=None, **weitere):
        daten = {'Name': "Feuerwehr Test", 'Hydranten': "http://openfiremap.org/", 'Personen': "on", **weitere}
        if inhalt is not None:
            daten['LogoDatei'] = SimpleUploadedFile("wappen.png", inhalt)
        return self.admin.post(self.ADRESSE, daten)

    def adresse(self):
        """Adresse des Logos auf der Anmeldeseite."""
        seite = self.anonym.get(reverse('doku:login')).content.decode()
        return re.search(r'class="logo-links" src="([^"]+)"', seite)[1]

    def test_hochladen_ersetzen_und_entfernen(self):
        self.assertEqual(self.adresse(), static('doku/logo.svg'))
        self.assertEqual(self.speichern(self.bild(), LesenOhneAnmeldung="").status_code, 302)
        erste = self.adresse()
        # Auch ohne Anmeldung sichtbar, und verkleinert
        antwort = self.anonym.get(erste)
        self.assertEqual((antwort.status_code, antwort['Content-Type']), (200, 'image/png'))
        self.assertIn("immutable", antwort['Cache-Control'])
        self.assertEqual(Image.open(io.BytesIO(antwort.content)).size, (512, 341))
        self.assertContains(self.admin.get(self.ADRESSE), erste)
        # Andere Einstellungen aendern das Logo nicht
        self.assertEqual(self.speichern(Name="Neuer Name").status_code, 302)
        self.assertEqual((Einstellungen.load().Name, self.adresse()), ("Neuer Name", erste))
        # Ersetzen ergibt eine neue Adresse, das alte Bild wird nicht aufgehoben
        self.speichern(self.bild("blue", format='JPEG'))
        self.assertNotEqual(self.adresse(), erste)
        self.assertEqual(self.anonym.get(erste).status_code, 404)
        self.assertEqual(Logo.objects.count(), 1)
        self.speichern(**{'LogoDatei-clear': "on"})
        self.assertEqual((self.adresse(), Logo.objects.count()), (static('doku/logo.svg'), 0))

    def test_unbrauchbare_dateien(self):
        self.speichern(self.bild())
        vorher = self.adresse()
        svg = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
        for inhalt in (b"kein Bild", svg, self.bild()[:200], self.bild(groesse=(6000, 5000)),
                       self.bild(format='TIFF'), b"x" * (5 * 1024 * 1024 + 1)):
            antwort = self.speichern(inhalt, Name="Anders")
            self.assertEqual(antwort.status_code, 200)
            self.assertTrue(antwort.context['adminform'].form.errors['LogoDatei'])
        self.assertEqual((self.adresse(), Einstellungen.load().Name != "Anders"), (vorher, True))

    def test_keine_metadaten(self):
        exif = Image.Exif()
        # Drehung und Beschreibung, wie bei einem Handyfoto
        exif[0x0112], exif[0x010e] = 6, "Aufnahmeort"
        self.speichern(self.bild(groesse=(300, 200), format='JPEG', exif=exif))
        inhalt = self.anonym.get(self.adresse()).content
        self.assertEqual(Image.open(io.BytesIO(inhalt)).size, (200, 300))
        self.assertNotIn(b"Aufnahmeort", inhalt)


class UmgebungTests(SimpleTestCase):
    def test_origin_ohne_schema_verhindert_den_start_nicht(self):
        with mock.patch.dict(os.environ, {'X': "elw.example.de, https://a.de,ftp://b.de"}), \
                mock.patch('sys.stderr') as ausgabe:
            self.assertEqual(env._origins('X'), ["https://elw.example.de", "https://a.de"])
        self.assertIn("WARNUNG", str(ausgabe.write.call_args_list))

    def test_origin_wird_auf_schema_und_host_gekuerzt(self):
        werte = "https://a.de/, HTTPS://ELW.example.de/start?x=1, https://b.de:443, http://c.de:8080/, https://, https://[x"
        with mock.patch.dict(os.environ, {'X': werte}), mock.patch('sys.stderr') as ausgabe:
            self.assertEqual(env._origins('X'),
                             ["https://a.de", "https://elw.example.de", "https://b.de", "http://c.de:8080"])
        self.assertEqual(str(ausgabe.write.call_args_list).count("WARNUNG"), 2)


@skipUnless(connection.vendor == 'postgresql', "Echte Parallelitaet braucht PostgreSQL")
class ParallelTests(EinsatzTestMixin, TransactionTestCase):
    def setUp(self):
        type(self).basisdaten()
        self.fahrzeugtyp = Fahrzeuge.objects.create(Funkname="F1", Ort=self.ort, Typ="LF", Zug=self.zug)

    def gleichzeitig(self, *aufrufe, anmelden=True):
        start, status = threading.Barrier(len(aufrufe)), []

        def lauf(name, daten):
            try:
                client = Client()
                if anmelden:
                    client.force_login(self.user)
                adresse = name if name.startswith('/') else reverse(f'doku:{name}', args=[self.einsatz.pk])
                start.wait()
                status.append(client.post(adresse, daten, **FETCH).status_code)
            finally:
                connection.close()
        threads = [threading.Thread(target=lauf, args=a) for a in aufrufe]
        [t.start() for t in threads]
        [t.join() for t in threads]
        return status

    def test_gleiches_fahrzeug_von_mehreren_geraeten(self):
        for _ in range(5):
            Fahrzeug.objects.all().delete()
            self.gleichzeitig(*[('neuesFahrzeug', {'Name': "F1", 'Besatzung': "0/1/5", 'Atemschutz': "0"})] * 6)
            self.assertEqual(Fahrzeug.objects.count(), 1)

    def test_verschiedene_felder_ueberschreiben_sich_nicht(self):
        for i in range(5):
            self.assertEqual(self.gleichzeitig(('adresse', {'adresse': f"A{i}"}),
                                               ('einsatzleiter', {'einsatzleiter': f"L{i}"}),
                                               ('einsatznummer', {'extENr': str(i)})), [200] * 3)
            self.einsatz.refresh_from_db()
            self.assertEqual((self.einsatz.Adresse, self.einsatz.Einsatzleiter, self.einsatz.extNummer),
                             (f"A{i}", f"L{i}", i))

    def test_version_zaehlt_jede_aenderung(self):
        vorher = EinsatzRevision.get_version(self.einsatz.pk)
        self.gleichzeitig(*[('neueMeldung', {'Inhalt': str(i)}) for i in range(8)])
        self.assertEqual(EinsatzRevision.get_version(self.einsatz.pk), vorher + 8)
        self.assertEqual(Meldung.objects.count(), 8)

    def test_gleicher_schluessel_gleichzeitig(self):
        daten = {'Inhalt': "einmal", 'Schluessel': WiederholungTests.SCHLUESSEL}
        self.assertEqual(self.gleichzeitig(*[('neueMeldung', daten)] * 6), [200] * 6)
        self.assertEqual(Meldung.objects.count(), 1)

    def test_einsatzende_gegen_laufende_meldungen(self):
        status = self.gleichzeitig(*[('neueMeldung', {'Inhalt': str(i)}) for i in range(5)], ('einsatzende', {}))
        self.assertTrue(set(status) <= {200, 403})
        self.einsatz.refresh_from_db()
        # Jede als gespeichert gemeldete Meldung ist da, keine liegt nach dem Ende
        self.assertEqual(Meldung.objects.count(), status.count(200) - 1)
        self.assertFalse(Meldung.objects.filter(Erstellt__gt=self.einsatz.Ende).exists())

    def test_sperre_blockiert_keine_fremdschluesselpruefung(self):
        """Sonst Deadlock mit dem Loeschen mehrerer Zuege im Adminbereich."""
        with transaction.atomic():
            # So sperrt PostgreSQL den Einsatz, wenn ein Datensatz auf ihn verweist
            with connection.cursor() as cursor:
                cursor.execute('SELECT 1 FROM doku_einsatz WHERE "Nummer" = %s FOR KEY SHARE', [self.einsatz.pk])
            ergebnis = []
            anfrage = threading.Thread(
                target=lambda: ergebnis.extend(self.gleichzeitig(('neueMeldung', {'Inhalt': "x"}))), daemon=True)
            anfrage.start()
            anfrage.join(5)
            fertig = list(ergebnis)
        anfrage.join()
        self.assertEqual(fertig, [200])

    def test_aufgabe_von_zwei_geraeten(self):
        aufgabe = Aufgabe.objects.create(Einsatz=self.einsatz, Autor=self.user, Text="alt")
        adresse = reverse('doku:aufgabe', args=[self.einsatz.pk, aufgabe.pk])
        status = self.gleichzeitig(*[(adresse, {'Text': f"neu {i}", 'Vorher': "alt"}) for i in range(4)])
        self.assertEqual(sorted(status), [200, 400, 400, 400])

    def test_erster_benutzer_entsteht_nur_einmal(self):
        get_user_model().objects.all().delete()
        self.gleichzeitig(*[(reverse('doku:neuerBenutzer'), {'username': f"admin{i}", 'password': "Sehr-geheim-26"})
                            for i in range(6)], anmelden=False)
        self.assertEqual(get_user_model().objects.count(), 1)
