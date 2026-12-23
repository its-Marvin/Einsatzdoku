from django.db import migrations

# Reihenfolge ist wichtig: '&amp;' zuletzt aufloesen, sonst wuerde aus dem
# eingegebenen Text '&lt;' ein '<'.
ZEICHEN = (('&lt;', '<'), ('&gt;', '>'), ('&quot;', '"'), ('&#x27;', "'"), ('&#39;', "'"), ('&amp;', '&'))


def _demaskieren(text):
    for maskiert, zeichen in ZEICHEN:
        text = text.replace(maskiert, zeichen)
    return text


def _umwandeln(apps, funktion):
    for modell, feld in (('Einsatzstellen_Notizen', 'Notiz'), ('Einsatzstellen', 'OrtFrei')):
        Modell = apps.get_model('doku', modell)
        for pk, alt in Modell.objects.exclude(**{feld: None}).values_list('pk', feld).iterator():
            neu = funktion(alt)
            if neu != alt:
                # update() statt save(): keine Signale, kein neuer Zeitstempel
                Modell.objects.filter(pk=pk).update(**{feld: neu})


def vorwaerts(apps, schema_editor):
    _umwandeln(apps, _demaskieren)


def rueckwaerts(apps, schema_editor):
    from django.utils.html import escape
    _umwandeln(apps, lambda text: str(escape(text)))


class Migration(migrations.Migration):
    """OEL-Freitexte wurden bisher HTML-maskiert gespeichert.

    Dadurch erschien z.B. "Müller &amp; Söhne" in Ansicht und PDF. Ab jetzt wird
    der Originaltext gespeichert und erst bei der Ausgabe maskiert. Meldungen
    bleiben unveraendert, da das Einsatztagebuch nicht nachtraeglich
    bearbeitet werden darf.
    """

    dependencies = [
        ('doku', '0004_validierung_und_einstellungen'),
    ]

    operations = [
        migrations.RunPython(vorwaerts, rueckwaerts),
    ]
