from django.urls import path, re_path

from .consumers import ChatConsumer, UnknownPath

websocket_urlpatterns = [
    path("ws/chat/<slug:slug>/", ChatConsumer.as_asgi()),
    re_path(r"", UnknownPath.as_asgi()),
]
