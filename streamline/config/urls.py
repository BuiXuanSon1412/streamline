from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView

from streamline.core import errors, views

api_v1 = [
    path("", include("streamline.accounts.urls")),
    path("", include("streamline.channels.urls")),
    path("", include("streamline.presence.urls")),
    path("", include("streamline.notifications.urls")),
    path("", include("streamline.chat.urls")),
]

urlpatterns = [
    path("healthz", views.healthz, name="healthz"),
    path("readyz", views.readyz, name="readyz"),
    path("api/schema/", SpectacularAPIView.as_view(), name="schema"),
    path("api/docs/", SpectacularSwaggerView.as_view(url_name="schema"), name="docs"),
    path("api/v1/", include(api_v1)),
    path("internal/media/", include("streamline.media.urls")),
]

handler400 = errors.bad_request
handler403 = errors.permission_denied
handler404 = errors.not_found
handler500 = errors.server_error
