from django.urls import path

from . import views

prefix = "channels/<slug:slug>"

urlpatterns = [
    path(f"{prefix}/chat", views.ChatHistoryView.as_view(), name="chat-history"),
    path(
        f"{prefix}/chat/<str:stream_id>",
        views.ChatMessageDeleteView.as_view(),
        name="chat-delete",
    ),
    path(f"{prefix}/mod", views.ModerationStateView.as_view(), name="mod-state"),
    path(f"{prefix}/mod/timeout", views.TimeoutView.as_view(), name="mod-timeout"),
    path(f"{prefix}/mod/ban", views.BanView.as_view(), name="mod-ban"),
    path(f"{prefix}/mod/unban", views.UnbanView.as_view(), name="mod-unban"),
    path(f"{prefix}/mod/moderators", views.ModeratorsView.as_view(), name="mod-moderators"),
    path(
        f"{prefix}/mod/moderators/<str:username>",
        views.ModeratorView.as_view(),
        name="mod-moderator",
    ),
    path(f"{prefix}/mod/terms", views.TermsView.as_view(), name="mod-terms"),
    path(f"{prefix}/mod/terms/<int:term_id>", views.TermView.as_view(), name="mod-term"),
]
