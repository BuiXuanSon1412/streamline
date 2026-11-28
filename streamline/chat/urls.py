from django.urls import path

from . import views

urlpatterns = [
    path("channels/<slug:slug>/chat", views.ChatHistoryView.as_view(), name="chat-history"),
]
