"""Contact and direct-chat methods for the manager."""

from __future__ import annotations

from app.errors import ApiError, ErrorCode
from app.normalize import looks_like_user, resolve_entity, sanitize_text, user_to_dict

from .types import DEFAULT_ACCOUNT

# Hard ceiling on how many dialogs ``recent_interactions`` will scan through
# ``iter_dialogs`` while looking for direct (user-peer) chats. The scan also
# stops early once ``limit`` direct chats are found and uses a per-request
# ceiling of ``limit * 10``; this constant caps that even for a large
# ``limit`` so an account with thousands of group dialogs cannot make the
# scan effectively unbounded.
_RECENT_DIALOG_SCAN_CAP = 1000


class ContactMethodsMixin:
    # --- contacts and direct chats -----------------------------------------
    #
    # The contacts surface lists/searches the account's contacts, adds and
    # deletes a contact, blocks/unblocks a user, inspects the direct chat with
    # a contact, and lists recent direct-contact interactions. Every method
    # requires an authenticated session and maps Telethon/transport faults to
    # safe `ApiError`s. The mutations resolve their target through the shared
    # `resolve_entity` helper, sanitize any agent-supplied name before it
    # crosses into the action, and return a dict that names the action and
    # carries the stable user id so a CLI/skill confirmation flow can use it.

    @staticmethod
    def _user_dict_or_404(entity: object) -> dict[str, object]:
        """Serialize an entity as a user, raising a safe 404 when it is not one.

        Contacts endpoints operate on user peers only. A reference that
        resolves to a chat or channel — anything :func:`looks_like_user`
        rejects — is surfaced as ``telegram_entity_not_found`` rather than a
        confusing partial payload, since there is no contact relationship,
        block state, or direct chat for a non-user peer.
        """
        user = user_to_dict(entity) if looks_like_user(entity) else None
        if user is None:
            raise ApiError(
                ErrorCode.telegram_entity_not_found,
                "The requested Telegram user could not be found.",
                status_code=404,
            )
        return user

    async def list_contacts(
        self,
        account: str = DEFAULT_ACCOUNT,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, object]], bool]:
        """List the account's contacts as normalized user dicts.

        Telethon's high-level ``TelegramClient`` has no ``get_contacts``
        helper, so the saved-contact list is fetched through the raw
        ``contacts.GetContacts`` request, built by the injectable
        :func:`_get_contacts_request` factory so the offline test suite can
        substitute a sentinel without importing Telethon. That request returns
        the full contact list in one call (Telegram has no server-side contact
        pagination), so pagination is applied client-side here: the page is
        sliced from the full list and ``has_more`` reflects whether more
        contacts exist beyond it.
        """
        client = await self.require_authorized(account)

        async def _fetch() -> list[object]:
            request = self._get_contacts_request()
            result = await client(request)
            # The real response is a ``contacts.Contacts`` carrying ``.users``;
            # tolerate a bare list so the test double can stay minimal.
            users = getattr(result, "users", result)
            return list(users or [])

        contacts = await self._run_telegram(
            account, "list contacts", _fetch()
        )
        window = contacts[offset : offset + limit + 1]
        has_more = len(window) > limit
        page = window[:limit]
        return [u for u in (user_to_dict(c) for c in page) if u], has_more

    async def search_contacts(
        self,
        query: str,
        account: str = DEFAULT_ACCOUNT,
        *,
        limit: int = 50,
    ) -> list[dict[str, object]]:
        """Search known contacts and users for ``query``.

        Issues Telethon's raw ``contacts.Search`` people-search request,
        which returns users the account already knows (contacts and prior
        correspondents) that match the query. The request object is built by
        the injectable :func:`_search_contacts_request` factory so the offline
        test suite can substitute a sentinel without importing Telethon.
        ``limit`` is passed upstream so Telegram returns a bounded result set
        rather than over-fetching and slicing client-side. Only user peers are
        kept; chats/channels surfaced by the search are dropped so the
        contacts surface stays user-only.
        """
        client = await self.require_authorized(account)

        async def _fetch() -> list[object]:
            request = self._search_contacts_request(query, limit)
            result = await client(request)
            # The real ``contacts.Search`` response is a ``contacts.Found``
            # carrying ``.users``; tolerate a bare list so the offline double
            # can stay minimal.
            users = getattr(result, "users", result)
            return list(users or [])

        found = await self._run_telegram(
            account, "search contacts", _fetch()
        )
        # Telegram already bounds the result by ``limit``; the trailing slice
        # is a defensive cap in case the upstream returns extras.
        serialized = [u for u in (user_to_dict(x) for x in found) if u]
        return serialized[:limit]

    async def add_contact(
        self,
        user_ref: str,
        first_name: str,
        account: str = DEFAULT_ACCOUNT,
        *,
        last_name: str | None = None,
    ) -> dict[str, object]:
        """Add a user to the account's contacts.

        ``user_ref`` is resolved to a user entity; ``first_name`` /
        ``last_name`` are agent-supplied and sanitized as short identity
        fields before they cross into the Telegram action. A non-user
        reference is rejected as ``telegram_entity_not_found``. Returns a
        normalized result naming the action.
        """
        client = await self.require_authorized(account)
        entity = await resolve_entity(client, user_ref)
        existing = self._user_dict_or_404(entity)
        clean_first = sanitize_text(first_name) or ""
        if not clean_first:
            raise ApiError(
                ErrorCode.validation_error,
                "Contact first name is empty after sanitization.",
                status_code=400,
            )
        clean_last = sanitize_text(last_name) or "" if last_name else ""

        async def _add() -> object:
            request = self._contact_request(
                "add",
                entity,
                first_name=clean_first,
                last_name=clean_last,
            )
            return await client(request)

        await self._run_telegram(account, "add contact", _add())
        return {
            "action": "contact_added",
            "user_id": existing.get("id"),
            "user": existing,
        }

    async def delete_contact(
        self, user_ref: str, account: str = DEFAULT_ACCOUNT
    ) -> dict[str, object]:
        """Remove a user from the account's contacts.

        ``user_ref`` is resolved to a user entity; a non-user reference is
        rejected as ``telegram_entity_not_found``. This does not block the
        user or delete any conversation — it only removes the contact entry.
        Returns a normalized result naming the action.
        """
        client = await self.require_authorized(account)
        entity = await resolve_entity(client, user_ref)
        existing = self._user_dict_or_404(entity)

        async def _delete() -> object:
            request = self._contact_request("delete", entity)
            return await client(request)

        await self._run_telegram(account, "delete contact", _delete())
        return {
            "action": "contact_deleted",
            "user_id": existing.get("id"),
            "user": existing,
        }

    async def set_block(
        self,
        user_ref: str,
        block: bool,
        account: str = DEFAULT_ACCOUNT,
    ) -> dict[str, object]:
        """Block or unblock a user.

        ``user_ref`` is resolved to a user entity; a non-user reference is
        rejected as ``telegram_entity_not_found``. ``block`` selects the
        direction. Returns a normalized result naming the action
        (``user_blocked`` / ``user_unblocked``).
        """
        client = await self.require_authorized(account)
        entity = await resolve_entity(client, user_ref)
        existing = self._user_dict_or_404(entity)

        async def _set() -> object:
            request = self._block_request(entity, block)
            return await client(request)

        what = "block user" if block else "unblock user"
        await self._run_telegram(account, what, _set())
        return {
            "action": "user_blocked" if block else "user_unblocked",
            "user_id": existing.get("id"),
            "user": existing,
        }

    async def direct_chat(
        self, user_ref: str, account: str = DEFAULT_ACCOUNT
    ) -> dict[str, object]:
        """Return metadata for the direct chat with a user.

        The one-to-one chat between the account and a user *is* that user
        peer, so this resolves ``user_ref`` to a user entity and returns its
        normalized form. A non-user reference is rejected as
        ``telegram_entity_not_found``. ``is_contact`` reflects whether
        Telethon marked the resolved user as a saved contact.
        """
        client = await self.require_authorized(account)
        entity = await resolve_entity(client, user_ref)
        user = self._user_dict_or_404(entity)
        return {
            "user_id": user.get("id"),
            "chat": user,
            "is_contact": bool(getattr(entity, "contact", False)),
        }

    async def recent_interactions(
        self,
        account: str = DEFAULT_ACCOUNT,
        *,
        limit: int = 50,
    ) -> list[dict[str, object]]:
        """List the account's most recent one-to-one direct-chat interactions.

        Walks the account's dialogs newest-first and keeps only the private
        (user-peer) ones, up to ``limit``. Group, supergroup, and channel
        dialogs are skipped so the result is the recent direct-contact
        conversations only. The async iteration stops as soon as ``limit``
        direct chats have been collected, so the whole dialog list is never
        drained — and ``iter_dialogs`` is also given a bounded ceiling
        (``_RECENT_DIALOG_SCAN_CAP``) so a chat list that is overwhelmingly
        non-private cannot make the scan unbounded either.
        """
        client = await self.require_authorized(account)

        async def _fetch() -> list[dict[str, object]]:
            # Filter while iterating and stop early: do NOT collect every
            # dialog before filtering. The iter_dialogs ceiling is a generous
            # multiple of ``limit`` so a page can still be filled when many
            # dialogs are groups/channels, but caps a pathological scan.
            scan_cap = min(limit * 10, _RECENT_DIALOG_SCAN_CAP)
            interactions: list[dict[str, object]] = []
            async for dialog in client.iter_dialogs(limit=scan_cap):
                entity = getattr(dialog, "entity", dialog)
                # Keep only private (user-peer) dialogs; chats/channels skip.
                if not looks_like_user(entity):
                    continue
                user = user_to_dict(entity)
                if user is None:
                    continue
                interactions.append(user)
                if len(interactions) >= limit:
                    break
            return interactions

        return await self._run_telegram(
            account, "recent interactions", _fetch()
        )
