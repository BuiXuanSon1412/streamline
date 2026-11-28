from django.urls import path

from . import views

urlpatterns = [
    path("channels/<slug:slug>/heartbeat", views.HeartbeatView.as_view(), name="heartbeat"),
]
