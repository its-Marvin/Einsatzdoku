"""Zugriffsregeln und einheitliche Antworten fuer alle Views.

Jede View traegt genau einen dieser Dekoratoren:
  * ``lesezugriff``     - Lesen; ohne Anmeldung nur, wenn in den Einstellungen erlaubt
  * ``nur_angemeldet``  - Lesen personenbezogener Daten; immer mit Anmeldung
  * ``schreibzugriff``  - Aendern; nur POST, mit Anmeldung, in einer Transaktion
"""
from functools import wraps

from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import HttpResponse, HttpResponseNotAllowed, JsonResponse
from django.shortcuts import resolve_url
from django.conf import settings
from django.utils.html import escape

from .models import Einstellungen


class Eingabefehler(Exception):
    """Ungueltige Eingabe; der Text wird dem Benutzer angezeigt."""


class EinsatzBeendet(PermissionDenied):
    """Schreibzugriff auf einen bereits beendeten Einsatz."""


def einstellungen_fuer(request):
    """Einstellungen, hoechstens einmal pro Anfrage geladen."""
    if not hasattr(request, '_einstellungen'):
        request._einstellungen = Einstellungen.load()
    return request._einstellungen


def darf_lesen(request):
    return request.user.is_authenticated or einstellungen_fuer(request).LesenOhneAnmeldung


def wants_json(request):
    """Erkennt Anfragen der Live-Oberflaeche (fetch) gegenueber Formular-Posts."""
    if request.headers.get('X-Requested-With') in ('fetch', 'XMLHttpRequest'):
        return True
    return 'application/json' in request.headers.get('Accept', '')


def json_fehler(text, status, **weitere):
    return JsonResponse({'ok': False, 'error': str(text), **weitere}, status=status)


def anmeldung_noetig(request):
    if wants_json(request):
        return json_fehler("Die Sitzung ist abgelaufen. Bitte neu anmelden.", 401,
                           login=resolve_url(settings.LOGIN_URL))
    return redirect_to_login(request.get_full_path())


def fehlerantwort(request, text, status=400):
    if wants_json(request):
        return json_fehler(text, status)
    return HttpResponse(
        "<!DOCTYPE html><html lang=\"de\"><meta charset=\"utf-8\"><title>Fehler</title>"
        "<h1>Fehler bei der Verarbeitung</h1><p>" + escape(str(text)) + "</p>", status=status)


def validierungstext(fehler):
    """Macht aus einem ValidationError einen anzeigbaren Satz."""
    if hasattr(fehler, 'message_dict'):
        return " ".join(f"{feld}: {' '.join(texte)}" for feld, texte in fehler.message_dict.items())
    return " ".join(fehler.messages)


def lesezugriff(view):
    @wraps(view)
    def geprueft(request, *args, **kwargs):
        if request.method not in ('GET', 'HEAD'):
            return HttpResponseNotAllowed(['GET', 'HEAD'])
        if not darf_lesen(request):
            return anmeldung_noetig(request)
        return view(request, *args, **kwargs)
    return geprueft


def nur_angemeldet(view):
    @wraps(view)
    def geprueft(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return anmeldung_noetig(request)
        return view(request, *args, **kwargs)
    return geprueft


def schreibzugriff(view):
    @wraps(view)
    def geprueft(request, *args, **kwargs):
        if request.method != 'POST':
            return HttpResponseNotAllowed(['POST'])
        if not request.user.is_authenticated:
            if wants_json(request):
                return anmeldung_noetig(request)
            raise PermissionDenied
        # Wer arbeitet, bleibt angemeldet: jeder Schreibzugriff verlaengert die Sitzung
        request.session.modified = True
        try:
            with transaction.atomic():
                return view(request, *args, **kwargs)
        except EinsatzBeendet:
            if wants_json(request):
                return json_fehler("Der Einsatz ist beendet und kann nicht mehr geändert werden.", 403)
            raise
        except Eingabefehler as fehler:
            return fehlerantwort(request, fehler)
    return geprueft
