import io

from django.core.exceptions import ValidationError
from django.forms import ClearableFileInput, FileField, ModelForm
from django.forms.widgets import TextInput
from django.urls import reverse
from PIL import Image, ImageOps

from .models import Einstellungen, Ort, Zug

# Kein SVG: es kann Skripte enthalten
LOGO_FORMATE = ('PNG', 'JPEG', 'WEBP', 'GIF')
MAX_LOGO_BYTES = 5 * 1024 * 1024
MAX_LOGO_PIXEL = 25_000_000
# Angezeigt wird das Logo 60 Pixel hoch, das reicht auch fuer scharfe Bildschirme
LOGO_KANTE = 512


def logo_als_png(datei):
    """Prueft ein hochgeladenes Bild und gibt es verkleinert als PNG zurueck.

    Durch das Neuschreiben bleibt nur das Bild uebrig, keine versteckten
    Inhalte und keine Metadaten wie der Aufnahmeort.
    """
    if datei.size > MAX_LOGO_BYTES:
        raise ValidationError("Die Datei ist zu groß, erlaubt sind höchstens 5 MB.")
    try:
        with Image.open(datei, formats=LOGO_FORMATE) as bild:
            if bild.width * bild.height > MAX_LOGO_PIXEL:
                raise ValidationError("Das Bild hat zu viele Pixel, erlaubt sind höchstens 25 Megapixel.")
            bild = ImageOps.exif_transpose(bild).convert('RGBA')
    except ValidationError:
        raise
    except Exception as fehler:
        # Pillow meldet kaputte Dateien mit sehr unterschiedlichen Ausnahmen
        raise ValidationError("Die Datei ist kein lesbares Bild (PNG, JPEG, WebP oder GIF).") from fehler
    bild.thumbnail((LOGO_KANTE, LOGO_KANTE))
    ausgabe = io.BytesIO()
    bild.save(ausgabe, 'PNG', optimize=True)
    return ausgabe.getvalue()


class AktuellesLogo:
    """Was das Dateifeld als vorhandene Datei anzeigt."""

    def __init__(self, kennung):
        self.url = reverse('doku:logo', args=[kennung])

    def __str__(self):
        return "eigenes Logo"


class EinstellungenForm(ModelForm):
    LogoDatei = FileField(
        label="Logo", required=False,
        widget=ClearableFileInput(attrs={'accept': "image/png,image/jpeg,image/webp,image/gif"}),
        help_text="Steht links neben dem Namen, z.B. das Wappen. PNG, JPEG, WebP oder GIF, höchstens 5 MB, am besten "
                  "mit durchsichtigem Hintergrund. Ohne eigenes Logo erscheint eine Flamme. Andere Geräte zeigen "
                  "eine Änderung nach dem Neuladen der Seite.")

    class Meta:
        model = Einstellungen
        fields = '__all__'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.Logo_id:
            self.fields['LogoDatei'].initial = AktuellesLogo(self.instance.Logo_id)

    def clean_LogoDatei(self):
        """PNG-Daten eines neuen Logos, False zum Entfernen, sonst None."""
        wert = self.cleaned_data['LogoDatei']
        if wert is False:
            return False
        return logo_als_png(wert) if 'LogoDatei' in self.changed_data else None


class ZugForm(ModelForm):
    class Meta:
        model = Zug
        fields = '__all__'
        widgets = {
            'Farbe': TextInput(attrs={'type': 'color'}),
        }

    def clean_Name(self):
        name = self.cleaned_data['Name']
        if name.casefold() == "gesamt":
            raise ValidationError("\"Gesamt\" ist für die Summe reserviert. Bitte einen anderen Namen wählen.")
        return name


class OrtForm(ModelForm):
    class Meta:
        model = Ort
        fields = '__all__'
        widgets = {
            'Farbe': TextInput(attrs={'type': 'color'}),
        }
