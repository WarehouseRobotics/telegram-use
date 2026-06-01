#!/usr/bin/env python3
"""Offline mock of the Telegram API for telegram-cli.sh tests.

This stdlib-only HTTP server imitates the API's response/error envelope
contract closely enough to exercise every CLI code path without Docker,
Telethon, or a live Telegram account. It never performs a real Telegram
action; every route returns a canned envelope.

Routing is intentionally permissive: the CLI test only needs each
resource/action to reach a representative endpoint and get back a
well-formed envelope with the right HTTP status.
"""

import json
import os
import re
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import ThreadingMixIn
from urllib.parse import urlparse, parse_qs


class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
    """A threading HTTP server (stdlib's ThreadingHTTPServer needs 3.7+)."""

    daemon_threads = True


def success(data, meta=None, account="default", status=200):
    body = {"ok": True, "account": account, "data": data, "meta": meta or {}}
    return status, body


def paginated(items, limit=50, offset=0, account="default", status=200):
    body = {
        "ok": True,
        "account": account,
        "data": items,
        "meta": {
            "limit": limit,
            "offset": offset,
            "has_more": False,
            "count": len(items),
        },
    }
    return status, body


def error(code, message, status, details=None):
    body = {
        "ok": False,
        "error": {"code": code, "message": message, "details": details or {}},
    }
    return status, body


# Each entry: (method, compiled-path-regex, handler(match, query, body)).
ROUTES = []


def route(method, pattern):
    compiled = re.compile("^" + pattern + "$")

    def register(fn):
        ROUTES.append((method, compiled, fn))
        return fn

    return register


# --- health / accounts -------------------------------------------------------
@route("GET", r"/health")
def _health(m, q, b):
    return success(
        {
            "status": "ok",
            "credentials_configured": True,
            "session_mode": "file",
            "config_valid": True,
            "config_errors": [],
            "api_version": "0.1.0",
        }
    )


@route("GET", r"/accounts")
def _accounts(m, q, b):
    return paginated(
        [
            {
                "account": "default",
                "session_mode": "file",
                "credentials_configured": True,
                "connected": False,
                "authorized": False,
            }
        ]
    )


@route("GET", r"/accounts/([^/]+)/me")
def _account_me(m, q, b):
    return success(
        {"id": 111, "username": "self", "display_name": "Test Self",
         "is_bot": False, "is_premium": False, "sanitized": True}
    )


@route("POST", r"/accounts/([^/]+)/connect")
def _connect(m, q, b):
    return success({"account": "default", "connected": True,
                    "authorized": False, "session_mode": "file"})


@route("POST", r"/accounts/([^/]+)/disconnect")
def _disconnect(m, q, b):
    return success({"account": "default", "connected": False,
                    "authorized": False, "session_mode": "file"})


# --- chats / groups ----------------------------------------------------------
@route("GET", r"/chats")
def _chats_list(m, q, b):
    return paginated([{"id": -100200, "type": "group", "title": "Demo Group",
                       "sanitized": True}])


@route("POST", r"/chats")
def _chats_create(m, q, b):
    return (201, {"ok": True, "account": "default",
                  "data": {"id": -100999, "action": "chat_created",
                           "title": "New Chat", "sanitized": True}, "meta": {}})


@route("GET", r"/chats/([^/]+)/messages/search")
def _msg_search(m, q, b):
    return paginated([{"message_id": 7, "text": "release plan notes",
                       "reactions": {
                           "counts": [
                               {"type": "emoji", "emoji": "💡", "count": 4}
                           ],
                           "total_count": 4,
                           "sanitized": True,
                       },
                       "sanitized": True}])


@route("GET", r"/chats/([^/]+)/messages/([^/]+)/context")
def _msg_context(m, q, b):
    return success({"target": {"message_id": int(m.group(2)), "text": "t",
                               "reactions": {
                                   "counts": [
                                       {"type": "emoji", "emoji": "👍", "count": 2}
                                   ],
                                   "total_count": 2,
                                   "sanitized": True,
                               },
                               "sanitized": True},
                    "messages": []})


@route("GET", r"/chats/([^/]+)/messages/([^/]+)/link")
def _msg_link(m, q, b):
    return success({"chat_id": -100200, "message_id": int(m.group(2)),
                    "link": None})


@route("GET", r"/chats/([^/]+)/messages/([^/]+)/media")
def _media_inspect(m, q, b):
    return success({"kind": "document", "mime_type": "text/plain",
                    "size": 12, "filename": "note.txt", "sanitized": True})


@route("POST", r"/chats/([^/]+)/messages/([^/]+)/media/download")
def _media_download(m, q, b):
    return (201, {"ok": True, "account": "default",
                  "data": {"action": "media_downloaded",
                           "path": "downloads/note.txt", "opened": False},
                  "meta": {}})


@route("GET", r"/chats/([^/]+)/messages/([^/]+)/reply")
def _noop(m, q, b):
    return error("not_found", "Resource was not found.", 404)


@route("POST", r"/chats/([^/]+)/messages/([^/]+)/reply")
def _msg_reply(m, q, b):
    return (201, {"ok": True, "account": "default",
                  "data": {"message_id": 99, "action": "message_sent",
                           "reply_to_message_id": int(m.group(2)),
                           "sanitized": True}, "meta": {}})


@route("POST", r"/chats/([^/]+)/messages/([^/]+)/reactions")
def _react(m, q, b):
    return success({"action": "reaction_set", "emoji": "thumbsup",
                    "message_id": int(m.group(2))})


@route("DELETE", r"/chats/([^/]+)/messages/([^/]+)/reactions")
def _unreact(m, q, b):
    return success({"action": "reaction_cleared", "emoji": None,
                    "message_id": int(m.group(2))})


@route("GET", r"/chats/([^/]+)/messages/([^/]+)")
def _msg_get(m, q, b):
    return success({"message_id": int(m.group(2)), "text": "hello",
                    "reactions": {
                        "counts": [
                            {"type": "emoji", "emoji": "👍", "count": 2}
                        ],
                        "total_count": 2,
                        "sanitized": True,
                    },
                    "sanitized": True})


@route("DELETE", r"/chats/([^/]+)/messages/([^/]+)")
def _msg_delete(m, q, b):
    return success({"action": "message_deleted", "deleted": True,
                    "message_id": int(m.group(2))})


@route("GET", r"/chats/([^/]+)/messages")
def _msg_list(m, q, b):
    return paginated([{"message_id": 1, "text": "msg one",
                       "reactions": {
                           "counts": [
                               {"type": "emoji", "emoji": "👍", "count": 2}
                           ],
                           "total_count": 2,
                           "sanitized": True,
                       },
                       "sanitized": True}])


@route("POST", r"/chats/([^/]+)/messages")
def _msg_send(m, q, b):
    return (201, {"ok": True, "account": "default",
                  "data": {"message_id": 100, "action": "message_sent",
                           "sanitized": True}, "meta": {}})


@route("POST", r"/chats/([^/]+)/read")
def _read(m, q, b):
    return success({"action": "messages_read", "max_id": 0})


@route("POST", r"/chats/([^/]+)/media")
def _media_send(m, q, b):
    return (201, {"ok": True, "account": "default",
                  "data": {"action": "media_sent", "chat_id": -100200,
                           "message_id": 101}, "meta": {}})


@route("POST", r"/chats/([^/]+)/join")
def _join(m, q, b):
    return success({"action": "chat_joined", "chat_id": -100200})


@route("POST", r"/chats/([^/]+)/leave")
def _leave(m, q, b):
    return success({"action": "chat_left", "chat_id": -100200})


@route("GET", r"/chats/([^/]+)/members")
def _members(m, q, b):
    return paginated([{"user": {"id": 5, "username": "alice"},
                       "role": "member"}])


@route("POST", r"/chats/([^/]+)/invite")
def _invite(m, q, b):
    return success({"action": "members_invited", "invited_user_ids": [5]})


@route("POST", r"/chats/([^/]+)/admins")
def _admins(m, q, b):
    return success({"action": "admin_updated", "user_id": 5})


@route("DELETE", r"/chats/([^/]+)/admins/([^/]+)")
def _admin_remove(m, q, b):
    return success({"action": "admin_removed", "user_id": 5})


@route("POST", r"/chats/([^/]+)/bans")
def _bans(m, q, b):
    return success({"action": "user_banned", "user_id": 5})


@route("DELETE", r"/chats/([^/]+)/bans/([^/]+)")
def _bans_remove(m, q, b):
    return success({"action": "user_unbanned", "user_id": 5})


@route("PATCH", r"/chats/([^/]+)/permissions")
def _perms(m, q, b):
    return success({"action": "permissions_updated", "chat_id": -100200})


@route("PATCH", r"/chats/([^/]+)/slow-mode")
def _slow(m, q, b):
    return success({"action": "slow_mode_updated", "seconds": 30})


@route("GET", r"/chats/([^/]+)/topics")
def _topics_list(m, q, b):
    return paginated([{"id": 2, "title": "General", "sanitized": True}])


@route("POST", r"/chats/([^/]+)/topics")
def _topics_create(m, q, b):
    return (201, {"ok": True, "account": "default",
                  "data": {"action": "topic_created", "id": 3}, "meta": {}})


@route("GET", r"/chats/([^/]+)/invite-links")
def _links_list(m, q, b):
    return paginated([{"link": "t.me/+abc", "sanitized": True}])


@route("POST", r"/chats/([^/]+)/invite-links")
def _links_create(m, q, b):
    return (201, {"ok": True, "account": "default",
                  "data": {"action": "invite_link_created",
                           "link": "t.me/+xyz"}, "meta": {}})


@route("PUT", r"/chats/([^/]+)/draft")
def _draft_save(m, q, b):
    return success({"action": "draft_saved", "chat_id": -100200})


@route("DELETE", r"/chats/([^/]+)/draft")
def _draft_clear(m, q, b):
    return success({"action": "draft_cleared", "chat_id": -100200})


# Deterministic error route (test-only): a chat reference of "__error__"
# always yields a structured error envelope so the CLI test harness can
# exercise the API-error exit code reliably. Registered before the generic
# /chats/{ref} route so it wins the match.
@route("GET", r"/chats/__error__")
def _forced_error(m, q, b):
    return error(
        "telegram_entity_not_found",
        "The requested chat could not be found.",
        404,
    )


@route("GET", r"/chats/([^/]+)")
def _chat_get(m, q, b):
    return success({"id": -100200, "type": "group", "title": "Demo Group",
                    "sanitized": True})


# --- contacts ----------------------------------------------------------------
@route("GET", r"/contacts/search")
def _contacts_search(m, q, b):
    return paginated([{"id": 5, "username": "alice", "sanitized": True}])


@route("GET", r"/contacts/recent-interactions")
def _recent(m, q, b):
    return paginated([{"id": 6, "username": "bob", "sanitized": True}])


@route("GET", r"/contacts/([^/]+)/chat")
def _contact_chat(m, q, b):
    return success({"user_id": 5, "is_contact": True,
                    "chat": {"id": 5, "sanitized": True}})


@route("POST", r"/contacts/([^/]+)/block")
def _block(m, q, b):
    return success({"action": "user_blocked", "user_id": 5})


@route("POST", r"/contacts/([^/]+)/unblock")
def _unblock(m, q, b):
    return success({"action": "user_unblocked", "user_id": 5})


@route("DELETE", r"/contacts/([^/]+)")
def _contact_delete(m, q, b):
    return success({"action": "contact_deleted", "user_id": 5})


@route("GET", r"/contacts")
def _contacts_list(m, q, b):
    return paginated([{"id": 5, "username": "alice", "sanitized": True}])


@route("POST", r"/contacts")
def _contact_add(m, q, b):
    return (201, {"ok": True, "account": "default",
                  "data": {"action": "contact_added", "user_id": 5},
                  "meta": {}})


# --- media uploads -----------------------------------------------------------
@route("POST", r"/media/uploads")
def _upload(m, q, b):
    return (201, {"ok": True, "account": "default",
                  "data": {"upload_ref": "f.txt", "filename": "f.txt",
                           "size": 3, "mime_type": "text/plain"}, "meta": {}})


# --- profile / folders / drafts ---------------------------------------------
@route("GET", r"/me")
def _me(m, q, b):
    return success({"id": 111, "username": "self", "display_name": "Test Self",
                    "bio": "hi", "is_bot": False, "is_premium": False,
                    "sanitized": True})


@route("GET", r"/folders")
def _folders_list(m, q, b):
    return success([{"id": 0, "title": "All chats", "is_default": True,
                     "sanitized": True}])


@route("POST", r"/folders/reorder")
def _folders_reorder(m, q, b):
    return success({"action": "folders_reordered", "order": [0]})


@route("POST", r"/folders")
def _folders_create(m, q, b):
    return (201, {"ok": True, "account": "default",
                  "data": {"action": "folder_created", "id": 4}, "meta": {}})


@route("PATCH", r"/folders/([0-9]+)")
def _folders_update(m, q, b):
    return success({"action": "folder_updated", "id": int(m.group(1))})


@route("DELETE", r"/folders/([0-9]+)")
def _folders_delete(m, q, b):
    return success({"action": "folder_deleted", "id": int(m.group(1))})


@route("GET", r"/drafts")
def _drafts_list(m, q, b):
    return success([{"chat_id": -100200, "text": "draft text",
                     "sanitized": True}])


# --- common chats ------------------------------------------------------------
@route("GET", r"/users/([^/]+)/common-chats")
def _common(m, q, b):
    return paginated([{"id": -100200, "title": "Demo Group",
                       "sanitized": True}])


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # silence access log
        pass

    def _dispatch(self, method):
        required_key = os.environ.get("MOCK_API_KEY", "").strip()
        if required_key and self.headers.get("X-API-Key") != required_key:
            status, payload = error(
                "api_key_required", "A valid X-API-Key header is required.", 401
            )
            self._send(status, payload)
            return

        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        body = None
        if raw:
            try:
                body = json.loads(raw)
            except json.JSONDecodeError:
                status, payload = error(
                    "validation_error", "Request body is not valid JSON.", 422
                )
                self._send(status, payload)
                return

        for rmethod, pattern, fn in ROUTES:
            if rmethod != method:
                continue
            match = pattern.match(path)
            if match:
                status, payload = fn(match, query, body)
                self._send(status, payload)
                return

        status, payload = error("not_found", "Resource was not found.", 404)
        self._send(status, payload)

    def _send(self, status, payload):
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self._dispatch("PUT")

    def do_PATCH(self):
        self._dispatch("PATCH")

    def do_DELETE(self):
        self._dispatch("DELETE")


def main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8199
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    # Signal readiness on stdout so the test harness can wait for it.
    print(f"listening on {port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
