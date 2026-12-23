from django.db import models, transaction, IntegrityError
from django.db.models import F
from django.core.validators import MaxValueValidator, MinValueValidator, RegexValidator
from django.contrib.auth import get_user_model
from django.contrib.auth.models import User
from django.dispatch import receiver
from django.db.models.signals import post_save, post_delete
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.html import escape
from django.utils.safestring import mark_safe

FARBE_VALIDATOR = RegexValidator(r'^#[0-9a-fA-F]{6}$', "Bitte eine Farbe im Format #rrggbb angeben.")


def _uhrzeit(zeitpunkt):
    return date_format(timezone.localtime(zeitpunkt), 'H:i')


def _ist_heute(zeitpunkt):
    # Beide Seiten in lokaler Zeit vergleichen: in UTC beginnt der Tag erst um
    # 1 bzw. 2 Uhr nachts.
    return timezone.localtime(zeitpunkt).date() == timezone.localdate()


def zeitzusatz(zeitpunkt):
    """" MESZ"/" MEZ" in der doppelten Stunde bei der Umstellung auf Winterzeit, sonst leer."""
    lokal = timezone.localtime(zeitpunkt)
    if lokal.replace(fold=0).utcoffset() == lokal.replace(fold=1).utcoffset():
        return ""
    return " MESZ" if lokal.dst() else " MEZ"


class Meldung(models.Model):
    Inhalt = models.TextField(blank=False)
    Wichtig = models.BooleanField(default=False)
    Erstellt = models.DateTimeField(auto_now_add=True, editable=False)
    Autor = models.ForeignKey(get_user_model(), on_delete=models.PROTECT, editable=False)
    Einsatz = models.ForeignKey('Einsatz', on_delete=models.PROTECT, editable=False)
    Zug = models.ForeignKey('Zug', on_delete=models.PROTECT, null=True, default=None, blank=True)
    # Vom Browser vergebener Schluessel: wird dieselbe Eingabe nach einem
    # Verbindungsabbruch erneut gesendet, entsteht keine zweite Meldung.
    Schluessel = models.UUIDField(null=True, blank=True, unique=True, editable=False, default=None)

    class Meta:
        # Absicherung: ohne expliziten Tiebreaker ist die Reihenfolge bei
        # identischen Zeitstempeln (z.B. MySQL DATETIME ohne Mikrosekunden)
        # nicht deterministisch.
        ordering = ('Erstellt', 'pk')

    def __str__(self):
        return timezone.localtime(self.Erstellt).strftime('%H:%M:%S') + " - " + str(self.Inhalt) + " [" + str(self.Autor) + "]"

    def getTimeCreated(self):
        return _uhrzeit(self.Erstellt)

    def getZeitzusatz(self):
        return zeitzusatz(self.Erstellt)

    def getDateCreated(self):
        return date_format(timezone.localtime(self.Erstellt), 'd. F Y')

    def getTimeOrDate(self):
        if _ist_heute(self.Erstellt):
            return self.getTimeCreated()
        else:
            return self.getDateCreated() + " " + self.getTimeCreated()


class Einsatz(models.Model):
    Erstellt = models.DateTimeField(auto_now_add=True, editable=False)
    Nummer = models.AutoField(primary_key=True, editable=False)
    extNummer = models.BigIntegerField(null=True, blank=True, validators=[MinValueValidator(0)])
    Einsatzleiter = models.CharField(max_length=200, default="", blank=True)
    Stichwort = models.ForeignKey('Stichwort', null=False, on_delete=models.PROTECT)
    Adresse = models.CharField(max_length=200, blank=True)
    Ort = models.ForeignKey('Ort', on_delete=models.PROTECT)
    OrtFrei = models.CharField(max_length=200, null=True, blank=True)
    Ende = models.DateTimeField(default=None, null=True, editable=False)
    Training = models.BooleanField(default=False)

    def __str__(self):
        return str(self.Nummer) + "_" + self.Stichwort.Kurzname + "_" + self.Ort.Kurzname

    def getYear(self):
        return timezone.localtime(self.Erstellt).strftime('%Y')

    def getDuration(self):
        if self.Ende:
            return self.Ende - self.Erstellt
        else:
            return timezone.now() - self.Erstellt

    def getMapsCompatibleAdress(self):
        if self.OrtFrei:
            return self.Adresse + ", " + self.OrtFrei
        else:
            return self.Adresse + ", " + self.Ort.Langname


class Zug(models.Model):
    Name = models.CharField(max_length=50, null=False, blank=False)
    Farbe = models.CharField(max_length=7, default="#bbbbbb", validators=[FARBE_VALIDATOR])

    def __str__(self):
        return str(self.Name)


class ZugExtra(models.Model):
    Zugfuehrer = models.IntegerField(validators=[MinValueValidator(0)])
    Gruppenfuehrer = models.IntegerField(validators=[MinValueValidator(0)])
    Mannschaft = models.IntegerField(validators=[MinValueValidator(0)])
    Atemschutz = models.IntegerField(validators=[MinValueValidator(0)])
    Name = models.CharField(max_length=50, null=False, blank=False)
    Einsatz = models.ForeignKey('Einsatz', on_delete=models.PROTECT, editable=False)

    def __str__(self):
        return str(self.Name) + " - Stärke: " + str(self.Zugfuehrer) + "/" + str(
            self.Gruppenfuehrer) + "/" + str(self.Mannschaft) + " (" + str(self.Atemschutz) + " AGT)"


class Ort(models.Model):
    PLZ = models.IntegerField(primary_key=True, validators=[MinValueValidator(0), MaxValueValidator(99999)])
    Kurzname = models.CharField(max_length=3, null=False, blank=False)
    Langname = models.CharField(max_length=20, null=False, blank=False)
    Farbe = models.CharField(max_length=7, default="#bbbbbb", validators=[FARBE_VALIDATOR])

    def __str__(self):
        return str(self.Langname)


class Stichwort(models.Model):
    Kurzname = models.CharField(max_length=4, primary_key=True, blank=False)
    Langname = models.CharField(max_length=50, null=False, blank=False)

    def __str__(self):
        return str(self.Kurzname) + " " + str(self.Langname)


class Fahrzeug(models.Model):
    Zugfuehrer = models.IntegerField(validators=[MinValueValidator(0), MaxValueValidator(9)])
    Gruppenfuehrer = models.IntegerField(validators=[MinValueValidator(0), MaxValueValidator(9)])
    Mannschaft = models.IntegerField(validators=[MinValueValidator(0), MaxValueValidator(9)])
    Atemschutz = models.IntegerField(validators=[MinValueValidator(0), MaxValueValidator(9)])
    Name = models.ForeignKey('Fahrzeuge', editable=False, on_delete=models.PROTECT)
    Autor = models.ForeignKey(get_user_model(), on_delete=models.PROTECT, editable=False)
    Einsatz = models.ForeignKey('Einsatz', on_delete=models.PROTECT, editable=False)

    def __str__(self):
        return str(self.Name.Funkname) + " - Stärke: " + str(self.Zugfuehrer) + "/" + str(
            self.Gruppenfuehrer) + "/" + str(self.Mannschaft) + " (" + str(self.Atemschutz) + " AGT)"


class Fahrzeuge(models.Model):
    Funkname = models.CharField(max_length=8, primary_key=True, blank=False, null=False)
    Ort = models.ForeignKey('Ort', on_delete=models.PROTECT)
    Typ = models.CharField(max_length=10, null=False, blank=False)
    Zug = models.ForeignKey('Zug', on_delete=models.PROTECT)

    def __str__(self):
        return str(self.Funkname) + " " + self.Typ + " " + self.Ort.Langname


class Person(models.Model):
    Nachname = models.CharField(max_length=50, null=False, blank=False, editable=False)
    Vorname = models.CharField(max_length=50, null=False, blank=False, editable=False)
    Rolle = models.CharField(max_length=50, null=False, blank=False, editable=False)
    Notizen = models.CharField(max_length=200, blank=True)
    Einsatz = models.ForeignKey('Einsatz', on_delete=models.PROTECT, editable=False)

    def __str__(self):
        return self.Nachname + ", " + self.Vorname + " (" + self.Rolle + ")"


class Aufgabe(models.Model):
    """Notiz oder Aufgabe zu einem Einsatz.

    Arbeitshilfe, kein Teil des Einsatzprotokolls: im Gegensatz zu Meldungen
    aenderbar und nicht im PDF enthalten.
    """
    Einsatz = models.ForeignKey('Einsatz', on_delete=models.PROTECT, editable=False)
    Text = models.CharField(max_length=500)
    Autor = models.ForeignKey(get_user_model(), on_delete=models.PROTECT, editable=False)
    Erstellt = models.DateTimeField(auto_now_add=True, editable=False)
    Erledigt = models.DateTimeField(null=True, blank=True, default=None)
    # Wie bei Meldung: verhindert Dubletten bei erneutem Absenden
    Schluessel = models.UUIDField(null=True, blank=True, unique=True, editable=False, default=None)

    class Meta:
        ordering = ('pk',)

    def __str__(self):
        return self.Text


class Einheiten(models.Model):
    Einsatz = models.ForeignKey('Einsatz', on_delete=models.PROTECT)
    Name = models.CharField(max_length=50, null=False, blank=False)

    def __str__(self):
        return self.Name

    def getAnzahlEinsatzstellen(self):
        return Einsatzstellen.objects.filter(Einheit=self).filter(Abgeschlossen=None).count()


class Einsatzstellen(models.Model):
    Einsatz = models.ForeignKey('Einsatz', on_delete=models.PROTECT)
    Ort = models.ForeignKey('Ort', on_delete=models.PROTECT)
    OrtFrei = models.CharField(max_length=200, null=True, blank=True)
    Name = models.CharField(max_length=50, null=False, blank=False)
    Einheit = models.ForeignKey('Einheiten', null=True, blank=True, on_delete=models.PROTECT)
    Gemeldet = models.DateTimeField(auto_now_add=True)
    Zugewiesen = models.DateTimeField(blank=True, null=True)
    Abgeschlossen = models.DateTimeField(blank=True, null=True)

    class Meta:
        ordering = ('Gemeldet', 'Ort')

    def __str__(self):
        if self.Ort.PLZ == 0:
            return self.Name + ", " + (self.OrtFrei or self.Ort.Langname)
        else:
            return self.Name + ", " + self.Ort.Langname


class Einsatzstellen_Notizen(models.Model):
    Einsatz = models.ForeignKey('Einsatz', on_delete=models.PROTECT)
    Einsatzstelle = models.ForeignKey('Einsatzstellen', on_delete=models.PROTECT)
    Notiz = models.TextField(null=False, blank=True, default="")
    Erfasst = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.Notiz + " (" + self.get_time_or_date() + ")"

    def get_html_multiline(self):
        # Gespeichert wird der Originaltext, maskiert wird erst bei der Ausgabe
        return mark_safe(escape(self.Notiz).replace("\n", "<br>"))

    def get_time_created(self):
        return _uhrzeit(self.Erfasst)

    def get_date_created(self):
        return date_format(timezone.localtime(self.Erfasst), 'd. M Y')

    def get_datetime_short(self):
        return date_format(timezone.localtime(self.Erfasst), 'D H:i')

    def get_time_or_date(self):
        if _ist_heute(self.Erfasst):
            return self.get_time_created()
        else:
            return self.get_date_created() + " " + self.get_time_created()


class Profile(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE)
    nightmode = models.BooleanField(default=True)


class SingletonModel(models.Model):
    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        self.pk = 1
        super(SingletonModel, self).save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        pass

    @classmethod
    def load(cls):
        obj, created = cls.objects.get_or_create(pk=1)
        return obj


class Logo(models.Model):
    """Hochgeladenes Logo, immer als PNG (siehe forms.EinstellungenForm).

    Liegt in der Datenbank, damit es in jeder Sicherung enthalten ist und der
    Container kein weiteres Volume braucht. Eigene Tabelle, weil die
    Einstellungen bei jeder Anfrage geladen werden.
    """
    # Pruefsumme des Inhalts: ein neues Bild bekommt dadurch eine neue Adresse
    Kennung = models.CharField(max_length=32, primary_key=True)
    Bild = models.BinaryField()


class Einstellungen(SingletonModel):
    Name = models.CharField(max_length=50, null=False, default="Einsatzverwaltung")
    # Leer: mitgeliefertes Logo (static/doku/logo.svg)
    Logo = models.ForeignKey(Logo, on_delete=models.SET_NULL, null=True, blank=True, editable=False)
    Hydranten = models.CharField(max_length=1000, null=False, default="http://openfiremap.org/")
    Lagekarten = models.BooleanField(default=True)
    Personen = models.BooleanField(default=True)
    Fahrzeuge = models.BooleanField(default=True)
    Einsatzleiter = models.BooleanField(default=True)
    Einsatznummer = models.BooleanField(default=True)
    LesenOhneAnmeldung = models.BooleanField(
        "Lesen ohne Anmeldung", default=True,
        help_text="Einsätze und Meldungen sind auch ohne Anmeldung lesbar. "
                  "Beteiligte Personen, Notizen und der PDF-Export erfordern immer eine Anmeldung.")

    class Meta:
        verbose_name = "Einstellungen"
        verbose_name_plural = "Einstellungen"

    def __str__(self):
        return "Allgemeine Einstellungen"


class EinsatzRevision(models.Model):
    """Zaehler, der bei jeder Aenderung an einem Einsatz erhoeht wird.

    Damit koennen alle geoeffneten Clients erkennen, ob sich der Zustand des
    Einsatzes geaendert hat, ohne jedes Mal den kompletten Datenbestand zu
    uebertragen. Der Zaehler liegt bewusst in der Datenbank, damit die
    Synchronisation auch mit mehreren Worker-Prozessen funktioniert und keine
    zusaetzliche Infrastruktur (z.B. Redis) noetig ist.
    """
    Einsatz = models.OneToOneField('Einsatz', on_delete=models.CASCADE, primary_key=True,
                                   related_name='Revision', editable=False)
    Version = models.BigIntegerField(default=0, editable=False)
    Geaendert = models.DateTimeField(default=timezone.now, editable=False)

    def __str__(self):
        return "Einsatz " + str(self.Einsatz_id) + " (Version " + str(self.Version) + ")"

    @classmethod
    def get_version(cls, einsatz_id):
        version = cls.objects.filter(Einsatz_id=einsatz_id).values_list('Version', flat=True).first()
        return version or 0

    @classmethod
    def bump(cls, einsatz_id):
        """Erhoeht den Zaehler atomar (race-condition-sicher)."""
        if einsatz_id is None:
            return
        updated = cls.objects.filter(Einsatz_id=einsatz_id).update(Version=F('Version') + 1,
                                                                   Geaendert=timezone.now())
        if not updated:
            try:
                # Eigener Savepoint: ein IntegrityError wuerde sonst die
                # umgebende Transaktion unbrauchbar machen
                with transaction.atomic():
                    cls.objects.create(Einsatz_id=einsatz_id, Version=1)
            except IntegrityError:
                # Parallel angelegt -> einfach hochzaehlen
                cls.objects.filter(Einsatz_id=einsatz_id).update(Version=F('Version') + 1,
                                                                 Geaendert=timezone.now())


def _einsatz_id_of(instance):
    if isinstance(instance, Einsatz):
        return instance.pk
    return getattr(instance, 'Einsatz_id', None)


# Alle Modelle, deren Aenderungen fuer die Live-Ansicht relevant sind
VERSIONIERTE_MODELLE = (
    Einsatz,
    Meldung,
    Fahrzeug,
    ZugExtra,
    Person,
    Aufgabe,
    Einheiten,
    Einsatzstellen,
    Einsatzstellen_Notizen,
)


def _bump_revision(sender, instance, **kwargs):
    EinsatzRevision.bump(_einsatz_id_of(instance))


for _modell in VERSIONIERTE_MODELLE:
    post_save.connect(_bump_revision, sender=_modell,
                      dispatch_uid='revision_save_' + _modell.__name__)
    post_delete.connect(_bump_revision, sender=_modell,
                        dispatch_uid='revision_delete_' + _modell.__name__)


# Stammdaten, die in der Ansicht jedes Einsatzes vorkommen koennen
STAMMDATEN_MODELLE = (Zug, Ort, Stichwort, Fahrzeuge)


def _bump_laufende(sender, **kwargs):
    # Feste Reihenfolge, damit sich zwei Aenderungen nicht gegenseitig sperren
    for einsatz_id in Einsatz.objects.filter(Ende=None).order_by('pk').values_list('pk', flat=True):
        EinsatzRevision.bump(einsatz_id)


for _modell in STAMMDATEN_MODELLE:
    post_save.connect(_bump_laufende, sender=_modell, dispatch_uid='stammdaten_save_' + _modell.__name__)
    post_delete.connect(_bump_laufende, sender=_modell, dispatch_uid='stammdaten_delete_' + _modell.__name__)


@receiver(post_save, sender=User)
def create_user_profile(sender, instance, created, **kwargs):
    if created:
        Profile.objects.get_or_create(user=instance)
