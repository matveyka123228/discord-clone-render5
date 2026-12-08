from django.contrib.auth import views as auth_views
from django.urls import path
from chat.views import media_file
from . import views

urlpatterns = [
    path("", views.home, name="home"),
    path(
        "login/",
        auth_views.LoginView.as_view(
            template_name="registration/login.html", redirect_authenticated_user=True
        ),
        name="login",
    ),
    path("dm/", views.dm_home, name="dm_home"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("signup/", views.signup, name="signup"),
    path("friends/", views.friends_view, name="friends"),
    path("friends/request/<int:request_id>/<str:action>/", views.friend_request_action, name="friend_request_action"),
    path("dm/<int:user_id>/", views.dm_view, name="dm"),
    path("dm/<int:user_id>/messages/", views.dm_messages_api, name="dm_messages"),
    path("calls/poll/", views.call_poll, name="call_poll"),
    path("calls/start/<int:user_id>/", views.call_start, name="call_start"),
    path("calls/<int:call_id>/<str:action>/", views.call_action, name="call_action"),
    path("servers/new/", views.create_server, name="create_server"),
    path("servers/join/", views.join_server, name="join_server"),
    path("servers/<int:server_id>/", views.server_detail, name="server"),
    path("servers/<int:server_id>/channels/new/", views.create_channel, name="create_channel"),
    path("servers/<int:server_id>/channels/<int:channel_id>/", views.channel_view, name="channel"),
    path(
        "servers/<int:server_id>/channels/<int:channel_id>/messages/",
        views.messages_api,
        name="messages_api",
    ),
    path("shop/", views.shop, name="shop"),
    path("shop/buy/", views.shop_buy, name="shop_buy"),
    path("payments/stripe/webhook/", views.stripe_webhook, name="stripe_webhook"),
    path("shop/profile/", views.shop_profile, name="shop_profile"),
    path("media/<path:path>", media_file, name="media"),
    
    path("servers/<int:server_id>/voice/roster/", views.voice_roster, name="voice_roster"),
    path("servers/<int:server_id>/channels/<int:channel_id>/voice/sync/", views.voice_sync, name="voice_sync"),
    path("servers/<int:server_id>/channels/<int:channel_id>/voice/send/", views.voice_send, name="voice_send"),
    path("servers/<int:server_id>/channels/<int:channel_id>/voice/leave/", views.voice_leave, name="voice_leave"),
]
