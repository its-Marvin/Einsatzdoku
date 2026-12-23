"""Anmeldung mit Begrenzung der Fehlversuche."""
import hashlib
import ipaddress

from django import forms
from django.conf import settings
from django.contrib.admin.forms import AdminAuthenticationForm
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.views import LoginView
from django.core.cache import cache

# Bewusst grosszuegig und kurz: im Einsatz darf sich niemand laenger aussperren
MAX_FEHLVERSUCHE = 10
SPERRZEIT = 120


def client_ip(request):
    """IP des Clients; hinter einem Reverse-Proxy aus X-Forwarded-For.

    Ausgewertet wird nur der letzte Eintrag, den der eigene Proxy angehaengt hat.
    Ohne Proxy koennte jeder den Kopf selbst setzen und die Begrenzung umgehen.
    """
    ip = request.META.get('REMOTE_ADDR') or ''
    if not settings.HINTER_PROXY:
        return ip
    weitergeleitet = request.META.get('HTTP_X_FORWARDED_FOR', '').split(',')[-1].strip()
    try:
        if weitergeleitet and ipaddress.ip_address(ip).is_private:
            return str(ipaddress.ip_address(weitergeleitet))
    except ValueError:
        pass
    return ip


class AnmeldeForm(AuthenticationForm):
    def clean_username(self):
        """Gross-/Kleinschreibung ist egal, solange der Name eindeutig bleibt."""
        eingabe = self.cleaned_data['username']
        User = get_user_model()
        if User.objects.filter(username=eingabe).exists():
            return eingabe
        treffer = list(User.objects.filter(username__iexact=eingabe).values_list('username', flat=True)[:2])
        return treffer[0] if len(treffer) == 1 else eingabe

    def _schluessel(self):
        kennung = f"{client_ip(self.request)}|{self.cleaned_data.get('username', '').lower()}"
        return "anmeldung:" + hashlib.sha256(kennung.encode()).hexdigest()

    def clean(self):
        schluessel = self._schluessel()
        if cache.get(schluessel, 0) >= MAX_FEHLVERSUCHE:
            raise forms.ValidationError("Zu viele Fehlversuche. Bitte in zwei Minuten erneut versuchen.",
                                        code='gesperrt')
        try:
            ergebnis = super().clean()
        except forms.ValidationError:
            cache.add(schluessel, 0, SPERRZEIT)
            try:
                cache.incr(schluessel)
            except ValueError:
                # Eintrag genau in diesem Moment abgelaufen
                cache.set(schluessel, 1, SPERRZEIT)
            raise
        cache.delete(schluessel)
        return ergebnis


class AdminAnmeldeForm(AnmeldeForm, AdminAuthenticationForm):
    """Anmeldung im Adminbereich: gleiche Begrenzung, nur fuer Mitarbeiter-Konten."""


class Anmeldung(LoginView):
    authentication_form = AnmeldeForm
