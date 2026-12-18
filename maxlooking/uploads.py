from django.core.files.uploadhandler import MemoryFileUploadHandler, StopUpload
from django.http import HttpResponse

from .photos import MAX_BYTES


class PhotoHandler(MemoryFileUploadHandler):
    """Bound the combined file payload without using Django's disk handler."""

    def handle_raw_input(self, *args, **kwargs):
        self.activated = True
        self.remaining = MAX_BYTES

    def receive_data_chunk(self, raw_data, start):
        self.remaining -= len(raw_data)
        if self.remaining < 0:
            raise StopUpload()
        return super().receive_data_chunk(raw_data, start)


class PrivateUploadMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if (
            getattr(request, "urlconf", None) == "azureproject.urls_maxlooking"
            and request.path_info == "/photos/"
            and request.method == "POST"
        ):
            length = request.META.get("CONTENT_LENGTH") or "0"
            if not length.isdecimal() or int(length) > MAX_BYTES + 65536:
                return HttpResponse("Choose a photo up to 8 MiB.", status=413)
            request.upload_handlers = [PhotoHandler(request)]
        return self.get_response(request)
