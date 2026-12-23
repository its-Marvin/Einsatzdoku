import hashlib

from django.contrib import admin
from django.templatetags.static import static
from django.urls import reverse
from django.utils.html import format_html

from .anmeldung import AdminAnmeldeForm
from .forms import EinstellungenForm, OrtForm, ZugForm
from .models import Einstellungen, Fahrzeuge, Logo, Ort, Stichwort, Zug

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

    form = EinstellungenForm
    readonly_fields = ('Aktuelles_Logo',)

    def get_fields(self, request, obj=None):
        # Das Logo gehoert zum Namen, eigene Formularfelder stuenden sonst am Ende
        vorne = ['Name', 'Aktuelles_Logo', 'LogoDatei']
        return vorne + [feld for feld in super().get_fields(request, obj) if feld not in vorne]

    @admin.display(description="Aktuelles Logo")
    def Aktuelles_Logo(self, obj):
        adresse = reverse('doku:logo', args=[obj.Logo_id]) if obj and obj.Logo_id else static('doku/logo.svg')
        return format_html('<img src="{}" height="60" alt="">', adresse)

    def save_model(self, request, obj, form, change):
        datei = form.cleaned_data.get('LogoDatei')
        if datei:
            kennung = hashlib.sha256(datei).hexdigest()[:32]
            obj.Logo, _ = Logo.objects.get_or_create(Kennung=kennung, defaults={'Bild': datei})
        elif datei is False:
            obj.Logo = None
        super().save_model(request, obj, form, change)
        Logo.objects.exclude(pk=obj.Logo_id).delete()

    def has_delete_permission(self, request, obj=None):
        return False

    def has_add_permission(self, request):
        return super().has_add_permission(request) and not Einstellungen.objects.exists()
