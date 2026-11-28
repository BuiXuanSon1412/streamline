from django.urls import path

from . import views

urlpatterns = [
    path("auth", views.auth, name="media-auth"),
    path("ready", views.ready, name="media-ready"),
    path("not-ready", views.not_ready, name="media-not-ready"),
]
