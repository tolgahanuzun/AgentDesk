from django.conf import settings
from django.utils import translation


def workspace_language(get_response):
    """Use the explicit browser preference, independent of Accept-Language."""
    def middleware(request):
        language = request.COOKIES.get(settings.LANGUAGE_COOKIE_NAME)
        if language not in dict(settings.LANGUAGES):
            language = settings.LANGUAGE_CODE
        request.LANGUAGE_CODE = language
        with translation.override(language):
            response = get_response(request)
        response.setdefault("Content-Language", language)
        return response

    return middleware
