from django.contrib import admin
from django.http import HttpResponse
from django.urls import include, path
from django.views.generic import TemplateView

from bookings import (
    assistant_views,
    catering_views,
    notifications,
    offering_views,
    payment_views,
    site_views,
)

admin.site.site_header = "Pocus at River admin"
admin.site.site_title = "Pocus at River admin"
admin.site.index_title = "Events, packages, and venue settings"


def healthz(request):
    """Railway's deploy healthcheck: the app is up and can answer."""
    return HttpResponse("ok", content_type="text/plain")


urlpatterns = [
    path("healthz/", healthz, name="healthz"),
    path("notifications/dispatch/", notifications.cron_dispatch, name="notification_dispatch"),
    path("notifications/sms/", notifications.sms_opt_out, name="sms_opt_out"),
    path("walkthroughs/", offering_views.walkthroughs, name="walkthroughs"),
    path("catering/", offering_views.catering, name="catering"),
    path("catering/order/", catering_views.catering_order, name="catering_order"),
    path(
        "catering/order/<uuid:pk>/",
        catering_views.catering_order_detail,
        name="catering_order_detail",
    ),
    path("recent-events/", offering_views.recent_events, name="recent_events"),
    path("pay/<uuid:pk>/", payment_views.pay, name="pay"),
    path("assistant/", assistant_views.ask, name="assistant"),
    path("payments/stripe/webhook/", payment_views.stripe_webhook, name="stripe_webhook"),
    path("", site_views.home, name="home"),
    path("explore/", site_views.home, name="explore"),
    path("weddings/", TemplateView.as_view(template_name="weddings.html"), name="weddings"),
    path("corporate/", TemplateView.as_view(template_name="corporate.html"), name="corporate"),
    path("gallery/", TemplateView.as_view(template_name="gallery.html"), name="gallery"),
    path("venue/", TemplateView.as_view(template_name="venue.html"), name="venue"),
    path("packages/", site_views.packages, name="packages"),
    path("account/", include("accounts.urls")),
    path("book/", include("bookings.urls")),
    path("admin/", admin.site.urls),
]
