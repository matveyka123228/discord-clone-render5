import secrets
from datetime import timedelta
import os
import uuid
from datetime import timedelta
from django.conf import settings
from django.db import models
from django.utils import timezone


def make_invite_code():
    return secrets.token_urlsafe(6)


class Server(models.Model):
    name = models.CharField("Название", max_length=100)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="owned_servers"
    )
    members = models.ManyToManyField(
        settings.AUTH_USER_MODEL, related_name="servers", blank=True
    )
    invite_code = models.CharField(max_length=16, unique=True, default=make_invite_code)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name

    @property
    def initials(self):
        return "".join(w[0] for w in self.name.split()[:2]).upper() or "?"


VOICE_TIMEOUT = 15  # секунд без «пульса» — участник считается вышедшим


class Channel(models.Model):
    TEXT = "text"
    VOICE = "voice"
    KINDS = [(TEXT, "Текстовый"), (VOICE, "Голосовой")]

    server = models.ForeignKey(Server, on_delete=models.CASCADE, related_name="channels")
    name = models.CharField("Название", max_length=50)
    kind = models.CharField("Тип", max_length=5, choices=KINDS, default=TEXT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]

    def __str__(self):
        return f"{'🔊' if self.kind == self.VOICE else '#'}{self.name} ({self.server})"

    @property
    def active_participants(self):
        limit = timezone.now() - timedelta(seconds=VOICE_TIMEOUT)
        return self.participants.filter(last_seen__gte=limit).select_related("user")


class Message(models.Model):
    channel = models.ForeignKey(Channel, on_delete=models.CASCADE, related_name="messages")
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    content = models.TextField(max_length=2000)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]

    def __str__(self):
        return f"{self.author}: {self.content[:30]}"


class VoiceParticipant(models.Model):
    """Кто сейчас сидит в голосовом канале."""
    channel = models.ForeignKey(Channel, on_delete=models.CASCADE, related_name="participants")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    last_seen = models.DateTimeField(default=timezone.now)
    is_muted = models.BooleanField(default=False)
    is_cam = models.BooleanField(default=False)      # включена камера
    is_screen = models.BooleanField(default=False)   # показывает экран

    class Meta:
        unique_together = ("channel", "user")

    def __str__(self):
        return f"{self.user} в {self.channel}"


class VoiceSignal(models.Model):
    """Служебные сообщения WebRTC (offer / answer / ice) между участниками."""
    channel = models.ForeignKey(Channel, on_delete=models.CASCADE)
    sender = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    kind = models.CharField(max_length=10)
    payload = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)


# ---------- Друзья и личные сообщения ----------
# ---------- Магазин и профиль ----------

def make_friend_code():
    return secrets.token_hex(4).upper()

def _upload_path(folder, instance, filename):
    ext = os.path.splitext(filename)[1].lower()
    return f"{folder}/{instance.user_id}_{uuid.uuid4().hex[:12]}{ext}"


def avatar_path(instance, filename):
    return _upload_path("avatars", instance, filename)


def banner_path(instance, filename):
    return _upload_path("banners", instance, filename)


class FriendProfile(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="friend_profile")
    friend_code = models.CharField(max_length=8, unique=True, default=make_friend_code)
    avatar = models.ImageField(upload_to=avatar_path, blank=True)   # только по подписке
    banner = models.ImageField(upload_to=banner_path, blank=True)   # только по подписке

    def __str__(self):
        return f"{self.user.username} ({self.friend_code})"


class FriendRequest(models.Model):
    sender = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="sent_friend_requests")
    receiver = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="received_friend_requests")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["sender", "receiver"], name="unique_friend_request")
        ]


class Friendship(models.Model):
    user1 = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="friendships_as_user1")
    user2 = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="friendships_as_user2")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user1", "user2"], name="unique_friendship_pair")
        ]


class DirectMessage(models.Model):
    sender = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="direct_messages_sent")
    receiver = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="direct_messages_received")
    content = models.TextField(max_length=2000)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]


# ---------- Звонки в личных сообщениях ----------

CALL_RING_TIMEOUT = 30  # сколько секунд звоним (и играет рингтон), пока не ответили
CALL_LOST_TIMEOUT = 20  # запас на фоновые вкладки и временные задержки сети
CALL_ALONE_TIMEOUT = 180  # сколько секунд можно сидеть в звонке одному (не связано с рингтоном)


class DirectCall(models.Model):
    RINGING, ACTIVE, ENDED = "ringing", "active", "ended"
    STATUSES = [(RINGING, "Звонок"), (ACTIVE, "Разговор"), (ENDED, "Завершён")]

    caller = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="calls_made")
    callee = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="calls_received")
    video = models.BooleanField(default=False)
    status = models.CharField(max_length=8, choices=STATUSES, default=RINGING)
    reason = models.CharField(max_length=12, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    answered_at = models.DateTimeField(null=True, blank=True)
    caller_seen = models.DateTimeField(default=timezone.now)
    callee_seen = models.DateTimeField(default=timezone.now)
    # Кто сейчас «в звонке». Один может выйти, второй остаётся (и может вернуться).
    caller_in = models.BooleanField(default=True)
    callee_in = models.BooleanField(default=False)
    alone_since = models.DateTimeField(null=True, blank=True)  # с какого момента в звонке один человек

    def __str__(self):
        return f"{self.caller} → {self.callee} ({self.status})"


class CallSignal(models.Model):
    """Служебные сообщения WebRTC (offer / answer / ice / state) внутри звонка."""
    call = models.ForeignKey(DirectCall, on_delete=models.CASCADE, related_name="signals")
    sender = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    kind = models.CharField(max_length=10)
    payload = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

# ---------- Магазин: подписка ----------

class Subscription(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="subscription")
    expires_at = models.DateTimeField()

    def __str__(self):
        return f"{self.user.username} до {self.expires_at:%d.%m.%Y}"


def has_premium(user):
    """Есть ли у пользователя действующая подписка."""
    sub = getattr(user, "subscription", None)
    return bool(sub and sub.expires_at > timezone.now())


def activate_subscription(user, days=30):
    """Выдаёт или продлевает подписку. Сюда же обращается обработчик успешной оплаты."""
    now = timezone.now()
    sub, _ = Subscription.objects.get_or_create(user=user, defaults={"expires_at": now})
    sub.expires_at = max(sub.expires_at, now) + timedelta(days=days)  # продление прибавляется к остатку
    sub.save()
    return sub


class Payment(models.Model):
    """Зафиксированная успешная оплата Stripe; session id защищает от дублей webhook."""
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="payments")
    stripe_session_id = models.CharField(max_length=255, unique=True)
    amount_total = models.PositiveIntegerField(default=0)
    currency = models.CharField(max_length=10, default="eur")
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.user.username}: {self.amount_total} {self.currency.upper()}"


class StoredFile(models.Model):
    """Файл, загруженный пользователем (хранится в БД, см. chat/storage.py)."""
    name = models.CharField(max_length=255, unique=True)
    content = models.BinaryField()
    content_type = models.CharField(max_length=100, default="application/octet-stream")
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.name
