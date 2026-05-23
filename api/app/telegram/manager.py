"""Composed Telegram client manager."""

from __future__ import annotations

from .chat_methods import ChatMethodsMixin
from .contact_methods import ContactMethodsMixin
from .group_methods import GroupMethodsMixin
from .lifecycle import TelegramClientLifecycle
from .media_methods import MediaMethodsMixin
from .profile_methods import ProfileMethodsMixin


class TelegramClientManager(
    ProfileMethodsMixin,
    GroupMethodsMixin,
    MediaMethodsMixin,
    ContactMethodsMixin,
    ChatMethodsMixin,
    TelegramClientLifecycle,
):
    """Reusable, per-account Telethon client lifecycle manager.

    The manager is created once at application startup and shared across
    requests. It does not connect eagerly: clients are built and connected on
    demand, reused across requests, and disconnected on application shutdown.
    """


# A process-wide manager built from the import-time settings. Endpoints depend
# on this via FastAPI's dependency injection so tests can override it.
manager = TelegramClientManager()
