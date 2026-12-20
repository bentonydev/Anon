"""Utilitários de compatibilidade Telethon para fóruns, tópicos, hashtags e cache de mídia."""

import asyncio
import inspect
import os
import re
from pathlib import Path
from typing import List, Optional

from telethon import TelegramClient, errors as tel_errors
from telethon.tl import functions as tl_functions
from telethon.tl.types import MessageEntityHashtag

from app.config import CACHE_DIR


def _get_tl_request_cls(name: str):
    """Localiza Request de fórum independente da versão do Telethon (messages vs channels)."""
    for mod in (tl_functions.messages, tl_functions.channels):
        cls = getattr(mod, name, None)
        if cls is not None:
            return cls
    raise RuntimeError(
        f"Telethon atual não possui {name}. Atualize com: pip install -U telethon"
    )


def _build_forum_kwargs(cls, peer, **extra) -> dict:
    sig = inspect.signature(cls.__init__)
    params = sig.parameters
    kw = {}
    if "peer" in params:
        kw["peer"] = peer
    elif "channel" in params:
        kw["channel"] = peer
    for k, v in extra.items():
        if k in params and v is not None:
            kw[k] = v
    return kw


def _is_permission_error(err: Exception) -> bool:
    cls_name = type(err).__name__.lower()
    msg = str(err).lower()
    return any(
        k in cls_name or k in msg
        for k in (
            "adminrequired",
            "writeforbidden",
            "banned",
            "chat_admin",
            "not enough rights",
            "forum_not_enabled",
        )
    )


async def tele_get_forum_topics(client: TelegramClient, entity) -> List[dict]:
    cls = _get_tl_request_cls("GetForumTopicsRequest")
    input_peer = await client.get_input_entity(entity)
    topics: List[dict] = []
    seen = set()
    off_date = 0
    off_id = 0
    off_topic = 0

    while True:
        kw = _build_forum_kwargs(
            cls,
            input_peer,
            q="",
            offset_date=off_date,
            offset_id=off_id,
            offset_topic=off_topic,
            limit=100,
        )
        res = await client(cls(**kw))
        if not getattr(res, "topics", None):
            break
        for t in res.topics:
            if not hasattr(t, "title") or not t.title:
                continue
            if t.id in seen:
                continue
            seen.add(t.id)
            raw_icon = getattr(t, "icon_emoji_id", None)
            icon = int(raw_icon) if raw_icon and raw_icon != 0 else None
            topics.append(
                {
                    "id": int(t.id),
                    "title": str(t.title).strip(),
                    "icon_emoji_id": icon,
                    "pinned": bool(getattr(t, "pinned", False)),
                    "closed": bool(getattr(t, "closed", False)),
                }
            )
        if len(res.topics) < 100:
            break
        last = res.topics[-1]
        off_date = getattr(last, "date", 0) or 0
        off_id = last.id
        off_topic = last.id

    if 1 not in seen:
        topics.insert(
            0,
            {
                "id": 1,
                "title": "General",
                "icon_emoji_id": None,
                "pinned": False,
                "closed": False,
            },
        )
    topics.sort(key=lambda x: (0 if x["id"] == 1 else 1, x["id"]))
    return topics


async def tele_create_forum_topic(
    client: TelegramClient,
    entity,
    title: str,
    icon_emoji_id: Optional[int] = None,
    log_cb=None,
) -> int:
    """
    Cria tópico no fórum. Se icon_emoji_id causar DocumentInvalidError (ex:
    'The document file was invalid and can't be used in inline mode') ou
    PremiumAccountRequiredError, remove o ícone e recria imediatamente sem falhar.
    """
    cls = _get_tl_request_cls("CreateForumTopicRequest")
    input_peer = await client.get_input_entity(entity)
    use_icon = bool(icon_emoji_id and int(icon_emoji_id) != 0)
    clean_title = (title or "Tópico").replace("\n", " ").strip()[:128] or "Tópico"

    attempt = 0
    while attempt < 4:
        attempt += 1
        try:
            rid = int.from_bytes(os.urandom(8), "little", signed=False) % (2**31)
            kw = _build_forum_kwargs(
                cls,
                input_peer,
                title=clean_title,
                random_id=rid,
                icon_emoji_id=int(icon_emoji_id) if use_icon else None,
            )
            res = await client(cls(**kw))
            for upd in getattr(res, "updates", []):
                if hasattr(upd, "id") and isinstance(upd.id, int):
                    return upd.id
                msg = getattr(upd, "message", None)
                if msg is not None and hasattr(msg, "id"):
                    return int(msg.id)
            raise RuntimeError("ID do tópico não retornado pelo Telegram")
        except tel_errors.FloodWaitError as e:
            await asyncio.sleep(e.seconds + 3)
            attempt -= 1  # não desperdiça tentativa em FloodWait
        except Exception as e:
            if _is_permission_error(e):
                raise
            # Se falhou com ícone ativo (DocumentInvalidError, Premium, emoji indisponível, etc.),
            # desativa o ícone e tenta imediatamente sem consumir tentativa.
            if use_icon:
                use_icon = False
                attempt -= 1
                if log_cb:
                    await log_cb(
                        f"⚠ Ícone indisponível para '{clean_title}' ({type(e).__name__}) → criando sem ícone...",
                        "warn",
                    )
                continue
            if attempt >= 4:
                raise
            await asyncio.sleep(2)
    raise RuntimeError(f"Falha ao criar tópico '{clean_title}'")


async def tele_edit_forum_topic_icon(
    client: TelegramClient, entity, topic_id: int, icon_emoji_id: int
) -> bool:
    cls = _get_tl_request_cls("EditForumTopicRequest")
    input_peer = await client.get_input_entity(entity)
    for attempt in range(1, 4):
        try:
            kw = _build_forum_kwargs(
                cls,
                input_peer,
                topic_id=int(topic_id),
                icon_emoji_id=int(icon_emoji_id),
            )
            await client(cls(**kw))
            return True
        except tel_errors.FloodWaitError as e:
            await asyncio.sleep(e.seconds + 3)
        except Exception as e:
            cname = type(e).__name__.lower()
            etxt = str(e).lower()
            if any(
                x in cname or x in etxt
                for x in (
                    "document",
                    "inline mode",
                    "premium",
                    "notmodified",
                    "not_modified",
                    "icon",
                )
            ):
                return False
            if attempt == 3:
                return False
            await asyncio.sleep(1.5)
    return False


def strip_hashtags_telethon(message) -> tuple[str, list]:
    texto = message.message or ""
    entities = list(message.entities or [])
    spans = [
        (e.offset, e.offset + e.length)
        for e in entities
        if isinstance(e, MessageEntityHashtag)
    ]
    if not spans:
        return texto, entities

    chars = list(texto)
    delete_mask = [False] * len(chars)
    for start, end in spans:
        for idx in range(start, min(end, len(chars))):
            delete_mask[idx] = True

    new_text = re.sub(
        r"[ \t]{2,}",
        " ",
        "".join(c for i, c in enumerate(chars) if not delete_mask[i]),
    ).strip()
    return new_text, []


def media_cache_path(job_id: str, message) -> Path:
    ext = ""
    if message.file:
        nome = message.file.name or ""
        if "." in nome:
            ext = "." + nome.rsplit(".", 1)[-1].lower()
        elif message.file.mime_type:
            ext = {
                "video/mp4": ".mp4",
                "video/x-matroska": ".mkv",
                "video/webm": ".webm",
                "video/quicktime": ".mov",
                "video/x-msvideo": ".avi",
                "video/x-flv": ".flv",
                "application/pdf": ".pdf",
                "application/epub+zip": ".epub",
                "text/plain": ".txt",
                "audio/mpeg": ".mp3",
                "audio/ogg": ".ogg",
                "audio/wav": ".wav",
                "audio/x-m4a": ".m4a",
                "audio/aac": ".aac",
                "image/jpeg": ".jpg",
                "image/png": ".png",
                "image/webp": ".webp",
                "image/gif": ".gif",
                "application/zip": ".zip",
                "application/x-rar-compressed": ".rar",
                "application/x-7z-compressed": ".7z",
            }.get(message.file.mime_type, "")
    return CACHE_DIR / f"{job_id[:8]}_msg_{message.id}{ext}"
