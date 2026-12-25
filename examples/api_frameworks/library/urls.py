from django.urls import include, path

from library import adrf_api, modern_rest_api, ninja_api

urlpatterns = [
    path("ninja/", ninja_api.api.urls),
    path("modern/", include((modern_rest_api.router.urls, "modern"))),
    path("adrf/", include(adrf_api)),
]
