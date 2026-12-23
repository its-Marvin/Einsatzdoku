"""WhiteNoise fuer den ASGI-Betrieb."""
from asgiref.sync import iscoroutinefunction, markcoroutinefunction, sync_to_async
from django.http import HttpResponse
from whitenoise.middleware import WhiteNoiseMiddleware


class AsgiWhiteNoiseMiddleware(WhiteNoiseMiddleware):
    """WhiteNoise ohne Umweg ueber einen Thread fuer jede Anfrage.

    Das Original ist rein synchron: unter ASGI laeuft dann jede Anfrage (auch
    der SSE-Stream) durch einen zusaetzlichen Thread-Wechsel, und Django warnt
    bei jeder Datei vor dem synchronen Datei-Iterator.
    """
    sync_capable = True
    async_capable = True

    def __init__(self, get_response=None, *args, **kwargs):
        super().__init__(get_response, *args, **kwargs)
        if iscoroutinefunction(get_response):
            markcoroutinefunction(self)

    def __call__(self, request):
        if iscoroutinefunction(self):
            return self.__acall__(request)
        return super().__call__(request)

    async def __acall__(self, request):
        if self.autorefresh:
            datei = await sync_to_async(self.find_file)(request.path_info)
        else:
            datei = self.files.get(request.path_info)
        if datei is None:
            return await self.get_response(request)
        return await sync_to_async(self._antwort, thread_sensitive=False)(datei, request)

    @staticmethod
    def _antwort(datei, request):
        """Die Dateien sind klein und werden deshalb komplett gelesen."""
        quelle = datei.get_response(request.method, request.META)
        inhalt = b""
        if quelle.file is not None:
            with quelle.file as f:
                inhalt = f.read()
        antwort = HttpResponse(inhalt, status=int(quelle.status))
        del antwort['Content-Type']
        for name, wert in quelle.headers:
            antwort[name] = wert
        return antwort
