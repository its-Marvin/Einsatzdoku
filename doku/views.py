import asyncio
import hashlib
import json
import os
import time
import unicodedata
import uuid

from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib.auth import login, password_validation
from django.core import serializers
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection, transaction
from django.db.models import Count, F, Max, Prefetch, Q
from django.db.models.functions import ExtractYear
from django.http import (
    Http404, HttpResponse, HttpResponseNotAllowed, HttpResponseNotModified, HttpResponseRedirect, JsonResponse,
    StreamingHttpResponse,
)
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import content_disposition_header, url_has_allowed_host_and_scheme
from django.views.csrf import csrf_failure
from django.views.decorators.gzip import gzip_page
from django.views.decorators.http import condition, require_safe

from .live import waechter
from .models import (
    Aufgabe, Einheiten, Einsatz, EinsatzRevision, Einsatzstellen, Einsatzstellen_Notizen, Einstellungen, Fahrzeug,
    Fahrzeuge, Logo, Meldung, Ort, Person, Profile, Stichwort, User, Zug, ZugExtra,
)
from .pdf import build_einsatz_pdf
from .zugriff import (
    Eingabefehler, EinsatzBeendet, anmeldung_noetig, benutzer_kurz, darf_lesen, einstellungen_fuer, fehlerantwort, json_fehler,
    lesezugriff, nur_angemeldet, schreibzugriff, validierungstext, wants_json,
)

# Abstand der Lebenszeichen: halten die Verbindung in Proxies offen, und der
# Browser erkennt an ihrem Ausbleiben einen toten Stream (state-store.js)
SSE_PING_INTERVAL = 10.0
# Maximale Lebensdauer eines Streams; danach verbindet der Browser neu
SSE_MAX_LIFETIME = 3600.0

MAX_MELDUNG = 10000
MAX_STELLEN = 18
FREITEXT_PLZ = 0


# ---------------------------------------------------------------------------
# Eingaben lesen und pruefen
# ---------------------------------------------------------------------------

def _text(request, feld, bezeichnung, pflicht=False, maximum=None):
    # Browser senden Zeilenumbrueche als CRLF, zaehlen sie aber als ein Zeichen
    wert = request.POST.get(feld, "").replace("\r\n", "\n").strip()
    if pflicht and not wert:
        raise Eingabefehler(f"{bezeichnung} darf nicht leer sein.")
    if maximum and len(wert) > maximum:
        raise Eingabefehler(f"{bezeichnung} darf höchstens {maximum} Zeichen lang sein.")
    return wert


def _ganzzahl(wert, bezeichnung):
    # isdecimal() allein liesse auch andere Zifferschriften zu
    if not (wert.isascii() and wert.isdecimal()):
        raise Eingabefehler(f"{bezeichnung}: Bitte nur Ziffern eingeben.")
    if len(wert) > MAX_STELLEN:
        raise Eingabefehler(f"{bezeichnung}: Höchstens {MAX_STELLEN} Stellen sind erlaubt.")
    return int(wert)


def _staerke(request, maximum):
    """Liest Besatzung ("Zugfuehrer/Gruppenfuehrer/Mannschaft") und Atemschutz."""
    teile = request.POST.get('Besatzung', "").replace(" ", "").split("/")
    if len(teile) != 3:
        raise Eingabefehler("Die Stärke muss im Format 0/1/8 angegeben werden.")
    zf, gf, ms = (_ganzzahl(teil, "Stärke") for teil in teile)
    # Nicht als 0 deuten: beim Aendern der Staerke wuerde sonst die Zahl der
    # Atemschutzgeraetetraeger unbemerkt verschwinden
    agt = request.POST.get('Atemschutz', "").strip()
    if not agt:
        raise Eingabefehler("Bitte die Zahl der Atemschutzgeräteträger (AGT) angeben, auch wenn sie 0 ist.")
    agt = _ganzzahl(agt, "Atemschutz")
    if max(zf, gf, ms, agt) > maximum:
        raise Eingabefehler(f"Stärke und Atemschutz dürfen je Angabe höchstens {maximum} betragen.")
    return {'Zugfuehrer': zf, 'Gruppenfuehrer': gf, 'Mannschaft': ms, 'Atemschutz': agt}


def _ort(request):
    """Ort (als PLZ, ersatzweise als Kurzname) und Freitext aus dem Formular."""
    wert = request.POST.get('Ort', "").strip()
    if not wert:
        raise Eingabefehler("Es muss ein Ort ausgewählt werden!")
    ort = None
    if wert.isascii() and wert.isdecimal() and len(wert) <= 5:
        ort = Ort.objects.filter(PLZ=int(wert)).first()
    if ort is None:
        treffer = list(Ort.objects.filter(Kurzname=wert)[:2])
        if len(treffer) != 1:
            raise Eingabefehler("Der ausgewählte Ort ist nicht (eindeutig) bekannt.")
        ort = treffer[0]
    if ort.PLZ != FREITEXT_PLZ:
        return ort, None
    freitext = _text(request, 'Freitext', "Freitext Ort")
    if not freitext:
        raise Eingabefehler("Das Freitext Feld muss ausgefüllt sein!")
    return ort, freitext


def _schluessel(request):
    try:
        return uuid.UUID(request.POST.get('Schluessel', ""))
    except ValueError:
        return None


def _bereits_gespeichert(neu):
    """Wurde genau dieser Eintrag schon einmal mit demselben Schluessel gespeichert?"""
    if neu.Schluessel is None:
        return False
    alt = type(neu).objects.filter(Schluessel=neu.Schluessel).first()
    if alt is None:
        return False
    # Den Text einer Aufgabe kann inzwischen jemand geaendert haben
    inhalt = ('Einsatz_id', 'Autor_id') if isinstance(neu, Aufgabe) else ('Einsatz_id', 'Inhalt', 'Wichtig')
    if any(getattr(alt, feld) != getattr(neu, feld) for feld in inhalt):
        # Niemals "gespeichert" melden, wenn etwas anderes gespeichert ist
        raise Eingabefehler("Die Eingabe wurde nicht gespeichert. Bitte noch einmal absenden.", schluesselVergeben=True)
    return True


def _speichern(objekt, **kwargs):
    """Speichert erst nach Pruefung aller Feldregeln (Laenge, Wertebereich)."""
    geaendert = kwargs.get('update_fields')
    ausgenommen = {f.name for f in objekt._meta.fields
                   if f.is_relation or (geaendert is not None and f.name not in geaendert)}
    try:
        objekt.clean_fields(exclude=ausgenommen)
    except ValidationError as fehler:
        raise Eingabefehler(validierungstext(fehler)) from fehler
    objekt.save(**kwargs)
    return objekt


def _gesperrt(einsatz_id):
    """Einsatz mit Zeilensperre.

    Alle Schreibzugriffe auf einen Einsatz laufen dadurch nacheinander: keine
    doppelten Fahrzeuge, keine Meldung nach Einsatzende.
    """
    # no_key: vertraegt sich mit den Fremdschluesselpruefungen anderer
    # Transaktionen, z.B. beim Loeschen von Zuegen im Adminbereich (Deadlock)
    return get_object_or_404(Einsatz.objects.select_for_update(no_key=True), pk=einsatz_id)


def _nicht_beendet(einsatz):
    if einsatz.Ende:
        raise EinsatzBeendet
    return einsatz


def _offen(einsatz_id):
    return _nicht_beendet(_gesperrt(einsatz_id))


def _gespeichert(request, einsatz_id, ziel=None, **weitere):
    """Erfolgsantwort: JSON fuer fetch, sonst klassischer Redirect."""
    if wants_json(request):
        return JsonResponse({'ok': True, 'version': EinsatzRevision.get_version(einsatz_id), **weitere})
    return HttpResponseRedirect(ziel or reverse('doku:einsatz', args=[einsatz_id]))


# ---------------------------------------------------------------------------
# Uebersicht
# ---------------------------------------------------------------------------

def _aktive_einsaetze(training):
    return Einsatz.objects.filter(Ende=None, Training=training).select_related('Ort', 'Stichwort').order_by('-Nummer')


def _einsatz_kurz(einsatz):
    return {
        'nummer': einsatz.Nummer,
        'extNummer': einsatz.extNummer,
        'adresse': einsatz.Adresse,
        'ort': einsatz.OrtFrei or einsatz.Ort.Langname,
        'stichwort': einsatz.Stichwort_id,
        'start': _iso(einsatz.Erstellt),
        'ende': _iso(einsatz.Ende),
    }


def _json_mit_etag(request, daten):
    """JSON-Antwort, die bei unveraendertem Inhalt nur aus einem 304 besteht."""
    inhalt = json.dumps(daten, ensure_ascii=False).encode()
    etag = '"' + hashlib.sha256(inhalt).hexdigest()[:32] + '"'
    bekannt = [e.strip().removeprefix('W/') for e in request.headers.get('If-None-Match', '').split(',')]
    antwort = HttpResponseNotModified() if etag in bekannt \
        else HttpResponse(inhalt, content_type='application/json')
    antwort['ETag'] = etag
    antwort['Cache-Control'] = 'private, no-cache'
    return antwort


def _uebersicht(request, training):
    # Nur die PLZ ist das Suchkriterium: Name und Kuerzel darf der Admin aendern
    Ort.objects.get_or_create(PLZ=FREITEXT_PLZ, defaults={'Kurzname': "ZZZ", 'Langname': "Freitext"})
    return render(request, 'doku/index.html', {
        'training': training,
        'aktive_Einsaetze': _aktive_einsaetze(training),
        'alle_Stichworte': Stichwort.objects.order_by('Kurzname'),
        'alle_Orte': Ort.objects.order_by('Kurzname', 'PLZ'),
        'first_run': not training and not User.objects.exists(),
    })


@lesezugriff
def index(request):
    return _uebersicht(request, training=False)


@lesezugriff
def index_training(request):
    return _uebersicht(request, training=True)


@gzip_page
@lesezugriff
def einsatz_liste(request):
    """Laufende Einsaetze und die Jahre, zu denen es beendete Einsaetze gibt."""
    training = request.GET.get('training') == '1'
    jahre = Einsatz.objects.filter(Training=training, Ende__isnull=False) \
        .annotate(Jahr=ExtractYear('Erstellt')).values_list('Jahr', flat=True).distinct()
    archiv = Einsatz.objects.filter(Training=training, Ende__isnull=False).aggregate(stand=Max('Revision__Geaendert'))
    return _json_mit_etag(request, {
        # Aendert sich auch bei Nachtraegen zu beendeten Einsaetzen
        'archiv': _iso(archiv['stand']),
        'aktiv': [_einsatz_kurz(e) for e in _aktive_einsaetze(training).order_by('Nummer')],
        'jahre': sorted(jahre, reverse=True),
    })


@gzip_page
@lesezugriff
def einsatz_archiv(request, jahr):
    """Beendete Einsaetze eines Jahres, neueste zuerst."""
    if not 1 <= jahr <= 9999:
        raise Http404
    einsaetze = Einsatz.objects.filter(Training=request.GET.get('training') == '1', Ende__isnull=False) \
        .annotate(Jahr=ExtractYear('Erstellt')).filter(Jahr=jahr) \
        .select_related('Ort').order_by('-Nummer')
    return _json_mit_etag(request, {'einsaetze': [_einsatz_kurz(e) for e in einsaetze]})


@lesezugriff
def get_aktive_einsaetze(request):
    return _alle_einsaetze(training=False)


@lesezugriff
def get_aktive_trainings_einsaetze(request):
    return _alle_einsaetze(training=True)


def _alle_einsaetze(training):
    """Vollstaendiger Export; nur noch fuer externe Abnehmer, nicht fuer die Oberflaeche."""
    einsaetze = Einsatz.objects.filter(Training=training).order_by('-Nummer')
    return JsonResponse(serializers.serialize('json', einsaetze), safe=False)


# ---------------------------------------------------------------------------
# Einsatzansicht
# ---------------------------------------------------------------------------

def zug_fuer_ort(ort):
    """Ermittelt den Zug, der zu einem Einsatzort gehoert.

    Der Zug wird ueber die am Ort stationierten Fahrzeuge bestimmt. Beim
    Sonder-Ort "Freitext" (PLZ 0) gibt es keinen zugehoerigen Zug, damit die
    Meldungserfassung dann ohne Vorauswahl startet.
    """
    if ort is None or ort.PLZ == FREITEXT_PLZ:
        return None
    zug_id = Fahrzeuge.objects.filter(Ort=ort).values('Zug') \
        .annotate(anzahl=Count('Zug')).order_by('-anzahl', 'Zug') \
        .values_list('Zug', flat=True).first()
    if zug_id is None:
        return None
    return Zug.objects.filter(pk=zug_id).first()


def _einsatz_lesen(einsatz_id):
    return get_object_or_404(Einsatz.objects.select_related('Ort', 'Stichwort'), pk=einsatz_id)


def _meldungen(einsatz_id):
    return Meldung.objects.filter(Einsatz=einsatz_id).select_related('Autor', 'Zug').order_by('-Erstellt', '-pk')


def _eingesetzte_fahrzeuge(einsatz_id):
    return Fahrzeug.objects.filter(Einsatz=einsatz_id).select_related('Name__Zug', 'Name__Ort') \
        .order_by('Name__Zug', 'Name__Ort__Langname', 'Name__Funkname')


def _aufgaben(einsatz_id, sichtbar):
    """Offene in der Reihenfolge der Eingabe, danach die zuletzt erledigten.

    Nur nach Anmeldung: darin stehen leicht Namen und Telefonnummern.
    """
    if not sichtbar:
        return Aufgabe.objects.none()
    return Aufgabe.objects.filter(Einsatz=einsatz_id).select_related('Autor') \
        .order_by(F('Erledigt').desc(nulls_first=True), 'pk')


def _personen(request, einsatz_id):
    """Personenbezogene Daten gibt es nur fuer angemeldete Benutzer."""
    if not request.user.is_authenticated:
        return Person.objects.none()
    return Person.objects.filter(Einsatz=einsatz_id).order_by('Nachname', 'Vorname', 'pk')


def _staerken_beim_laden(einsatz_id, fahrzeuge):
    """Ausgangswerte fuer "Vorher", bis der Browser den ersten Stand geladen hat (einsatz-live.js)."""
    je_fahrzeug = {}
    for f in fahrzeuge:
        je_fahrzeug.setdefault(f.Name.Funkname, []).append(f)
    zuege = berechne_summe_personal(einsatz_id, fahrzeuge)
    del zuege['Gesamt']
    return {
        'stand_fahrzeuge': json.dumps({name: _staerke_text(eintraege) for name, eintraege in je_fahrzeug.items()}),
        'stand_zuege': json.dumps({name: "/".join(map(str, summe.values())) for name, summe in zuege.items()}),
    }


@lesezugriff
def einsatz(request, einsatz_id):
    einsatz = _einsatz_lesen(einsatz_id)
    fahrzeuge = list(_eingesetzte_fahrzeuge(einsatz_id))
    return render(request, 'doku/einsatz.html', {
        'training': einsatz.Training,
        'einsatz': einsatz,
        'bearbeitbar': request.user.is_authenticated and not einsatz.Ende,
        'auto_pdf_export': request.user.is_authenticated and request.GET.get('auto_pdf') == '1',
        'aktive_Einsaetze': _aktive_einsaetze(einsatz.Training),
        'alle_Meldungen': _meldungen(einsatz_id),
        'eingesetzte_Fahrzeuge': fahrzeuge,
        **_staerken_beim_laden(einsatz_id, fahrzeuge),
        'alle_Fahrzeuge': Fahrzeuge.objects.select_related('Ort').order_by('Funkname'),
        'alle_Personen': _personen(request, einsatz_id),
        'alle_Aufgaben': _aufgaben(einsatz_id, request.user.is_authenticated),
        'max_meldung': MAX_MELDUNG,
        'max_aufgabe': Aufgabe._meta.get_field('Text').max_length,
        'alle_Zuege': Zug.objects.order_by('pk'),
        'vorgabe_zug': zug_fuer_ort(einsatz.Ort),
    })


@schreibzugriff
def neuer_Einsatz(request):
    return _einsatz_anlegen(request, training=False)


@schreibzugriff
def neues_Training(request):
    return _einsatz_anlegen(request, training=True)


def _einsatz_anlegen(request, training):
    ort, freitext = _ort(request)
    stichwort = Stichwort.objects.filter(pk=request.POST.get('Stichwort', "")).first()
    if stichwort is None:
        raise Eingabefehler("Es muss ein Alarmstichwort ausgewählt werden!")
    neu = _speichern(Einsatz(Stichwort=stichwort, Adresse=_text(request, 'Adresse', "Adresse"),
                             Ort=ort, OrtFrei=freitext, Training=training))
    ziel = reverse('doku:einsatz', args=[neu.pk])
    if wants_json(request):
        return JsonResponse({'ok': True, 'redirect': ziel})
    return HttpResponseRedirect(ziel)


def _getrimmt(wert):
    """Version 1.1 hat Leerzeichen am Rand mitgespeichert, Eingaben kommen ohne an."""
    return wert.strip() if isinstance(wert, str) else wert


def _lesen_oder_none(lesen, feld):
    """Der Ausgangswert kann ein Altwert sein, der als Eingabe nicht erlaubt waere."""
    try:
        return lesen(feld)
    except Eingabefehler:
        return None


def _grunddatum_setzen(request, einsatz_id, feld, lesen):
    """Aendert genau ein Feld, damit gleichzeitige Aenderungen erhalten bleiben.

    ``lesen`` holt den Wert aus dem angegebenen Formularfeld. "Vorher" ist der
    Wert, den der Benutzer beim Bearbeiten vor sich hatte.
    """
    einsatz = _gesperrt(einsatz_id)
    wert, aktuell = lesen(), _getrimmt(getattr(einsatz, feld))
    if wert == aktuell:
        # Auch die Wiederholung nach einer verlorenen Antwort
        return _gespeichert(request, einsatz_id)
    # Nach Einsatzende duerfen nur noch Luecken gefuellt werden
    if einsatz.Ende and aktuell not in (None, ""):
        raise EinsatzBeendet
    text = "" if aktuell is None else str(aktuell)
    if 'Vorher' in request.POST and request.POST['Vorher'].strip() != text \
            and (aktuell is None or _lesen_oder_none(lesen, 'Vorher') != aktuell):
        raise Eingabefehler(f"Auf einem anderen Gerät wurde inzwischen „{text}“ eingetragen." if text
                            else "Der Eintrag wurde inzwischen auf einem anderen Gerät gelöscht.", aktuell=text)
    setattr(einsatz, feld, wert)
    _speichern(einsatz, update_fields=[feld])
    return _gespeichert(request, einsatz_id)


@schreibzugriff
def einsatznummer(request, einsatz_id):
    def lesen(feld='extENr'):
        eingabe = _text(request, feld, "Einsatznummer")
        return _ganzzahl(eingabe, "Einsatznummer") if eingabe else None
    return _grunddatum_setzen(request, einsatz_id, 'extNummer', lesen)


@schreibzugriff
def einsatzleiter(request, einsatz_id):
    return _grunddatum_setzen(request, einsatz_id, 'Einsatzleiter',
                              lambda feld='einsatzleiter': _text(request, feld, "Einsatzleiter"))


@schreibzugriff
def adresse(request, einsatz_id):
    return _grunddatum_setzen(request, einsatz_id, 'Adresse',
                              lambda feld='adresse': _text(request, feld, "Adresse"))


def _objekt_im_einsatz(modell, einsatz, pk, fehler):
    """Holt ein Objekt, das zu genau diesem Einsatz gehoeren muss."""
    gueltig = pk.isascii() and pk.isdecimal() and len(pk) <= MAX_STELLEN
    objekt = modell.objects.filter(Einsatz=einsatz, pk=int(pk)).first() if gueltig else None
    if objekt is None:
        raise Eingabefehler(fehler)
    return objekt


def _einmal_speichern(request, einsatz, neu):
    # Vor der Ende-Pruefung: eine Wiederholung nach verlorener Antwort ist kein Fehler
    if not _bereits_gespeichert(neu):
        _nicht_beendet(einsatz)
        _speichern(neu)
    return _gespeichert(request, einsatz.pk)


@schreibzugriff
def neue_Meldung(request, einsatz_id):
    einsatz = _gesperrt(einsatz_id)
    inhalt = _text(request, 'Inhalt', "Die Meldung", pflicht=True, maximum=MAX_MELDUNG)
    # Das Formular sendet den Zug als "Name: "; der Name bleibt Teil des Textes
    zug_name = request.POST.get('Zug', "").strip().removesuffix(":")
    zug = Zug.objects.filter(Name=zug_name).order_by('pk').first() if zug_name else None
    if zug_name:
        inhalt = f"{zug_name}: {inhalt}"
    neu = Meldung(Inhalt=inhalt, Wichtig='Wichtig' in request.POST, Einsatz=einsatz, Autor=request.user,
                  Zug=zug, Schluessel=_schluessel(request))
    return _einmal_speichern(request, einsatz, neu)


def _person_aendern(request, einsatz, person, eingaben):
    """Schreibt nur, was der Benutzer geaendert hat; der Rest bleibt auf dem neuesten Stand.

    "Unklar" sind Werte, die der Browser schon gesendet hat, ohne eine Antwort
    zu bekommen. Stehen sie in der Datenbank, stammen sie vom Benutzer selbst:
    er darf sie aendern und auch wieder zuruecknehmen.
    """
    geaendert, konflikte = [], []
    for feld, vorher, unklar in (('Rolle', 'VorherRolle', 'UnklarRolle'), ('Notizen', 'Vorher', 'Unklar')):
        neu, aktuell = eingaben[feld], getattr(person, feld).strip()
        ausgangswert = _text(request, vorher, feld) if vorher in request.POST else aktuell
        eigene = {wert.strip() for wert in request.POST.getlist(unklar)}
        if neu == aktuell or (neu == ausgangswert and aktuell not in eigene):
            continue
        if aktuell != ausgangswert and aktuell not in eigene:
            konflikte.append(f"{feld} „{aktuell}“" if aktuell else f"{feld} gelöscht")
        setattr(person, feld, neu)
        geaendert.append(feld)
    if not geaendert:
        return
    _nicht_beendet(einsatz)
    if konflikte:
        person.refresh_from_db()
        raise Eingabefehler(f"Die Person wurde inzwischen geändert: {', '.join(konflikte)}. "
                            "Erneutes Speichern ersetzt diese Angabe.",
                            aktuell={'Rolle': person.Rolle, 'Notizen': person.Notizen},
                            vorher={'VorherRolle': person.Rolle, 'Vorher': person.Notizen})
    _speichern(person, update_fields=geaendert)


@schreibzugriff
def neue_Person(request, einsatz_id):
    # Das Ende wird erst geprueft, wenn wirklich etwas zu schreiben ist: eine
    # Wiederholung nach verlorener Antwort ist kein Fehler
    einsatz = _gesperrt(einsatz_id)
    rolle = _text(request, 'Rolle', "Rolle", pflicht=True)
    notizen = _text(request, 'Notizen', "Notizen")
    # "Person" ist nur gesetzt, wenn der Benutzer bewusst "Ändern" gewaehlt hat
    if request.POST.get('Person'):
        person = _objekt_im_einsatz(Person, einsatz, request.POST['Person'],
                                    "Die Person gehört nicht zu diesem Einsatz.")
        _person_aendern(request, einsatz, person, {'Rolle': rolle, 'Notizen': notizen})
        return _gespeichert(request, einsatz_id)
    nachname = _text(request, 'Nachname', "Nachname", pflicht=True)
    vorname = _text(request, 'Vorname', "Vorname", pflicht=True)
    vorhanden = [p for p in Person.objects.filter(Einsatz=einsatz)
                 if (p.Nachname.strip(), p.Vorname.strip()) == (nachname, vorname)]
    if any((p.Rolle.strip(), p.Notizen.strip()) == (rolle, notizen) for p in vorhanden):
        return _gespeichert(request, einsatz_id)
    _nicht_beendet(einsatz)
    if vorhanden:
        raise Eingabefehler(f"„{nachname}, {vorname}“ ist bereits erfasst. Zum Ergänzen bei der Person „Ändern“ wählen. "
                            f"Ist es jemand anderes, bitte den Vornamen ergänzen, z.B. „{vorname} jun.“.")
    _speichern(Person(Einsatz=einsatz, Nachname=nachname, Vorname=vorname, Rolle=rolle, Notizen=notizen))
    return _gespeichert(request, einsatz_id)


def _aufgabentext(request, feld):
    return _text(request, feld, "Die Notiz", pflicht=True)


@schreibzugriff
def neue_Aufgabe(request, einsatz_id):
    einsatz = _gesperrt(einsatz_id)
    return _einmal_speichern(request, einsatz, Aufgabe(
        Einsatz=einsatz, Autor=request.user, Text=_aufgabentext(request, 'Text'), Schluessel=_schluessel(request)))


@schreibzugriff
def aufgabe_aendern(request, einsatz_id, aufgabe_id):
    """Aendert den Text oder setzt bzw. entfernt den Haken "erledigt"."""
    einsatz = _gesperrt(einsatz_id)
    aufgabe = get_object_or_404(Aufgabe, Einsatz=einsatz, pk=aufgabe_id)
    if 'Text' in request.POST:
        neu = _aufgabentext(request, 'Text')
        if aufgabe.Text != neu:
            _nicht_beendet(einsatz)
        # "Vorher" ist der Text, den der Benutzer beim Bearbeiten vor sich hatte
        if aufgabe.Text not in (neu, _aufgabentext(request, 'Vorher')):
            raise Eingabefehler("Die Notiz wurde inzwischen auf einem anderen Gerät geändert. "
                                "Bitte den aktuellen Text prüfen und erneut speichern.")
        if aufgabe.Text != neu:
            aufgabe.Text = neu
            _speichern(aufgabe, update_fields=['Text'])
    elif request.POST.get('Erledigt') in ('0', '1'):
        # Zielzustand statt Umschalten: zwei Geraete heben sich nicht gegenseitig auf
        erledigt = request.POST['Erledigt'] == '1'
        if erledigt != bool(aufgabe.Erledigt):
            _nicht_beendet(einsatz)
            aufgabe.Erledigt = timezone.now() if erledigt else None
            aufgabe.save(update_fields=['Erledigt'])
    else:
        raise Eingabefehler("Unbekannte Aktion.")
    return _gespeichert(request, einsatz_id)


STAERKEFELDER = ('Zugfuehrer', 'Gruppenfuehrer', 'Mannschaft', 'Atemschutz')


def _staerke_text(eintraege):
    """Staerke als "0/1/8/4"; mehrere Eintraege (Altbestand) werden addiert."""
    return "/".join(str(sum(getattr(e, feld) for e in eintraege)) for feld in STAERKEFELDER)


def _vorherige_staerken(request):
    """Staerken, die der Benutzer beim Absenden vor sich hatte: {Name: "0/1/8/4"}, None ohne Angabe."""
    if 'Vorher' not in request.POST:
        return None
    try:
        stand = json.loads(request.POST['Vorher'])
    except ValueError:
        stand = None
    if not isinstance(stand, dict):
        raise Eingabefehler("Die Eingabe wurde nicht gespeichert. Bitte die Seite neu laden.")
    return stand


def _staerke_setzen(request, einsatz, name, vorhandene, neu, staerke):
    """Traegt die Staerke in den ersten vorhandenen Eintrag ein, sonst in den neuen.

    In Datenbestaenden von 1.1 kann es denselben Eintrag mehrfach geben. Die
    uebrigen werden auf 0 gesetzt, damit niemand doppelt zaehlt.
    """
    ziel = "/".join(str(staerke[feld]) for feld in STAERKEFELDER)
    erster, *weitere = vorhandene or [neu]
    offen = []
    for eintrag, werte in [(erster, staerke), *((e, dict.fromkeys(staerke, 0)) for e in weitere)]:
        if eintrag.pk is None or any(getattr(eintrag, feld) != wert for feld, wert in werte.items()):
            offen.append((eintrag, werte))
    if offen:
        # Erst hier: eine Wiederholung nach verlorener Antwort ist auch nach dem Ende kein Fehler
        _nicht_beendet(einsatz)
        aktuell = _staerke_text(vorhandene)
        vorher = _vorherige_staerken(request)
        if vorhandene and vorher is not None and aktuell not in (ziel, vorher.get(name)):
            besatzung, _, agt = aktuell.rpartition("/")
            raise Eingabefehler(f"Für „{name}“ wurde inzwischen {besatzung} ({agt} AGT) eingetragen. "
                                "Erneutes Absenden ersetzt diese Angabe.",
                                vorher={'Vorher': json.dumps({**vorher, name: aktuell})})
    for eintrag, werte in offen:
        for feld, wert in werte.items():
            setattr(eintrag, feld, wert)
        _speichern(eintrag)
    return _gespeichert(request, einsatz.pk, stand={name: ziel})


@schreibzugriff
def neues_Fahrzeug(request, einsatz_id):
    einsatz = _gesperrt(einsatz_id)
    stammdaten = Fahrzeuge.objects.filter(pk=request.POST.get('Name', "")).first()
    if stammdaten is None:
        raise Eingabefehler("Das ausgewählte Fahrzeug ist nicht bekannt.")
    staerke = _staerke(request, maximum=9)
    return _staerke_setzen(request, einsatz, stammdaten.pk,
                           list(Fahrzeug.objects.filter(Einsatz=einsatz, Name=stammdaten).order_by('pk')),
                           Fahrzeug(Einsatz=einsatz, Name=stammdaten, Autor=request.user), staerke)


EXTERN = "(extern)"


def _einheitlich(name):
    """Mehrfache Leerzeichen und zusammengesetzte Umlaute sind auf dem Bildschirm nicht zu sehen."""
    return unicodedata.normalize("NFC", " ".join(name.split()))


def _reservierte_zugnamen(eigene):
    return {_einheitlich(name).casefold() for name in eigene} | {"gesamt"}


def _externer_name(name, reserviert):
    """Name einer externen Einheit in der Anzeige.

    Eine externe Einheit namens "Zug 1" ist nicht der eigene Zug 1 und heisst
    deshalb "Zug 1 (extern)", egal ob mit oder ohne den Zusatz eingegeben.
    """
    name = _einheitlich(name)
    stamm = name[:-len(EXTERN)].rstrip() if name.casefold().endswith(EXTERN) else ""
    if stamm:
        return f"{stamm} {EXTERN}"
    return f"{name} {EXTERN}" if name.casefold() in reserviert else name


@schreibzugriff
def add_extra_zug(request, einsatz_id):
    einsatz = _gesperrt(einsatz_id)
    name = _einheitlich(_text(request, 'Name', "Name", pflicht=True))
    staerke = _staerke(request, maximum=999)
    reserviert = _reservierte_zugnamen(Zug.objects.values_list('Name', flat=True))
    # Verglichen wird, was auf dem Bildschirm steht: sonst entsteht beim
    # Korrigieren ein zweiter Eintrag, der unbemerkt mitzaehlt
    anzeige = _externer_name(name, reserviert)
    alle = [(_externer_name(z.Name, reserviert), z)
            for z in ZugExtra.objects.filter(Einsatz=einsatz).order_by('pk')]
    if not any(n == anzeige for n, _ in alle):
        # "zug 1" meint "Zug 1", aber nur, wenn es keinen genauen Treffer gibt
        anzeige = next((n for n, _ in alle if n.casefold() == anzeige.casefold()), anzeige)
    vorhandene = [z for n, z in alle if n == anzeige]
    if not vorhandene and anzeige.casefold() == f"gesamt {EXTERN}":
        raise Eingabefehler("\"Gesamt\" ist für die Summe reserviert. Bitte einen anderen Namen wählen.")
    return _staerke_setzen(request, einsatz, anzeige, vorhandene, ZugExtra(Einsatz=einsatz, Name=name), staerke)


@schreibzugriff
def einsatzende(request, einsatz_id):
    einsatz = _gesperrt(einsatz_id)
    # Ein zweiter Klick (oder ein zweites Geraet) darf das Ende nicht verschieben
    if not einsatz.Ende:
        einsatz.Ende = timezone.now()
        einsatz.save(update_fields=['Ende'])
    ziel = reverse('doku:einsatz', args=[einsatz.Nummer]) + '?auto_pdf=1'
    if wants_json(request):
        return JsonResponse({'ok': True, 'version': EinsatzRevision.get_version(einsatz.Nummer), 'redirect': ziel})
    return HttpResponseRedirect(ziel)


# ---------------------------------------------------------------------------
# Oertliche Einsatzleitung (OEL)
# ---------------------------------------------------------------------------

def _automatische_meldung(request, einsatz, inhalt):
    Meldung.objects.create(Inhalt=inhalt, Einsatz=einsatz, Autor=request.user)


def _stellenname(stelle):
    return f"\"{stelle.Name}, {stelle.OrtFrei or stelle.Ort.Langname}\""


def _neue_einsatzstelle(request, einsatz):
    name = _text(request, 'Name', "Der Name", pflicht=True)
    ort, freitext = _ort(request)
    anmerkungen = _text(request, 'Anmerkungen', "Der Text der Anmerkungen", maximum=MAX_MELDUNG)
    stelle = Einsatzstellen(Einsatz=einsatz, Ort=ort, OrtFrei=freitext, Name=name)
    meldung = Meldung(Einsatz=einsatz, Autor=request.user, Inhalt=f"Neue Einsatzstelle: {_stellenname(stelle)}",
                      Schluessel=_schluessel(request))
    # Vor der Ende-Pruefung, siehe _einmal_speichern
    if _bereits_gespeichert(meldung):
        return
    _nicht_beendet(einsatz)
    _speichern(stelle)
    if anmerkungen:
        Einsatzstellen_Notizen.objects.create(Einsatz=einsatz, Einsatzstelle=stelle, Notiz=anmerkungen)
    _speichern(meldung)


def _einsatzstelle_bearbeiten(request, einsatz):
    stelle = _objekt_im_einsatz(Einsatzstellen, einsatz, request.POST['Einsatzstelle'],
                                "Die Einsatzstelle gehört nicht zu diesem Einsatz.")
    if 'DONE' in request.POST:
        if stelle.Abgeschlossen:
            return
        _nicht_beendet(einsatz)
        if stelle.Einheit is None:
            raise Eingabefehler("Die Einsatzstelle ist noch keiner Einheit zugewiesen.")
        stelle.Abgeschlossen = timezone.now()
        stelle.save(update_fields=['Abgeschlossen'])
        _automatische_meldung(request, einsatz,
                              f"Einsatzstelle {_stellenname(stelle)} abgearbeitet von \"{stelle.Einheit.Name}\"")
    elif 'Einheit' in request.POST:
        einheit = _objekt_im_einsatz(Einheiten, einsatz, request.POST['Einheit'],
                                     "Die Einheit gehört nicht zu diesem Einsatz.")
        if stelle.Einheit == einheit:
            return
        _nicht_beendet(einsatz)
        if stelle.Einheit is not None:
            raise Eingabefehler(f"Die Einsatzstelle wurde bereits von \"{stelle.Einheit.Name}\" übernommen.")
        stelle.Einheit = einheit
        stelle.Zugewiesen = timezone.now()
        stelle.save(update_fields=['Einheit', 'Zugewiesen'])
        _automatische_meldung(request, einsatz,
                              f"Einsatzstelle {_stellenname(stelle)} übernommen von \"{einheit.Name}\"")
    else:
        raise Eingabefehler("Unbekannte Aktion.")


def _neue_einheit(request, einsatz):
    name = _text(request, 'Name', "Der Name", pflicht=True)
    if not Einheiten.objects.filter(Einsatz=einsatz, Name=name).exists():
        _nicht_beendet(einsatz)
        _speichern(Einheiten(Einsatz=einsatz, Name=name))


def oel(request, einsatz_id):
    if request.method in ('GET', 'HEAD'):
        return _oel_ansicht(request, einsatz_id)
    if request.method == 'POST':
        return _oel_aktion(request, einsatz_id)
    return HttpResponseNotAllowed(['GET', 'HEAD', 'POST'])


@schreibzugriff
def _oel_aktion(request, einsatz_id):
    try:
        # Eigener Savepoint: im Fehlerfall wird die Ansicht noch gerendert
        with transaction.atomic():
            einsatz = _gesperrt(einsatz_id)
            if 'neueEinsatzstelle' in request.POST:
                _neue_einsatzstelle(request, einsatz)
            elif 'Einsatzstelle' in request.POST:
                _einsatzstelle_bearbeiten(request, einsatz)
            else:
                _neue_einheit(request, einsatz)
    except Eingabefehler as fehler:
        if wants_json(request):
            raise
        return _oel_rendern(request, einsatz_id, str(fehler))
    return _gespeichert(request, einsatz_id, reverse('doku:oel', args=[einsatz_id]))


@lesezugriff
def _oel_ansicht(request, einsatz_id):
    return _oel_rendern(request, einsatz_id)


def _oel_rendern(request, einsatz_id, error=None):
    einsatz = _einsatz_lesen(einsatz_id)
    stellen = list(
        Einsatzstellen.objects.filter(Einsatz=einsatz).select_related('Ort', 'Einheit').prefetch_related(
            Prefetch('einsatzstellen_notizen_set', to_attr='notizen_liste',
                     queryset=Einsatzstellen_Notizen.objects.order_by('Erfasst', 'pk'))))
    return render(request, 'doku/oel.html', {
        'training': einsatz.Training,
        'einsatz': einsatz,
        'bearbeitbar': request.user.is_authenticated and not einsatz.Ende,
        'aktive_Einsaetze': _aktive_einsaetze(einsatz.Training),
        'offen': [s for s in stellen if s.Einheit is None],
        'in_arbeit': [s for s in stellen if s.Einheit and not s.Abgeschlossen],
        'abgeschlossen': [s for s in stellen if s.Einheit and s.Abgeschlossen],
        'max_text': MAX_MELDUNG,
        'einheiten': Einheiten.objects.filter(Einsatz=einsatz).order_by('Name').annotate(
            offene_stellen=Count('einsatzstellen', filter=Q(einsatzstellen__Abgeschlossen=None))),
        'alle_Orte': Ort.objects.order_by('Kurzname', 'PLZ'),
        'error': error,
        'eingaben': request.POST.dict() if error else {},
    })


@schreibzugriff
def _notiz_anlegen(request, einsatz_id, einsatzstelle_id):
    einsatz = _offen(einsatz_id)
    stelle = get_object_or_404(Einsatzstellen, pk=einsatzstelle_id, Einsatz=einsatz)
    Einsatzstellen_Notizen.objects.create(Einsatz=einsatz, Einsatzstelle=stelle,
                                          Notiz=_text(request, 'Notiz', "Die Notiz", pflicht=True,
                                                      maximum=MAX_MELDUNG))
    return _gespeichert(request, einsatz_id, reverse('doku:oel', args=[einsatz_id]))


def oel_einsatzstelle_notiz(request, einsatz_id, einsatzstelle_id):
    if request.method != 'POST':
        return HttpResponseRedirect(reverse('doku:oel', args=[einsatz_id]))
    return _notiz_anlegen(request, einsatz_id, einsatzstelle_id)


# ---------------------------------------------------------------------------
# Live-Synchronisation des kompletten Einsatzzustands
# ---------------------------------------------------------------------------

def _iso(zeitpunkt):
    return zeitpunkt.isoformat() if zeitpunkt else None


def berechne_summe_personal(einsatz_id, fahrzeuge=None, extra_zuege=None):
    """Staerken je Zug (inkl. externer Zuege) und Gesamtsumme."""
    if fahrzeuge is None:
        fahrzeuge = _eingesetzte_fahrzeuge(einsatz_id)
    if extra_zuege is None:
        extra_zuege = ZugExtra.objects.filter(Einsatz=einsatz_id).order_by('Name')

    def leer():
        return {'zugfuehrer': 0, 'gruppenfuehrer': 0, 'mannschaft': 0, 'atemschutz': 0}

    summe = {name: leer() for name in Zug.objects.order_by('pk').values_list('Name', flat=True)}
    gesamt = leer()
    reserviert = _reservierte_zugnamen(summe)
    eintraege = [(f.Name.Zug.Name, f) for f in fahrzeuge] \
        + [(_externer_name(z.Name, reserviert), z) for z in extra_zuege]
    for name, eintrag in eintraege:
        for ziel in (summe.setdefault(name, leer()), gesamt):
            ziel['zugfuehrer'] += eintrag.Zugfuehrer
            ziel['gruppenfuehrer'] += eintrag.Gruppenfuehrer
            ziel['mannschaft'] += eintrag.Mannschaft
            ziel['atemschutz'] += eintrag.Atemschutz
    summe['Gesamt'] = gesamt
    return summe


def build_einsatz_state(einsatz_id, mit_personen):
    """Kompletter, fuer alle angemeldeten Clients identischer Zustand eines Einsatzes.

    ``mit_personen`` schaltet alles frei, was eine Anmeldung erfordert.
    """
    # Die Version muss zuerst gelesen werden: aendert sich danach noch etwas,
    # ist der Stand hoechstens neuer als seine Nummer und wird erneut geholt.
    version = EinsatzRevision.get_version(einsatz_id)
    einsatz = _einsatz_lesen(einsatz_id)
    fahrzeuge = list(_eingesetzte_fahrzeuge(einsatz_id))
    zuege_extra = list(ZugExtra.objects.filter(Einsatz=einsatz_id).order_by('Name'))
    personen = Person.objects.filter(Einsatz=einsatz_id).order_by('Nachname', 'Vorname', 'pk') if mit_personen else []

    return {
        'version': version,
        'einsatz': {
            'Nummer': einsatz.Nummer,
            'extNummer': einsatz.extNummer,
            'Einsatzleiter': einsatz.Einsatzleiter,
            'Stichwort': str(einsatz.Stichwort),
            'Adresse': einsatz.Adresse,
            'Ort': einsatz.Ort.Langname,
            'OrtFrei': einsatz.OrtFrei,
            'Erstellt': _iso(einsatz.Erstellt),
            'Ende': _iso(einsatz.Ende),
            'Training': einsatz.Training,
        },
        'meldungen': [{
            'pk': m.pk,
            'Inhalt': m.Inhalt,
            'Wichtig': m.Wichtig,
            'Erstellt': _iso(m.Erstellt),
            'Autor': m.Autor.get_full_name() or m.Autor.get_username(),
            'Zug': m.Zug.Name if m.Zug else None,
            'Farbe': m.Zug.Farbe if m.Zug else None,
        } for m in _meldungen(einsatz_id)],
        'fahrzeuge': [{
            'pk': f.pk,
            'Funkname': f.Name.Funkname,
            'Typ': f.Name.Typ,
            'Ort': f.Name.Ort.Langname,
            'Zug': f.Name.Zug.Name,
            'Farbe': f.Name.Zug.Farbe,
            'Zugfuehrer': f.Zugfuehrer,
            'Gruppenfuehrer': f.Gruppenfuehrer,
            'Mannschaft': f.Mannschaft,
            'Atemschutz': f.Atemschutz,
        } for f in fahrzeuge],
        'zuege_extra': [{
            'pk': z.pk,
            'Name': z.Name,
            'Zugfuehrer': z.Zugfuehrer,
            'Gruppenfuehrer': z.Gruppenfuehrer,
            'Mannschaft': z.Mannschaft,
            'Atemschutz': z.Atemschutz,
        } for z in zuege_extra],
        'staerken': berechne_summe_personal(einsatz_id, fahrzeuge, zuege_extra),
        'personen': [{
            'pk': p.pk,
            'Nachname': p.Nachname,
            'Vorname': p.Vorname,
            'Rolle': p.Rolle,
            'Notizen': p.Notizen,
        } for p in personen],
        'aufgaben': [{
            'pk': a.pk,
            'Text': a.Text,
            'Autor': a.Autor.get_full_name() or a.Autor.get_username(),
            'Erledigt': _iso(a.Erledigt),
        } for a in _aufgaben(einsatz_id, mit_personen)],
        'einsatzstellen': Einsatzstellen.objects.filter(Einsatz=einsatz_id).aggregate(
            gesamt=Count('pk'), offen=Count('pk', filter=Q(Abgeschlossen=None))),
    }


def _state_etag(request, einsatz_id):
    version = EinsatzRevision.objects.filter(Einsatz_id=einsatz_id).values_list('Version', flat=True).first()
    if version is None:
        return None
    # Der Zustand nennt den angemeldeten Benutzer, siehe einsatz_state
    return f'"{einsatz_id}-{version}-{request.user.pk or 0}"'


@gzip_page
@lesezugriff
@condition(etag_func=_state_etag)
def einsatz_state(request, einsatz_id):
    """Liefert den gesamten Einsatzzustand als JSON-Snapshot."""
    antwort = JsonResponse({
        **build_einsatz_state(einsatz_id, mit_personen=request.user.is_authenticated),
        # Laesst den Browser erkennen, dass die Sitzung abgelaufen ist oder
        # inzwischen jemand anderes angemeldet ist
        'benutzer': benutzer_kurz(request.user),
    })
    antwort['Cache-Control'] = 'private, no-cache'
    return antwort


def _events_pruefen(request, einsatz_id):
    """Zugriffs- und Existenzpruefung; gibt die Datenbankverbindung wieder frei.

    Ohne das Schliessen wuerde jeder Stream seine Verbindung bis zum Ende
    belegen und Postgres bei vielen offenen Browsern keine neuen mehr annehmen.
    """
    try:
        if not darf_lesen(request):
            return anmeldung_noetig(request)
        if not Einsatz.objects.filter(pk=einsatz_id).exists():
            raise Http404
        return None
    finally:
        if not connection.in_atomic_block:
            connection.close()


async def einsatz_events(request, einsatz_id):
    """Server-Sent-Events: meldet allen Clients Aenderungen am Einsatz.

    Es wird nur die Versionsnummer uebertragen; der Client holt daraufhin den
    kompletten Snapshot. So bleiben alle geoeffneten Geraete auf demselben
    Stand, ohne dass zusaetzliche Infrastruktur (Redis o.ae.) noetig ist.
    """
    if request.method != 'GET':
        return HttpResponseNotAllowed(['GET'])
    abgelehnt = await sync_to_async(_events_pruefen)(request, einsatz_id)
    if abgelehnt is not None:
        return abgelehnt
    try:
        client_version = int(request.GET.get('version', 0))
    except ValueError:
        client_version = 0

    async def event_stream():
        bekannt = client_version
        ende = time.monotonic() + SSE_MAX_LIFETIME
        # Initialer Kommentar, damit der Browser die Verbindung als offen sieht
        yield ": verbunden\n\n"
        with waechter().abonnieren(einsatz_id) as abo:
            while time.monotonic() < ende:
                try:
                    bekannt = await asyncio.wait_for(abo.naechste(bekannt), timeout=SSE_PING_INTERVAL)
                except TimeoutError:
                    yield "event: ping\ndata:\n\n"
                else:
                    yield "event: change\ndata: " + json.dumps({'version': bekannt}) + "\n\n"

    antwort = StreamingHttpResponse(event_stream(), content_type='text/event-stream')
    antwort['Cache-Control'] = 'no-cache, no-transform'
    antwort['X-Accel-Buffering'] = 'no'
    return antwort


# ---------------------------------------------------------------------------
# Einzelabfragen fuer externe Abnehmer
# ---------------------------------------------------------------------------

@lesezugriff
def meldung(request, einsatz_id):
    einsatz = get_object_or_404(Einsatz, pk=einsatz_id)
    try:
        last_id = int(request.GET.get('lastID', 0))
    except ValueError:
        return fehlerantwort(request, "lastID muss eine Zahl sein.")
    meldungen = Meldung.objects.filter(Einsatz=einsatz, pk__gt=last_id).order_by('Erstellt', 'pk')
    return JsonResponse(serializers.serialize("json", meldungen, fields=(
        'Inhalt', 'Wichtig', 'Erstellt', 'Autor', 'Einsatz', 'Zug')), safe=False)


@lesezugriff
def summe_Personal(request, einsatz_id):
    return JsonResponse(json.dumps(berechne_summe_personal(einsatz_id)), safe=False)


def _einzelobjekt(modell, pk):
    return JsonResponse(serializers.serialize('json', [get_object_or_404(modell, pk=pk)]), safe=False)


@lesezugriff
def get_ort(request, ort_id):
    return _einzelobjekt(Ort, ort_id)


@lesezugriff
def get_stichwort(request, stichwort_id):
    if '\x00' in stichwort_id:
        raise Http404
    return _einzelobjekt(Stichwort, stichwort_id)


@lesezugriff
def get_zug(request, zug_id):
    return _einzelobjekt(Zug, zug_id)


def get_icons():
    icons = []
    for icon in os.listdir(settings.BASE_DIR / 'doku/static/doku/icons'):
        name = icon.split(".")[0]
        nummer, _, rest = name.partition("_")
        if nummer.isdecimal() and rest:
            icons.append({'path': icon, 'name': rest, 'order': int(nummer)})
        else:
            icons.append({'path': icon, 'name': name, 'order': 999})
    icons.sort(key=lambda i: (i['order'], i['name']))
    return icons


# ---------------------------------------------------------------------------
# Benutzer und Betrieb
# ---------------------------------------------------------------------------

@schreibzugriff
def toggleNightmode(request):
    profil = Profile.objects.get_or_create(user=request.user)[0]
    profil.nightmode = not profil.nightmode
    profil.save()
    ziel = request.META.get('HTTP_REFERER', '/')
    # Offene Weiterleitungen auf fremde Hosts verhindern
    if not url_has_allowed_host_and_scheme(ziel, allowed_hosts={request.get_host()},
                                           require_https=request.is_secure()):
        ziel = '/'
    return HttpResponseRedirect(ziel)


@transaction.atomic
def neuer_benutzer(request):
    """Ersteinrichtung: legt den ersten Administrator an, danach gesperrt."""
    if request.method != 'POST':
        raise PermissionDenied
    # Sperre, damit gleichzeitige Anfragen nicht mehrere Administratoren anlegen
    Einstellungen.load()
    Einstellungen.objects.select_for_update().get(pk=1)
    if User.objects.exists():
        raise PermissionDenied
    username = request.POST.get('username', "").strip().lower()
    password = request.POST.get('password', "")
    try:
        user = User(username=username, is_staff=True, is_superuser=True)
        user.clean_fields(exclude=['password'])
        password_validation.validate_password(password, user)
    except ValidationError as fehler:
        return fehlerantwort(request, " ".join(fehler.messages))
    user.set_password(password)
    user.save()
    login(request, user, backend='django.contrib.auth.backends.ModelBackend')
    return redirect('doku:index')


def csrf_fehler(request, reason=""):
    """Tritt z.B. auf, wenn sich jemand in einem anderen Tab neu angemeldet hat."""
    if wants_json(request):
        return json_fehler("Die Sitzung hat sich geändert. Bitte die Seite neu laden.", 403)
    return csrf_failure(request, reason=reason)


@require_safe
def logo(request, kennung):
    """Hochgeladenes Logo. Oeffentlich, weil es auch auf der Anmeldeseite steht."""
    bild = get_object_or_404(Logo, pk=kennung).Bild
    antwort = HttpResponse(bytes(bild), content_type='image/png')
    # Zu einer Kennung gehoert immer dasselbe Bild
    antwort['Cache-Control'] = 'public, max-age=31536000, immutable'
    return antwort


def healthz(request):
    """Fuer den Container-Healthcheck.

    Bewusst ohne Datenbank: ein Neustart der Anwendung hilft bei deren Ausfall
    nicht, und ein Proxy soll sie danach sofort wieder erreichen.
    """
    return HttpResponse("ok", content_type='text/plain')


# ---------------------------------------------------------------------------
# PDF-Export
# ---------------------------------------------------------------------------

@nur_angemeldet
def einsatz_pdf_export(request, einsatz_id):
    """Generiert ein PDF-Export einer Einsatzdokumentation"""
    einsatz = _einsatz_lesen(einsatz_id)
    fahrzeuge = list(_eingesetzte_fahrzeuge(einsatz_id))
    externe_zuege = list(ZugExtra.objects.filter(Einsatz=einsatz_id).order_by('Name'))
    gesamt = berechne_summe_personal(einsatz_id, fahrzeuge, externe_zuege)['Gesamt']
    sekunden = max(int(einsatz.getDuration().total_seconds()), 0)

    pdf = build_einsatz_pdf({
        'einsatz': einsatz,
        'einstellungen': einstellungen_fuer(request),
        'alle_Meldungen': _meldungen(einsatz_id),
        'eingesetzte_Fahrzeuge': fahrzeuge,
        'externe_zuege': externe_zuege,
        'fahrzeug_gesamt_zugfuehrer': gesamt['zugfuehrer'],
        'fahrzeug_gesamt_gruppenfuehrer': gesamt['gruppenfuehrer'],
        'fahrzeug_gesamt_mannschaft': gesamt['mannschaft'],
        'fahrzeug_gesamt_agt': gesamt['atemschutz'],
        'fahrzeug_gesamt_personal': gesamt['zugfuehrer'] + gesamt['gruppenfuehrer'] + gesamt['mannschaft'],
        'alle_Personen': _personen(request, einsatz_id),
        'dauer_tage': sekunden // 86400,
        'dauer_stunden': (sekunden % 86400) // 3600,
        'dauer_minuten': (sekunden % 3600) // 60,
        'today': timezone.now(),
    })

    antwort = HttpResponse(pdf, content_type='application/pdf')
    dateiname = f'Einsatzdoku_{einsatz.extNummer or einsatz.Nummer}_{einsatz.Stichwort.Kurzname}_{einsatz.Ort.Kurzname}.pdf'
    antwort['Content-Disposition'] = content_disposition_header(True, dateiname.replace('/', '-'))
    antwort['Cache-Control'] = 'private, no-store'
    return antwort
