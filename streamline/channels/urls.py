from django.urls import path

from . import views

urlpatterns = [
    path("channels", views.ChannelCreateView.as_view(), name="channel-create"),
    path("channels/<slug:slug>", views.ChannelDetailView.as_view(), name="channel-detail"),
    path(
        "channels/<slug:slug>/stream-key/rotate",
        views.StreamKeyRotateView.as_view(),
        name="stream-key-rotate",
    ),
    path("channels/<slug:slug>/follow", views.FollowView.as_view(), name="follow"),
    path("streams", views.LiveStreamsView.as_view(), name="streams"),
]
