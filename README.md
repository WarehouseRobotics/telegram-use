# Telegram Client API+CLI+AI-Skill

## What It Can Do

The API server and wrapper provide tools to do the following:

Accounts: list configured accounts and route tool calls by account label.
Chats and groups: list chats, inspect metadata, create groups/channels, join or leave chats, invite users, manage admins, bans, default permissions, slow mode, topics, invite links, common chats, read receipts, and message links.
Messages: send, delete, reply, search, inspect context, manage reactions.
Contacts: list, search, add, delete, block, unblock, inspect direct chats, and find recent contact interactions.
Media: send files, download media, upload files and inspect message media.
Profile and privacy: get your own account info
Folders and drafts: list, create, update, reorder, and delete Telegram folders; save, list, and clear drafts.
All tool results that include Telegram user-controlled content are sanitized and, where practical, returned as structured JSON.

## Requirements

* Python 3.11+
* Telegram API credentials from my.telegram.org/apps
* A Telegram session string or file-based session