"""
The payment page and the Stripe webhook.

/pay/<id>/ is the private link sent to the customer. The id is random and unguessable, so a
guest without an account can open it from their email. It shows only what the payment is for,
the amount and its status; no contact details.
"""

from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods, require_POST

from . import payments
from .models import PaymentRequest
from .views import layout_for


@never_cache
@require_http_methods(["GET", "POST"])
def pay(request: HttpRequest, pk) -> HttpResponse:
    payment = get_object_or_404(
        PaymentRequest.objects.select_related("booking", "catering_order"), pk=pk
    )
    error = ""
    if request.method == "POST":
        try:
            return redirect(payments.start_checkout(payment, request))
        except payments.PaymentError as problem:
            error = str(problem)
    elif request.GET.get("session_id"):
        payments.confirm_return(payment, request.GET["session_id"], request)
        payment.refresh_from_db()
    return render(
        request,
        "bookings/pay.html",
        {
            "payment": payment,
            "online": payments.is_configured(),
            "returned": bool(request.GET.get("session_id")),
            "cancelled": bool(request.GET.get("cancelled")),
            "error": error,
            "layout_template": layout_for(request),
        },
    )


@csrf_exempt  # Stripe cannot send a CSRF token; the signature check below replaces it.
@require_POST
def stripe_webhook(request: HttpRequest) -> HttpResponse:
    if not payments.handle_webhook(request.body, request.headers.get("Stripe-Signature"), request):
        return HttpResponseBadRequest("Invalid signature or payload.")
    return HttpResponse("ok")
