"""Media upload, send, inspect, and download methods for the manager."""

from __future__ import annotations

import os

from app.errors import ApiError, ErrorCode
from app.normalize import (
    _safe_int,
    confine_to_data_dir,
    file_error,
    guess_mime_type,
    media_to_dict,
    message_to_dict,
    resolve_entity,
    sanitize_filename,
    sanitize_text,
)

from .request_builders import _is_missing_message
from .types import DEFAULT_ACCOUNT


class MediaMethodsMixin:
    # --- media: upload, send, inspect, download ----------------------------
    #
    # The media methods deal with the host filesystem as well as Telegram.
    # Every caller-supplied path is resolved and confined inside the
    # configured data directory by `confine_to_data_dir` before any IO, so a
    # path cannot escape `/data` via an absolute prefix or `..` traversal.
    # Filenames are reduced to a path-free basename with `sanitize_filename`.
    # Filesystem faults raise a structured `file_error`; downloaded files are
    # never opened or executed.

    @property
    def _data_dir(self) -> str:
        """The data directory paths are confined to (``/data`` by default)."""
        return self._settings.data_dir

    def _resolve_upload_path(self, raw_path: object) -> str:
        """Resolve and validate a caller-supplied upload file path.

        The path is confined inside the data directory, then checked to exist
        and to be a regular, readable file. Each failure raises a distinct,
        secret-free :func:`file_error` so the CLI/agent can tell a missing
        file apart from an unreadable or non-regular one. The host path is
        never echoed in the error.
        """
        resolved = confine_to_data_dir(raw_path, self._data_dir)
        if not os.path.exists(resolved):
            raise file_error(
                "The requested file does not exist in the data directory.",
                status_code=404,
            )
        if not os.path.isfile(resolved):
            raise file_error(
                "The requested path is not a regular file."
            )
        if not os.access(resolved, os.R_OK):
            raise file_error(
                "The requested file is not readable by the API process."
            )
        return resolved

    def _file_metadata(self, resolved_path: str) -> dict[str, object]:
        """Return safe metadata for a confined, existing file path.

        ``size`` comes from ``os.stat``; ``filename`` is the path-free
        sanitized basename; ``mime_type`` is guessed from the extension only.
        """
        try:
            size: int | None = os.path.getsize(resolved_path)
        except OSError:
            size = None
        filename = sanitize_filename(os.path.basename(resolved_path))
        return {
            "filename": filename,
            "size": size,
            "mime_type": guess_mime_type(filename),
        }

    def register_upload(self, path: str) -> dict[str, object]:
        """Validate a local file and return a reusable upload reference.

        This performs no Telegram action: it only confines and validates the
        path inside the data directory and returns the file's metadata. The
        ``upload_ref`` is the data-directory-relative path, which a later
        :meth:`send_media` call re-validates before sending — so a stale or
        tampered reference cannot escape the data directory.

        ``upload_ref`` carries no integrity guarantee and is not a capability
        token: it is purely an ergonomic alias for ``path``. A caller could
        forge or alter it, but :meth:`send_media` re-confines it inside the
        data directory exactly like a raw ``path``, so forgery grants no extra
        reach.
        """
        self._require_usable_config()
        resolved = self._resolve_upload_path(path)
        meta = self._file_metadata(resolved)
        # The reference is the relative path inside the data dir; it is
        # re-confined on use, so it never grants access outside `/data`.
        rel = os.path.relpath(resolved, os.path.realpath(self._data_dir))
        return {
            "upload_ref": rel,
            "filename": meta["filename"],
            "size": meta["size"],
            "mime_type": meta["mime_type"],
        }

    async def send_media(
        self,
        chat_ref: str,
        account: str = DEFAULT_ACCOUNT,
        *,
        upload_ref: str | None = None,
        path: str | None = None,
        caption: str | None = None,
        parse_mode: str | None = None,
        silent: bool = False,
    ) -> dict[str, object]:
        """Send a local file as media to a chat.

        Exactly one of ``upload_ref`` (from :meth:`register_upload`) or
        ``path`` identifies the file; both or neither raises a
        ``validation_error``. The chosen path is re-confined and re-validated
        inside the data directory before the send, so an upload reference
        cannot be replayed to read an arbitrary host file. The caption is
        sanitized as free text before it crosses into the outgoing action.
        Returns a normalized result naming the action.
        """
        if (upload_ref is None) == (path is None):
            raise ApiError(
                ErrorCode.validation_error,
                "Provide exactly one of 'upload_ref' or 'path'.",
                status_code=400,
            )
        # Re-validate the file regardless of which reference was supplied: an
        # upload_ref is just a relative path and is re-confined here too.
        resolved = self._resolve_upload_path(
            upload_ref if upload_ref is not None else path
        )
        client = await self.require_authorized(account)
        entity = await resolve_entity(client, chat_ref)
        # Sanitize the agent-supplied caption as free text; an empty caption
        # (or one empty after cleaning) is sent as no caption at all.
        #
        # Deliberate divergence from ``send_message``: that method *rejects* a
        # body that is empty after sanitization, because a message with no body
        # is meaningless. A caption is optional metadata on a media message, so
        # an empty caption is valid — it is silently dropped to ``None`` rather
        # than raising. Do not "fix" this to match ``send_message``.
        clean_caption = (
            sanitize_text(caption, multiline=True) if caption else None
        )

        async def _send() -> object:
            return await client.send_file(
                entity,
                resolved,
                caption=clean_caption,
                parse_mode=parse_mode,
                silent=silent,
            )

        sent = await self._run_telegram(account, "send media", _send())
        message = message_to_dict(sent)
        return {
            "action": "media_sent",
            "chat_id": _safe_int(getattr(entity, "id", None)),
            "message_id": message.get("id") if message is not None else None,
            "message": message,
        }

    async def inspect_media(
        self, chat_ref: str, message_id: int, account: str = DEFAULT_ACCOUNT
    ) -> dict[str, object]:
        """Return the media metadata for a single message.

        Resolves the chat, fetches the message by id, and serializes its media
        through :func:`media_to_dict`. A missing or deleted message yields
        ``telegram_entity_not_found``; a message that exists but carries no
        media yields ``not_found`` so the caller can distinguish the two.
        """
        client = await self.require_authorized(account)
        entity = await resolve_entity(client, chat_ref)

        async def _fetch() -> object:
            return await client.get_messages(entity, ids=message_id)

        message = await self._run_telegram(
            account, "inspect media", _fetch()
        )
        if isinstance(message, list):
            message = message[0] if message else None
        if _is_missing_message(message):
            raise ApiError(
                ErrorCode.telegram_entity_not_found,
                "The requested Telegram message could not be found.",
                status_code=404,
            )
        media = media_to_dict(getattr(message, "media", None))
        if media is None:
            raise ApiError(
                ErrorCode.not_found,
                "The requested message has no attached media.",
                status_code=404,
            )
        return {
            "chat_id": _safe_int(getattr(entity, "id", None)),
            "message_id": message_id,
            "media": media,
        }

    async def download_media(
        self,
        chat_ref: str,
        message_id: int,
        account: str = DEFAULT_ACCOUNT,
        *,
        filename: str | None = None,
    ) -> dict[str, object]:
        """Download a message's media into the data directory's downloads folder.

        The file is written under ``<data_dir>/downloads``; the folder is
        created if missing. An optional ``filename`` overrides the destination
        name and is reduced to a path-free basename so it cannot redirect the
        write elsewhere. A message without media yields ``not_found``. The
        downloaded file is never opened or executed — only its path and
        metadata are returned.
        """
        client = await self.require_authorized(account)
        entity = await resolve_entity(client, chat_ref)

        async def _fetch() -> object:
            return await client.get_messages(entity, ids=message_id)

        message = await self._run_telegram(
            account, "download media (fetch)", _fetch()
        )
        if isinstance(message, list):
            message = message[0] if message else None
        if _is_missing_message(message):
            raise ApiError(
                ErrorCode.telegram_entity_not_found,
                "The requested Telegram message could not be found.",
                status_code=404,
            )
        if getattr(message, "media", None) is None:
            raise ApiError(
                ErrorCode.not_found,
                "The requested message has no attached media.",
                status_code=404,
            )

        # Resolve the downloads directory inside the data dir and create it.
        downloads_dir = confine_to_data_dir("", self._data_dir, subdir="downloads")
        try:
            os.makedirs(downloads_dir, exist_ok=True)
        except OSError:
            raise file_error(
                "The downloads directory could not be created.",
                status_code=500,
            ) from None
        if not os.access(downloads_dir, os.W_OK):
            raise file_error(
                "The downloads directory is not writable by the API process.",
                status_code=500,
            )

        # A caller-supplied filename is reduced to a safe basename and confined
        # to the downloads folder; otherwise Telethon picks the name itself.
        target: str = downloads_dir
        if filename is not None:
            safe_name = sanitize_filename(filename)
            if not safe_name:
                raise file_error(
                    "The requested download filename is not valid."
                )
            target = confine_to_data_dir(
                safe_name, self._data_dir, subdir="downloads"
            )

        async def _download() -> object:
            return await client.download_media(message, target)

        written = await self._run_telegram(
            account, "download media", _download()
        )
        if not written or not isinstance(written, str):
            # Telethon returns the written path on success and ``None`` when a
            # message turned out to have no downloadable media.
            raise file_error(
                "The message media could not be downloaded.",
                status_code=502,
            )
        # The path Telethon returns must still sit inside the data directory.
        final_path = confine_to_data_dir(written, self._data_dir)
        meta = self._file_metadata(final_path)
        media = media_to_dict(getattr(message, "media", None))
        # Prefer the media's declared MIME type over an extension guess.
        mime_type = meta["mime_type"]
        if media is not None and media.get("mime_type"):
            mime_type = media["mime_type"]
        return {
            "action": "media_downloaded",
            "chat_id": _safe_int(getattr(entity, "id", None)),
            "message_id": message_id,
            "path": final_path,
            "filename": meta["filename"],
            "size": meta["size"],
            "mime_type": mime_type,
            "opened": False,
        }
