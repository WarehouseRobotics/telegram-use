"""Media upload, send, inspect, and download endpoints for the Telegram API.

This module exposes the ``Media`` surface defined in ``docs/api-spec.md``:

- ``POST /media/uploads`` — register a local file path for later sending.
- ``POST /chats/{chat_ref}/media`` — send media to a chat.
- ``GET /chats/{chat_ref}/messages/{message_id}/media`` — inspect a message's
  attached media metadata.
- ``POST /chats/{chat_ref}/messages/{message_id}/media/download`` — download a
  message's media into a project-controlled path.

Like the chat routes, every handler delegates Telegram connectivity, file-path
confinement, and serialization to :class:`~app.telegram.TelegramClientManager`
(supplied through the ``get_manager`` dependency so tests can override it with
a mocked manager) and reuses :mod:`app.normalize` rather than re-implementing
any of it.

Safety contract for this surface: caller-supplied file paths are always
resolved and confined inside the container data directory (``/data``) before
any filesystem access — a path that escapes via an absolute prefix or ``..``
traversal is rejected with a structured file error. Downloaded files are
written under ``/data/downloads`` and are never opened or executed; the
response only reports the path and metadata. Filenames are reduced to a
path-free basename. Send-media performs an externally visible Telegram action,
so the response names the action and returns stable ids for a confirmation
flow.
"""

from __future__ import annotations

from fastapi import APIRouter, Body, Depends, Query

from app.accounts import get_manager
from app.models import (
    DownloadedMedia,
    MediaSummary,
    MediaUploadRef,
    MediaUploadRequest,
    SendMediaRequest,
    SentMedia,
    SuccessEnvelope,
    success,
)
from app.telegram import DEFAULT_ACCOUNT, TelegramClientManager

# Two routers: one for the ``/media`` upload-registration surface, one for the
# chat-scoped media routes. Both are registered in :mod:`app.main`.
router = APIRouter(prefix="/media", tags=["media"])
chat_media_router = APIRouter(prefix="/chats", tags=["media"])


@router.post(
    "/uploads",
    summary="Register a local file for later sending",
    description=(
        "Validates a local file path and returns a reusable upload reference. "
        "The path is resolved and confined inside the API data directory; a "
        "path that escapes it, does not exist, or is not a regular readable "
        "file is rejected with a structured file error. This performs no "
        "Telegram action — it only verifies the file and reports its safe "
        "filename, size, and MIME type."
    ),
    response_model=SuccessEnvelope[MediaUploadRef],
    status_code=201,
)
async def register_upload(
    body: MediaUploadRequest = Body(
        ..., description="The local file path to register."
    ),
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    result = manager.register_upload(body.path)
    return success(result, account=account)


@chat_media_router.post(
    "/{chat_ref}/media",
    summary="Send media to a chat",
    description=(
        "Sends a local file as media to a chat. Identify the file with either "
        "`upload_ref` (from `POST /media/uploads`) or `path`, but not both; "
        "the path is re-confined inside the data directory before sending. "
        "This is an externally visible action: the response names the action "
        "and returns the resolved chat id and the new message id so a "
        "CLI/skill can confirm it. The optional caption is sanitized before "
        "sending. Requires an authenticated session."
    ),
    response_model=SuccessEnvelope[SentMedia],
    status_code=201,
)
async def send_media(
    chat_ref: str,
    body: SendMediaRequest = Body(
        ..., description="The file reference, optional caption, and flags."
    ),
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    result = await manager.send_media(
        chat_ref,
        account,
        upload_ref=body.upload_ref,
        path=body.path,
        caption=body.caption,
        parse_mode=body.parse_mode,
        silent=body.silent,
    )
    return success(result, account=account)


@chat_media_router.get(
    "/{chat_ref}/messages/{message_id}/media",
    summary="Inspect a message's attached media",
    description=(
        "Returns normalized metadata for the media attached to a message: "
        "kind, MIME type, size, and a path-free sanitized filename. A missing "
        "or deleted message yields `telegram_entity_not_found`; a message "
        "that exists but carries no media yields `not_found`. This is a "
        "read-only operation."
    ),
    response_model=SuccessEnvelope[MediaSummary],
)
async def inspect_media(
    chat_ref: str,
    message_id: int,
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    result = await manager.inspect_media(chat_ref, message_id, account)
    return success(
        result["media"],
        account=account,
        meta={
            "chat_id": result["chat_id"],
            "message_id": result["message_id"],
        },
    )


@chat_media_router.post(
    "/{chat_ref}/messages/{message_id}/media/download",
    summary="Download a message's media to a project-controlled path",
    description=(
        "Downloads the media attached to a message into the data directory's "
        "`downloads` folder and returns the resolved path and metadata. An "
        "optional `filename` overrides the destination name and is reduced to "
        "a path-free basename so it cannot redirect the write. A message "
        "without media yields `not_found`. The downloaded file is never "
        "opened or executed. Requires an authenticated session."
    ),
    response_model=SuccessEnvelope[DownloadedMedia],
    status_code=201,
)
async def download_media(
    chat_ref: str,
    message_id: int,
    account: str = Query(
        default=DEFAULT_ACCOUNT, description="Account label to route through."
    ),
    filename: str | None = Query(
        default=None,
        description=(
            "Optional destination filename. Reduced to a path-free basename; "
            "omit to let the download pick the name."
        ),
    ),
    manager: TelegramClientManager = Depends(get_manager),
) -> dict[str, object]:
    result = await manager.download_media(
        chat_ref, message_id, account, filename=filename
    )
    return success(result, account=account)
