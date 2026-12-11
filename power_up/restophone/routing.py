from django.urls import re_path

from .consumers import RestophoneHostConsumer, RestophoneTableConsumer

websocket_urlpatterns = [
    re_path(
        r"ws/restophone/table/(?P<device_token>[A-Za-z0-9_-]{8,64})/$",
        RestophoneTableConsumer.as_asgi(),
    ),
    re_path(
        r"ws/restophone/host/(?P<venue_slug>[a-z0-9-]{1,80})/$",
        RestophoneHostConsumer.as_asgi(),
    ),
]
