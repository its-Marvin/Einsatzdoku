from django.contrib import admin

from .anmeldung import AdminAnmeldeForm
from .forms import OrtForm, ZugForm
from .models import Einstellungen, Fahrzeuge, Ort, Stichwort, Zug

# Gleiche Begrenzung der Fehlversuche wie bei der normalen Anmeldung
admin.site.login_form = AdminAnmeldeForm


class StammdatenAdmin(admin.ModelAdmin):
    """Der Schluessel (z.B. die PLZ) ist nach dem Anlegen nicht mehr aenderbar.

    Django wuerde sonst einen vorhandenen Datensatz mit dem neuen Schluessel
    ueberschreiben und damit auch abgeschlossene Einsaetze veraendern.
    """

    def get_readonly_fields(self, request, obj=None):
        felder = super().get_readonly_fields(request, obj)
        return felder if obj is None else (*felder, self.opts.pk.name)


@admin.register(Fahrzeuge)
class FahrzeugeAdmin(StammdatenAdmin):
    list_display = ('Funkname', 'Typ', 'Ort')


@admin.register(Stichwort)
class StichwortAdmin(StammdatenAdmin):
    list_display = ('Kurzname', 'Langname')


@admin.register(Ort)
class OrtAdmin(StammdatenAdmin):
    list_display = ('PLZ', 'Kurzname', 'Langname')
    form = OrtForm


@admin.register(Zug)
class ZugAdmin(admin.ModelAdmin):
    form = ZugForm


@admin.register(Einstellungen)
class EinstellungenAdmin(admin.ModelAdmin):
    """Es gibt genau einen Datensatz.

    Nach dem Loeschen oder erneuten Anlegen gaelten wieder die
    Voreinstellungen, z.B. Lesen ohne Anmeldung.
    """

    def has_delete_permission(self, request, obj=None):
        return False

    def has_add_permission(self, request):
        return super().has_add_permission(request) and not Einstellungen.objects.exists()
