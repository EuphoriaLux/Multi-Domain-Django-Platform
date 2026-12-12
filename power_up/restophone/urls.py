from django.urls import path

from . import views

app_name = "restophone"

urlpatterns = [
    path("t/<str:device_token>/", views.table_kiosk, name="table_kiosk"),
    path(
        "t/<str:device_token>/ice-servers/",
        views.table_ice_servers,
        name="table_ice_servers",
    ),
    path("host/", views.host_home, name="host_home"),
    path("host/<slug:venue_slug>/", views.host_console, name="host_console"),
]
