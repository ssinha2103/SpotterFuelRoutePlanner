from django.http import HttpRequest, JsonResponse
from django.views.decorators.http import require_safe

from trips.places import suggest_places


@require_safe
def place_suggestions(request: HttpRequest) -> JsonResponse:
    return JsonResponse({"suggestions": suggest_places(request.GET.get("q", ""))})
