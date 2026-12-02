import json

from django.http import HttpRequest, JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from . import assistant


@never_cache
@require_POST
def ask(request: HttpRequest) -> JsonResponse:
    """One chat message in, one answer out. CSRF-protected like every other form."""
    try:
        body = json.loads(request.body or b"{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "Something went wrong. Please try again."}, status=400)
    try:
        assistant.check_rate(request.session)
        result = assistant.answer(
            body.get("messages"),
            signed_in=request.user.is_authenticated,
            page=str(body.get("page") or ""),
        )
    except assistant.AssistantError as error:
        return JsonResponse({"error": str(error)}, status=400)
    return JsonResponse(result)
