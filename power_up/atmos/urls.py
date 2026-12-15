from django.urls import path

from . import views

app_name = "atmos"

urlpatterns = [
    # Guest zone — anonymous, cookie-scoped (spec §6.1)
    path("t/<str:qr_token>/", views.guest_scan, name="guest_scan"),
    path("join/", views.guest_join, name="guest_join"),
    path("menu/", views.guest_menu, name="guest_menu"),
    path("cart/add/", views.cart_add, name="cart_add"),
    path("cart/update/", views.cart_update, name="cart_update"),
    path("cart/", views.cart_detail, name="cart_detail"),
    path("order/place/", views.order_place, name="order_place"),
    path("order/<uuid:pk>/", views.order_status, name="order_status"),
    # Table tablet (the Restophone kiosk device) + Bar Story
    path("tablet/<str:tablet_token>/", views.tablet_home, name="tablet_home"),
    path("tablet/<str:tablet_token>/start/", views.tablet_start, name="tablet_start"),
    path("tab/", views.tab_detail, name="tab_detail"),
    path("tab/pay/", views.tab_pay, name="tab_pay"),
    path("tab/paid/", views.tab_paid, name="tab_paid"),
    path("story/", views.bar_story, name="bar_story"),
    # Staff zone — @staff_member_required (spec §6.2)
    path("staff/", views.staff_home, name="staff_home"),
    path("staff/<slug:venue_slug>/kds/", views.kds, name="kds"),
    path(
        "staff/order/<uuid:pk>/status/", views.order_set_status, name="order_set_status"
    ),
    path("staff/order/<uuid:pk>/ticket/", views.order_ticket, name="order_ticket"),
    path(
        "staff/order/<uuid:pk>/print/",
        views.order_print_payload,
        name="order_print_payload",
    ),
]
