"""Regressionstests fuer Sicherheit, Zuverlaessigkeit und Mehrbenutzerbetrieb."""
import asyncio
import importlib
import threading
from unittest import mock, skipUnless

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test import Client, SimpleTestCase, TestCase, TransactionTestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from doku import live
from doku.anmeldung import MAX_FEHLVERSUCHE
from doku.models import (
    Einheiten, Einsatz, EinsatzRevision, Einsatzstellen, Einsatzstellen_Notizen, Einstellungen, Fahrzeug, Fahrzeuge,
    Meldung, Ort, Zug, ZugExtra,
)
from doku.pdf import MAX_BLOCK_ZEICHEN, _textbloecke
from doku.tests import EinsatzTestMixin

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
        self.assertEqual(summe["Zug 1"]['mannschaft'], 7)

    def test_name_gesamt_ist_reserviert(self):
        self.assertEqual(self.senden('neuerZug', {'Name': "Gesamt", 'Besatzung': "0/1/2"}).status_code, 400)


class EingabeTests(Basis):
    def test_ungueltige_staerken(self):
        for besatzung, agt in (("-5/1/2", ""), ("0/1/500", ""), ("0/1", ""), ("0/1/5", "abc"), ("", ""), ("0/1/²", "")):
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
        self.assertIs(self.client.get(self.url('einsatzState')).json()['angemeldet'], True)
        self.assertIs(self.anonym.get(self.url('einsatzState')).json()['angemeldet'], False)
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


@skipUnless(connection.vendor == 'postgresql', "Echte Parallelitaet braucht PostgreSQL")
class ParallelTests(EinsatzTestMixin, TransactionTestCase):
    def setUp(self):
        type(self).basisdaten()
        self.fahrzeugtyp = Fahrzeuge.objects.create(Funkname="F1", Ort=self.ort, Typ="LF", Zug=self.zug)

    def gleichzeitig(self, *aufrufe):
        start, status = threading.Barrier(len(aufrufe)), []

        def lauf(name, daten):
            try:
                client = Client()
                client.force_login(self.user)
                start.wait()
                status.append(client.post(reverse(f'doku:{name}', args=[self.einsatz.pk]), daten, **FETCH).status_code)
            finally:
                connection.close()
        threads = [threading.Thread(target=lauf, args=a) for a in aufrufe]
        [t.start() for t in threads]
        [t.join() for t in threads]
        return status

    def test_gleiches_fahrzeug_von_mehreren_geraeten(self):
        for _ in range(5):
            Fahrzeug.objects.all().delete()
            self.gleichzeitig(*[('neuesFahrzeug', {'Name': "F1", 'Besatzung': "0/1/5"})] * 6)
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
