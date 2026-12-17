from datetime import timedelta
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.models import User
from django.db.models import Q
from django.contrib.auth.decorators import login_required
from django.http import Http404, JsonResponse, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.csrf import csrf_exempt
from django.db import transaction
import logging
import stripe
from django.utils import timezone
from django.views.decorators.http import require_POST
from .forms import ChannelForm, JoinForm, MessageForm, ServerForm, SignUpForm, ProfileImagesForm
from .models import (
    CALL_ALONE_TIMEOUT, CALL_LOST_TIMEOUT, CALL_RING_TIMEOUT, VOICE_TIMEOUT, CallSignal, Channel, DirectCall,
    DirectMessage, FriendProfile, FriendRequest, Friendship, Message, Server,
    VoiceParticipant, VoiceSignal, Subscription, Payment, StoredFile, activate_subscription, has_premium
)

logger = logging.getLogger(__name__)


def signup(request):
    form = SignUpForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        login(request, user)
        return redirect("home")
    return render(request, "registration/signup.html", {"form": form})


def base_context(request, server=None, channel=None):
    """Общие данные для главной страницы: сервера, каналы, участники, сообщения."""
    profile, _ = FriendProfile.objects.get_or_create(user=request.user)
    ctx = {"servers": request.user.servers.all(), "server": server, "channel": channel,
           "my_profile": profile}
    if server:
        ctx["text_channels"] = server.channels.filter(kind=Channel.TEXT)
        ctx["voice_channels"] = server.channels.filter(kind=Channel.VOICE)
        ctx["members"] = server.members.all()
    if channel and channel.kind == Channel.TEXT:
        last = channel.messages.select_related("author__friend_profile").order_by("-created_at")[:50]
        ctx["chat_messages"] = list(reversed(last))
        ctx["last_id"] = ctx["chat_messages"][-1].id if ctx["chat_messages"] else 0
    return ctx


def get_server(request, server_id):
    return get_object_or_404(Server, id=server_id, members=request.user)


@login_required
def home(request):
    server = request.user.servers.first()
    if server:
        return redirect("server", server_id=server.id)
    return render(request, "chat/main.html", base_context(request))


@login_required
def server_detail(request, server_id):
    server = get_server(request, server_id)
    channel = server.channels.first()
    if channel:
        return redirect("channel", server_id=server.id, channel_id=channel.id)
    return render(request, "chat/main.html", base_context(request, server))


@login_required
def channel_view(request, server_id, channel_id):
    server = get_server(request, server_id)
    channel = get_object_or_404(server.channels, id=channel_id)

    if request.method == "POST" and channel.kind == Channel.TEXT:
        form = MessageForm(request.POST)
        if form.is_valid():
            Message.objects.create(
                channel=channel, author=request.user, content=form.cleaned_data["content"]
            )
        if request.headers.get("x-requested-with") == "XMLHttpRequest":
            return JsonResponse({"ok": form.is_valid()})
        return redirect("channel", server_id=server.id, channel_id=channel.id)

    return render(request, "chat/main.html", base_context(request, server, channel))


@login_required
def messages_api(request, server_id, channel_id):
    """Возвращает новые сообщения (для опроса из JS): ?after=<id последнего сообщения>."""
    server = get_server(request, server_id)
    channel = get_object_or_404(server.channels, id=channel_id)
    after = int(request.GET.get("after", 0) or 0)
    qs = channel.messages.select_related("author__friend_profile").filter(id__gt=after)
    data = [
        {
            "id": m.id,
            "author": m.author.username,
            "content": m.content,
            "time": m.created_at.astimezone().strftime("%d.%m %H:%M"),
            "avatar": avatar_url(m.author),
        }
        for m in qs
    ]
    return JsonResponse({"messages": data})


@login_required
def create_server(request):
    form = ServerForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        server = form.save(commit=False)
        server.owner = request.user
        server.save()
        server.members.add(request.user)
        server.channels.create(name="general")
        return redirect("server", server_id=server.id)
    return render(request, "chat/form.html", {"form": form, "title": "Создать сервер", "button": "Создать"})


@login_required
def join_server(request):
    form = JoinForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        server = Server.objects.filter(invite_code=form.cleaned_data["code"]).first()
        if server:
            server.members.add(request.user)
            return redirect("server", server_id=server.id)
        form.add_error("code", "Сервер с таким кодом не найден")
    return render(request, "chat/form.html", {"form": form, "title": "Войти на сервер", "button": "Присоединиться"})


@login_required
def create_channel(request, server_id):
    server = get_server(request, server_id)
    if server.owner != request.user:
        return redirect("server", server_id=server.id)
    form = ChannelForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        channel = form.save(commit=False)
        channel.server = server
        channel.save()
        return redirect("channel", server_id=server.id, channel_id=channel.id)
    return render(request, "chat/form.html", {"form": form, "title": "Новый канал", "button": "Создать"})


# ---------- Голосовые каналы (WebRTC + сигнализация через HTTP) ----------

def get_voice_channel(request, server_id, channel_id):
    server = get_server(request, server_id)
    return get_object_or_404(server.channels, id=channel_id, kind=Channel.VOICE)


@login_required
def voice_roster(request, server_id):
    """Кто сейчас в голосовых каналах сервера (для списка слева, обновляется без перезагрузки)."""
    server = get_server(request, server_id)
    return JsonResponse({"channels": {
        str(c.id): [
            {"id": p.user_id, "name": p.user.username, "muted": p.is_muted,
             "avatar": (p.user.friend_profile.avatar.url
                        if hasattr(p.user, "friend_profile") and p.user.friend_profile.avatar else "")}
            for p in c.active_participants
        ]
        for c in server.channels.filter(kind=Channel.VOICE)
    }})


@login_required
@require_POST
def voice_sync(request, server_id, channel_id):
    """«Пульс»: отмечает, что я в канале, отдаёт список участников и мои входящие сигналы."""
    channel = get_voice_channel(request, server_id, channel_id)
    if request.POST.get("join"):
        VoiceSignal.objects.filter(channel=channel, recipient=request.user).delete()
    muted_value = request.POST.get("muted")
    defaults = {"last_seen": timezone.now()}
    if muted_value in ("0", "1"):
        defaults["is_muted"] = (muted_value == "1")
    for field, key in (("is_cam", "cam"), ("is_screen", "screen")):
        value = request.POST.get(key)
        if value in ("0", "1"):
            defaults[field] = (value == "1")
    VoiceParticipant.objects.update_or_create(
        channel=channel, user=request.user, defaults=defaults
    )
    stale = timezone.now() - timedelta(seconds=VOICE_TIMEOUT)
    VoiceParticipant.objects.filter(channel=channel, last_seen__lt=stale).delete()

    signals = list(VoiceSignal.objects.filter(channel=channel, recipient=request.user).order_by("id"))
    VoiceSignal.objects.filter(id__in=[s.id for s in signals]).delete()
    return JsonResponse({
        "me": request.user.id,
        "users": [
            {"id": p.user_id, "name": p.user.username, "muted": p.is_muted,
             "cam": p.is_cam, "screen": p.is_screen,
             "avatar": (p.user.friend_profile.avatar.url
                        if hasattr(p.user, "friend_profile") and p.user.friend_profile.avatar else "")}
            for p in channel.active_participants
        ],
        "signals": [{"from": s.sender_id, "type": s.kind, "payload": s.payload} for s in signals],
    })


@login_required
@require_POST
def voice_send(request, server_id, channel_id):
    channel = get_voice_channel(request, server_id, channel_id)
    kind = request.POST.get("type", "")
    if kind not in ("offer", "answer", "ice"):
        return JsonResponse({"ok": False}, status=400)
    to = request.POST.get("to", "")
    if not channel.participants.filter(user_id=to).exists():
        return JsonResponse({"ok": False}, status=404)
    VoiceSignal.objects.create(
        channel=channel, sender=request.user, recipient_id=to,
        kind=kind, payload=request.POST.get("payload", ""),
    )
    return JsonResponse({"ok": True})


@login_required
@require_POST
def voice_leave(request, server_id, channel_id):
    channel = get_voice_channel(request, server_id, channel_id)
    VoiceParticipant.objects.filter(channel=channel, user=request.user).delete()
    VoiceSignal.objects.filter(channel=channel, recipient=request.user).delete()
    return JsonResponse({"ok": True})


# ---------- Друзья и личные сообщения ----------

def ensure_friend_profile(user):
    profile, _ = FriendProfile.objects.get_or_create(user=user)
    return profile


def are_friends(a, b):
    return Friendship.objects.filter(
        Q(user1=a, user2=b) | Q(user1=b, user2=a)
    ).exists()


@login_required
def friends_view(request):
    my_profile = ensure_friend_profile(request.user)
    friends = User.objects.filter(
        Q(friendships_as_user1__user2=request.user) |
        Q(friendships_as_user2__user1=request.user)
    ).distinct().order_by("username")
    incoming = FriendRequest.objects.filter(receiver=request.user).select_related("sender")
    outgoing = FriendRequest.objects.filter(sender=request.user).select_related("receiver")
    error = ""
    if request.method == "POST":
        code = request.POST.get("friend_code", "").strip().upper()
        target_profile = FriendProfile.objects.select_related("user").filter(friend_code=code).first()
        if not target_profile:
            error = "Пользователь с таким кодом не найден."
        elif target_profile.user_id == request.user.id:
            error = "Нельзя добавить самого себя."
        elif are_friends(request.user, target_profile.user):
            error = "Вы уже друзья."
        elif FriendRequest.objects.filter(sender=request.user, receiver=target_profile.user).exists():
            error = "Заявка этому пользователю уже отправлена."
        elif FriendRequest.objects.filter(sender=target_profile.user, receiver=request.user).exists():
            error = "Этот пользователь уже отправил вам заявку — примите её ниже."
        else:
            FriendRequest.objects.get_or_create(sender=request.user, receiver=target_profile.user)
            return redirect("friends")
    return render(request, "chat/friends.html", {
        "profile": my_profile, "friends": friends, "incoming": incoming,
        "outgoing": outgoing, "error": error,
    })


@login_required
@require_POST
def friend_request_action(request, request_id, action):
    fr = get_object_or_404(FriendRequest, id=request_id, receiver=request.user)
    if action == "accept":
        first, second = sorted([fr.sender_id, fr.receiver_id])
        Friendship.objects.get_or_create(user1_id=first, user2_id=second)
    fr.delete()
    return redirect("friends")


def get_friends(user):
    return User.objects.filter(
        Q(friendships_as_user1__user2=user) | Q(friendships_as_user2__user1=user)
    ).distinct().order_by("username")


def dm_messages_qs(user, other):
    return DirectMessage.objects.filter(
        Q(sender=user, receiver=other) | Q(sender=other, receiver=user)
    ).select_related("sender__friend_profile", "receiver")


def avatar_url(user):
    """Ссылка на аватар или пустая строка. Аватар никогда не должен ломать отправку сообщений."""
    try:
        profile = user.friend_profile
        return profile.avatar.url if profile.avatar else ""
    except Exception:
      import logging
      logging.getLogger(__name__).exception("avatar_url failed for %s", user)
      return ""


def dm_json(m):
    return {
        "id": m.id,
        "author": m.sender.username,
        "avatar": avatar_url(m.sender),
        "content": m.content,
        "time": timezone.localtime(m.created_at).strftime("%d.%m %H:%M"),
    }


def get_dm_partner(request, user_id):
    other = get_object_or_404(User, id=user_id)
    if other.id == request.user.id or not are_friends(request.user, other):
        return None
    return other


@login_required
def dm_view(request, user_id):
    other = get_dm_partner(request, user_id)
    if other is None:
        return redirect("friends")
    if request.method == "POST":
        content = request.POST.get("content", "").strip()
        msg = None
        if content:
            msg = DirectMessage.objects.create(sender=request.user, receiver=other, content=content[:2000])
        if request.headers.get("x-requested-with") == "XMLHttpRequest":
            return JsonResponse({"ok": bool(msg), "message": dm_json(msg) if msg else None})
        return redirect("dm", user_id=other.id)
    last = list(dm_messages_qs(request.user, other).order_by("-created_at")[:100])
    last.reverse()
    return render(request, "chat/dm.html", {
        "other": other,
        "dm_messages": last,
        "last_id": last[-1].id if last else 0,
        "friends": get_friends(request.user),
        "servers": request.user.servers.all(),
        "my_profile": ensure_friend_profile(request.user),
        "other_profile": ensure_friend_profile(other),
    })

@login_required
def dm_home(request):
    """Кнопка 💬: открывает последний чат, а если переписок нет, то первого друга."""
    friends = list(get_friends(request.user))
    if not friends:
        return redirect("friends")
    friend_ids = {f.id for f in friends}
    recent = DirectMessage.objects.filter(
        Q(sender=request.user) | Q(receiver=request.user)
    ).order_by("-created_at")[:50]
    for m in recent:
        other_id = m.receiver_id if m.sender_id == request.user.id else m.sender_id
        if other_id in friend_ids:
            return redirect("dm", user_id=other_id)
    return redirect("dm", user_id=friends[0].id)


@login_required
def dm_messages_api(request, user_id):
    other = get_dm_partner(request, user_id)
    if other is None:
        raise Http404
    try:
        after = int(request.GET.get("after", 0))
    except ValueError:
        after = 0
    msgs = dm_messages_qs(request.user, other).filter(id__gt=after).order_by("id")[:100]
    return JsonResponse({"messages": [dm_json(m) for m in msgs]})


# ---------- Звонки в личных сообщениях ----------

def _end_call(call, reason):
    if call.status == DirectCall.ENDED:
        return
    call.status = DirectCall.ENDED
    call.reason = reason
    call.save(update_fields=["status", "reason"])
    call.signals.all().delete()


def _in_call(call, user_id):
    return call.caller_in if user_id == call.caller_id else call.callee_in


def _expire(call):
    """Закрывает звонок по таймаутам. Пока в разговоре есть хотя бы один человек, он не обрывается:
    если собеседник вышел или пропал, оставшийся ждёт его CALL_ALONE_TIMEOUT секунд."""
    if call.status == DirectCall.ENDED:
        return call
    now = timezone.now()
    lost = timedelta(seconds=CALL_LOST_TIMEOUT)
    if call.status == DirectCall.RINGING:
        if now - call.created_at > timedelta(seconds=CALL_RING_TIMEOUT) or now - call.caller_seen > lost:
            _end_call(call, "missed")
        return call

    changed = set()
    if call.caller_in and now - call.caller_seen > lost:
        call.caller_in = False
        changed.add("caller_in")
    if call.callee_in and now - call.callee_seen > lost:
        call.callee_in = False
        changed.add("callee_in")
    if not call.caller_in and not call.callee_in:
        _end_call(call, "lost")  # пропали оба
        return call

    both = call.caller_in and call.callee_in
    if both and call.alone_since is not None:
        call.alone_since = None
        changed.add("alone_since")
    elif not both and call.alone_since is None:
        call.alone_since = now
        changed.add("alone_since")
    if call.alone_since and now - call.alone_since > timedelta(seconds=CALL_ALONE_TIMEOUT):
        _end_call(call, "alone")
        return call
    if changed:
        call.save(update_fields=list(changed))
    return call


def _leave_call(call, user):
    """Пользователь выходит из звонка. Собеседник остаётся, если он ещё в звонке."""
    is_caller = user.id == call.caller_id
    if call.status == DirectCall.RINGING:
        _end_call(call, "cancelled" if is_caller else "declined")
    elif call.status == DirectCall.ACTIVE:
        call.signals.filter(Q(sender=user) | Q(recipient=user)).delete()
        if is_caller:
            call.caller_in = False
        else:
            call.callee_in = False
        if not call.caller_in and not call.callee_in:
            _end_call(call, "hangup")
        else:
            call.alone_since = timezone.now()
            call.save(update_fields=["caller_in", "callee_in", "alone_since"])


def _open_calls(user):
    calls = DirectCall.objects.filter(Q(caller=user) | Q(callee=user)).exclude(status=DirectCall.ENDED)
    return [c for c in map(_expire, calls) if c.status != DirectCall.ENDED]


@login_required
def call_poll(request):
    """Есть ли входящие звонки. Вызывается с любой страницы раз в пару секунд."""
    calls = DirectCall.objects.filter(callee=request.user, status=DirectCall.RINGING).select_related("caller")
    incoming = [c for c in map(_expire, calls) if c.status == DirectCall.RINGING]
    # Звонки, из которых я вышел, а собеседник ещё там: можно вернуться
    rejoin = [
        c for c in _open_calls(request.user)
        if c.status == DirectCall.ACTIVE and not _in_call(c, request.user.id)
    ]
    return JsonResponse({
        "incoming": [
            {"id": c.id, "from_id": c.caller_id, "from_name": c.caller.username, "video": c.video}
            for c in incoming
        ],
        "active": [
            {"id": c.id, "peer_id": c.callee_id if c.caller_id == request.user.id else c.caller_id, "video": c.video}
            for c in rejoin
        ],
    })


@login_required
@require_POST
def call_start(request, user_id):
    other = get_dm_partner(request, user_id)
    if other is None:
        return JsonResponse({"ok": False, "error": "not_friends"}, status=403)
    mine = _open_calls(request.user)
    # Уже есть разговор с этим человеком (я вышел или перезагрузил страницу): просто возвращаемся
    for c in mine:
        if c.status == DirectCall.ACTIVE and other.id in (c.caller_id, c.callee_id):
            now = timezone.now()
            c.signals.filter(recipient=request.user).delete()  # старые служебные сообщения не нужны
            if c.caller_id == request.user.id:
                c.caller_in, c.caller_seen = True, now
            else:
                c.callee_in, c.callee_seen = True, now
            if _in_call(c, other.id):
                c.alone_since = None
            c.save(update_fields=["caller_in", "callee_in", "caller_seen", "callee_seen", "alone_since"])
            return JsonResponse({"ok": True, "id": c.id, "rejoin": True, "video": c.video})
    for c in _open_calls(other):
        if c.status == DirectCall.ACTIVE and _in_call(c, other.id):
            return JsonResponse({"ok": False, "error": "busy"}, status=409)
    for c in mine:
        _leave_call(c, request.user)  # начинаем новый звонок: из остальных выходим
    call = DirectCall.objects.create(
        caller=request.user, callee=other, video=request.POST.get("video") == "1"
    )
    return JsonResponse({"ok": True, "id": call.id})


@login_required
@require_POST
def call_action(request, call_id, action):
    call = get_object_or_404(DirectCall, id=call_id)
    me = request.user
    if me.id not in (call.caller_id, call.callee_id):
        raise Http404
    is_caller = me.id == call.caller_id
    other_id = call.callee_id if is_caller else call.caller_id
    _expire(call)
    now = timezone.now()

    if action == "accept":
        if is_caller or call.status != DirectCall.RINGING:
            return JsonResponse({"ok": False, "error": "gone"}, status=409)
        call.status = DirectCall.ACTIVE
        call.answered_at = now
        call.caller_seen = call.callee_seen = now
        call.caller_in = call.callee_in = True
        call.alone_since = None
        call.save(update_fields=["status", "answered_at", "caller_seen", "callee_seen", "caller_in", "callee_in", "alone_since"])
        return JsonResponse({"ok": True, "video": call.video})

    if action == "end":
        _leave_call(call, me)  # выходит только тот, кто нажал; собеседник остаётся в звонке
        return JsonResponse({"ok": True})

    if action == "sync":
        field = "caller_seen" if is_caller else "callee_seen"
        old_seen = getattr(call, field)
        if call.status != DirectCall.ENDED:
            setattr(call, field, now)
            update = [field]
            # Вкладка «заснула» (сервер счёл её вышедшей), а теперь проснулась — возвращаем в звонок.
            # Если человек вышел сам, его «пульс» свежий, и сюда мы не попадаем.
            if call.status == DirectCall.ACTIVE and not _in_call(call, me.id) and now - old_seen > timedelta(seconds=CALL_LOST_TIMEOUT):
                if is_caller:
                    call.caller_in = True
                else:
                    call.callee_in = True
                update += ["caller_in", "callee_in"]
            call.save(update_fields=update)
        signals = []
        if call.status != DirectCall.ENDED:
            signals = list(call.signals.filter(recipient=me).order_by("id"))
            call.signals.filter(id__in=[s.id for s in signals]).delete()
        peer_in = _in_call(call, other_id)
        alone_left = None
        if call.status == DirectCall.ACTIVE and not peer_in and call.alone_since:
            alone_left = max(0, int(CALL_ALONE_TIMEOUT - (now - call.alone_since).total_seconds()))
        return JsonResponse({
            "status": call.status,
            "reason": call.reason,
            "video": call.video,
            "peer_in": peer_in,
            "alone_left": alone_left,
            "signals": [{"type": s.kind, "payload": s.payload} for s in signals],
        })

    if action == "send":
        kind = request.POST.get("type", "")
        if kind not in ("offer", "answer", "ice", "state") or call.status != DirectCall.ACTIVE:
            return JsonResponse({"ok": False}, status=400)
        CallSignal.objects.create(
            call=call, sender=me, recipient_id=other_id,
            kind=kind, payload=request.POST.get("payload", "")[:20000],
        )
        return JsonResponse({"ok": True})

    raise Http404


# ---------- Магазин ----------

@login_required
def shop(request):
    profile, _ = FriendProfile.objects.get_or_create(user=request.user)
    if request.GET.get("payment") == "success":
        messages.info(request, "Платёж отправлен на проверку. Подписка появится после подтверждения Stripe.")
    elif request.GET.get("payment") == "cancelled":
        messages.info(request, "Оплата отменена. С вашей карты ничего не списано.")
    return render(request, "chat/shop.html", {
        "profile": profile,
        "sub": Subscription.objects.filter(user=request.user).first(),
        "premium": has_premium(request.user),
        "price": settings.SUBSCRIPTION_PRICE,
        "days": settings.SUBSCRIPTION_DAYS,
        "demo": settings.SHOP_DEMO_MODE,
        "payments_ready": bool(settings.STRIPE_SECRET_KEY and settings.STRIPE_WEBHOOK_SECRET),
        "avatar_mb": settings.AVATAR_MAX_MB,
        "banner_mb": settings.BANNER_MAX_MB,
    })


@login_required
@require_POST
def shop_buy(request):
    if settings.SHOP_DEMO_MODE:
        activate_subscription(request.user, settings.SUBSCRIPTION_DAYS)
        messages.success(request, "Тестовая подписка активирована. Деньги не списывались.")
        return redirect("shop")

    if not settings.STRIPE_SECRET_KEY or not settings.STRIPE_WEBHOOK_SECRET:
        messages.error(request, "Оплата ещё не настроена: администратору нужно добавить ключи Stripe.")
        return redirect("shop")

    stripe.api_key = settings.STRIPE_SECRET_KEY
    try:
        checkout = stripe.checkout.Session.create(
            mode="payment",
            payment_method_types=["card"],
            line_items=[{
                "price_data": {
                    "currency": settings.SUBSCRIPTION_CURRENCY,
                    "unit_amount": settings.SUBSCRIPTION_AMOUNT_CENTS,
                    "product_data": {"name": f"Премиум на {settings.SUBSCRIPTION_DAYS} дней"},
                },
                "quantity": 1,
            }],
            client_reference_id=str(request.user.id),
            metadata={"user_id": str(request.user.id), "days": str(settings.SUBSCRIPTION_DAYS)},
            success_url=request.build_absolute_uri(reverse("shop")) + "?payment=success",
            cancel_url=request.build_absolute_uri(reverse("shop")) + "?payment=cancelled",
        )
        return redirect(checkout.url)
    except stripe.StripeError as exc:
        # Раньше причина терялась: теперь она видна в логах Render.
        logger.exception("stripe checkout: could not create session: %s", exc)
        messages.error(request, "Не удалось создать платёж. Попробуйте позже.")
        return redirect("shop")


@csrf_exempt
@require_POST
def stripe_webhook(request):
    """Активирует Premium только после подтверждённого события от Stripe."""
    if not settings.STRIPE_WEBHOOK_SECRET:
        logger.error("stripe webhook: STRIPE_WEBHOOK_SECRET is not set")
        return HttpResponse(status=503)
    signature = request.META.get("HTTP_STRIPE_SIGNATURE", "")
    try:
        event = stripe.Webhook.construct_event(
            request.body, signature, settings.STRIPE_WEBHOOK_SECRET
        )
    except ValueError:
        logger.warning("stripe webhook: bad payload")
        return HttpResponse(status=400)
    except stripe.SignatureVerificationError:
        logger.warning("stripe webhook: signature check failed (wrong STRIPE_WEBHOOK_SECRET?)")
        return HttpResponse(status=400)

    event_type = event["type"]
    logger.info("stripe webhook: received %s", event_type)

    if event_type == "checkout.session.completed":
        checkout = event["data"]["object"]
        payment_status = checkout.get("payment_status")
        mode = checkout.get("mode")
        amount = int(checkout.get("amount_total") or 0)
        currency = (checkout.get("currency") or "").lower()
        metadata = checkout.get("metadata") or {}
        user_id = metadata.get("user_id") or checkout.get("client_reference_id")
        logger.info(
            "stripe webhook: session=%s status=%s mode=%s amount=%s currency=%s user_id=%s",
            checkout.get("id"), payment_status, mode, amount, currency, user_id,
        )

        if payment_status != "paid" or mode != "payment":
            logger.warning("stripe webhook: skipped, payment is not paid or mode is not payment")
            return HttpResponse(status=200)
        if not user_id:
            logger.warning("stripe webhook: skipped, no user_id in session")
            return HttpResponse(status=403)
        if amount != settings.SUBSCRIPTION_AMOUNT_CENTS or currency != settings.SUBSCRIPTION_CURRENCY:
            # Сессию создаёт только наш сервер и подпись события уже проверена,
            # поэтому расхождение (например, местная валюта) не блокирует подписку.
            logger.warning(
                "stripe webhook: amount/currency differ from settings (%s %s vs %s %s)",
                amount, currency, settings.SUBSCRIPTION_AMOUNT_CENTS, settings.SUBSCRIPTION_CURRENCY,
            )

        from django.contrib.auth import get_user_model
        UserModel = get_user_model()
        try:
            days = max(1, min(int(metadata.get("days", settings.SUBSCRIPTION_DAYS)), 365))
            user = UserModel.objects.get(pk=int(user_id))
            with transaction.atomic():
                payment, created = Payment.objects.get_or_create(
                    stripe_session_id=checkout["id"],
                    defaults={
                        "user": user,
                        "amount_total": amount,
                        "currency": currency or settings.SUBSCRIPTION_CURRENCY,
                    },
                )
                if created:
                    sub = activate_subscription(user, days)
                    logger.info("stripe webhook: subscription activated for %s until %s", user.username, sub.expires_at)
                else:
                    logger.info("stripe webhook: session already processed")
        except (TypeError, ValueError, UserModel.DoesNotExist):
            logger.exception("stripe webhook: could not find user %r", user_id)
            return HttpResponse(status=400)

    return HttpResponse(status=200)


@login_required
@require_POST
def shop_profile(request):
    if not has_premium(request.user):
        messages.error(request, "Загружать аватар и баннер можно только с активной подпиской.")
        return redirect("shop")
    profile, _ = FriendProfile.objects.get_or_create(user=request.user)

    remove = request.POST.get("remove")
    if remove in ("avatar", "banner"):
        getattr(profile, remove).delete(save=False)  # удаляет и файл
        profile.save()
        messages.success(request, "Картинка удалена.")
        return redirect("shop")

    form = ProfileImagesForm(request.POST, request.FILES)
    if not form.is_valid():
        for errors in form.errors.values():
            for error in errors:
                messages.error(request, error)
        return redirect("shop")
    changed = False
    for name in ("avatar", "banner"):
        new_file = form.cleaned_data.get(name)
        if new_file:
            getattr(profile, name).delete(save=False)  # старый файл не копим
            setattr(profile, name, new_file)
            changed = True
    if changed:
        profile.save()
        messages.success(request, "Профиль обновлён.")
    else:
        messages.error(request, "Выберите файл.")
    return redirect("shop")


def media_file(request, path):
    """Отдаёт загруженную картинку (аватар/баннер) из базы данных."""
    obj = StoredFile.objects.filter(name=path).first()
    if obj is None:
        logger.warning("media 404: %r; files in db: %s", path,
                       list(StoredFile.objects.values_list("name", flat=True)[:20]))
        raise Http404
    response = HttpResponse(bytes(obj.content), content_type=obj.content_type)
    response["Cache-Control"] = "public, max-age=86400"
    return response
# разные авы
def avatar_url(user):
    profile = getattr(user, "friend_profile", None)
    return profile.avatar.url if profile and profile.avatar else ""
