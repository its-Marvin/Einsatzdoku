from django.utils.functional import SimpleLazyObject

from .zugriff import einstellungen_fuer


def basis(request):
    """Stellt allen Seiten (auch Anmeldung und Fehlerseiten) die Kopfdaten bereit."""
    user = getattr(request, 'user', None)
    autor = user if user is not None and user.is_authenticated else None
    return {
        # Verzoegert, damit z.B. Admin-Seiten keine zusaetzliche Abfrage ausloesen
        'einstellungen': SimpleLazyObject(lambda: einstellungen_fuer(request)),
        'autor': autor,
        'autor_name': (autor.get_full_name() or autor.get_username()) if autor else "",
    }
