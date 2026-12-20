"""Utilitários de compatibilidade Telethon para fóruns, tópicos, hashtags e cache de mídia."""

import asyncio
import inspect
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from telethon import TelegramClient, errors as tel_errors, utils as tel_utils
from telethon.tl import functions as tl_functions, types as tl_types
from telethon.tl.types import MessageEntityHashtag

from app.config import CACHE_DIR, fmt_min_sec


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


def _build_compat_kwargs(cls, **candidates) -> dict:
    """Monta kwargs compatíveis com a assinatura da versão instalada do Telethon."""
    sig = inspect.signature(cls.__init__)
    kw = {}
    for name in sig.parameters:
        if name == "self":
            continue
        if name in candidates and candidates[name] is not None:
            kw[name] = candidates[name]
    return kw


async def tele_create_chat(
    client: TelegramClient,
    title: str,
    kind: str = "forum",
    about: str = "",
):
    """
    Cria um Canal (broadcast), Supergrupo (group) ou Grupo com Tópicos (forum)
    usando CreateChannelRequest e garantindo ativação do modo fórum via ToggleForumRequest.
    """
    clean_title = (title or "").replace("\n", " ").strip()[:128]
    if not clean_title:
        raise ValueError("Informe um nome para o canal ou grupo.")
    clean_about = (about or "").strip()[:255]
    kind = (kind or "forum").strip().lower()
    if kind not in ("forum", "channel", "group"):
        raise ValueError("Tipo inválido. Use 'forum', 'channel' ou 'group'.")

    is_channel = kind == "channel"
    is_forum = kind == "forum"
    is_megagroup = kind in ("forum", "group")

    create_cls = tl_functions.channels.CreateChannelRequest
    create_kw = _build_compat_kwargs(
        create_cls,
        title=clean_title,
        about=clean_about,
        broadcast=is_channel,
        megagroup=is_megagroup,
        forum=is_forum,
    )
    res = await client(create_cls(**create_kw))
    chats = getattr(res, "chats", None) or []
    if not chats:
        raise RuntimeError("O Telegram não retornou o canal/grupo criado.")
    created = chats[0]

    # Se for fórum e ainda não veio com forum=True (versões antigas do Telethon), ativa via ToggleForumRequest
    if is_forum and not bool(getattr(created, "forum", False)):
        toggle_cls = getattr(tl_functions.channels, "ToggleForumRequest", None)
        if toggle_cls is None:
            raise RuntimeError(
                "Sua versão do Telethon não suporta ativar tópicos (ToggleForumRequest). Atualize com: pip install -U telethon"
            )
        input_peer = await client.get_input_entity(created)
        toggle_kw = _build_compat_kwargs(
            toggle_cls,
            channel=input_peer,
            peer=input_peer,
            enabled=True,
            tabs=False,
            sidebar=False,
        )
        await client(toggle_cls(**toggle_kw))
        try:
            created = await client.get_entity(input_peer)
        except Exception:
            setattr(created, "forum", True)

    return created


def parse_telegram_ref(raw: Any) -> Tuple[str, Any]:
    """
    Identifica o tipo de referência informada pelo usuário:
      - ('invite', '<hash>') para links privados t.me/+... ou t.me/joinchat/...
      - ('id', -1001234567890) para IDs numéricos ou links t.me/c/<id>(/<msg>)?
      - ('username', 'nome') para @nome ou t.me/nome(/<msg>)?
      - ('raw', valor) fallback
    """
    if isinstance(raw, int):
        return ("id", raw)
    s = str(raw or "").strip()
    if not s:
        return ("raw", "")
    if re.fullmatch(r"-?\d+", s):
        return ("id", int(s))

    m_inv = re.search(r"(?:t\.me/\+|t\.me/joinchat/|joinchat/)([A-Za-z0-9_-]+)", s)
    if m_inv:
        return ("invite", m_inv.group(1))

    m_priv = re.search(r"t\.me/c/(\d+)(?:/\d+)*", s)
    if m_priv:
        return ("id", int(f"-100{m_priv.group(1)}"))

    m_pub = re.search(r"(?:https?://)?(?:www\.)?t\.me/([A-Za-z][A-Za-z0-9_]{3,})(?:/\d+)*", s)
    if m_pub:
        return ("username", m_pub.group(1))

    if s.startswith("@") and len(s) > 1:
        return ("username", s[1:].strip())

    return ("raw", s)


def describe_entity(ent: Any) -> Dict[str, Any]:
    """Extrai metadados normalizados de Channel, Supergroup, Forum, Chat ou Community."""
    community_cls = getattr(tl_types, "Community", None)
    is_community = bool(community_cls and isinstance(ent, community_cls))
    is_forum = bool(getattr(ent, "forum", False))
    is_megagroup = bool(getattr(ent, "megagroup", False) or getattr(ent, "gigagroup", False))
    is_broadcast = bool(getattr(ent, "broadcast", False))

    if is_community:
        kind = "Comunidade"
    elif is_forum:
        kind = "Fórum"
    elif is_megagroup:
        kind = "Supergrupo"
    elif is_broadcast:
        kind = "Canal"
    else:
        kind = "Grupo"

    try:
        marked_id = tel_utils.get_peer_id(ent)
    except Exception:
        raw_id = getattr(ent, "id", 0)
        marked_id = int(f"-100{raw_id}") if raw_id > 0 else raw_id

    return {
        "id": str(marked_id),
        "title": getattr(ent, "title", None) or str(marked_id),
        "kind": kind,
        "is_community": is_community,
        "is_forum": is_forum,
        "is_megagroup": is_megagroup,
        "is_broadcast": is_broadcast,
        "username": getattr(ent, "username", None) or "",
        "participants": getattr(ent, "participants_count", None),
        "joined": not bool(getattr(ent, "left", False)),
        "can_manage": bool(
            getattr(ent, "creator", False) or getattr(ent, "admin_rights", None)
        ),
    }


async def tele_get_joined_communities(client: TelegramClient) -> List[Any]:
    """Retorna todas as Comunidades (types.Community) em que a conta participa."""
    comm_mod = getattr(tl_functions, "communities", None)
    req_cls = getattr(comm_mod, "GetJoinedCommunitiesRequest", None) if comm_mod else None
    if req_cls is None:
        return []
    try:
        res = await client(req_cls())
        return list(getattr(res, "chats", None) or [])
    except Exception:
        return []


async def tele_get_community_chats(
    client: TelegramClient, community_entity: Any
) -> Tuple[str, List[dict], Dict[str, Any]]:
    """
    Lê os canais e supergrupos vinculados a uma Comunidade (CommunityFull.linked_peers).
    Retorna (about, lista_formatada, mapa_entidades_por_id_marcado).
    """
    input_comm = tel_utils.get_input_channel(community_entity)
    full = await client(tl_functions.channels.GetFullChannelRequest(input_comm))
    full_chat = getattr(full, "full_chat", None)
    about = (getattr(full_chat, "about", "") or "").strip()

    peer_meta: Dict[int, Dict[str, bool]] = {}
    for cp in getattr(full_chat, "linked_peers", None) or []:
        p = getattr(cp, "peer", None)
        if p is None:
            continue
        raw_pid = getattr(p, "channel_id", None) or getattr(p, "chat_id", None)
        if raw_pid is not None:
            peer_meta[int(raw_pid)] = {
                "visible": bool(getattr(cp, "visible", True)),
                "can_view_history": bool(getattr(cp, "can_view_history", True)),
            }

    comm_id = getattr(community_entity, "id", None)
    items: List[dict] = []
    entity_map: Dict[str, Any] = {}

    for ch in getattr(full, "chats", None) or []:
        if getattr(ch, "id", None) == comm_id:
            continue
        community_cls = getattr(tl_types, "Community", None)
        if community_cls and isinstance(ch, community_cls):
            continue
        info = describe_entity(ch)
        meta = peer_meta.get(int(getattr(ch, "id", 0)), {})
        info["visible"] = meta.get("visible", True)
        info["can_view_history"] = meta.get("can_view_history", True)
        items.append(info)
        entity_map[info["id"]] = ch

    items.sort(key=lambda x: (not x["visible"], x["title"].lower()))
    return about, items, entity_map


async def tele_link_peer_to_community(
    client: TelegramClient,
    community_entity: Any,
    target_entity: Any,
    visibility: str = "visible",
) -> None:
    """
    Conecta um canal/supergrupo a uma Comunidade via communities.TogglePeerLinkRequest,
    escolhendo se ficará visível (visible=True) ou oculto (hidden=True).
    """
    comm_mod = getattr(tl_functions, "communities", None)
    req_cls = getattr(comm_mod, "TogglePeerLinkRequest", None) if comm_mod else None
    if req_cls is None:
        raise RuntimeError(
            "Sua versão do Telethon não suporta communities.TogglePeerLinkRequest. "
            "Atualize com: pip install -U telethon"
        )
    comm_input = tel_utils.get_input_channel(community_entity)
    peer_input = tel_utils.get_input_peer(target_entity)
    is_hidden = (visibility or "visible").strip().lower() == "hidden"
    await client(
        req_cls(
            community=comm_input,
            peer=peer_input,
            visible=None if is_hidden else True,
            hidden=True if is_hidden else None,
        )
    )


async def tele_join_channel(client: TelegramClient, entity: Any) -> Any:
    """Entra em um Channel/Supergroup/Forum via JoinChannelRequest e retorna a entidade atualizada."""
    input_ch = tel_utils.get_input_channel(entity)
    res = await client(tl_functions.channels.JoinChannelRequest(input_ch))
    chats = getattr(res, "chats", None) or []
    if chats:
        return chats[0]
    try:
        return await client.get_entity(input_ch)
    except Exception:
        return entity


def extract_sent_msg_ids(res: Any) -> List[int]:
    """Extrai os IDs das mensagens recém-criadas no destino a partir do retorno do Telethon."""
    ids: List[int] = []
    if res is None:
        return ids

    # Retorno direto de send_message / send_file / UpdateShortSentMessage
    direct_id = getattr(res, "id", None)
    if isinstance(direct_id, int) and direct_id > 0:
        ids.append(direct_id)

    # Retorno Updates / UpdatesCombined de ForwardMessagesRequest
    for upd in getattr(res, "updates", None) or []:
        msg = getattr(upd, "message", None)
        if msg is not None and isinstance(getattr(msg, "id", None), int):
            if not getattr(msg, "action", None):
                ids.append(int(msg.id))
                continue
        if isinstance(upd, tl_types.UpdateMessageID) and isinstance(
            getattr(upd, "id", None), int
        ):
            ids.append(int(upd.id))

    return sorted(set(ids))


async def tele_pin_message(
    client: TelegramClient,
    entity: Any,
    msg_id: int,
    notify: bool = False,
) -> Tuple[bool, str]:
    """Fixa uma mensagem no destino (canal, supergrupo ou tópico de fórum) de forma silenciosa."""
    for attempt in range(2):
        try:
            await client.pin_message(entity, int(msg_id), notify=notify)
            return True, ""
        except tel_errors.FloodWaitError as e:
            if attempt == 0:
                await asyncio.sleep(e.seconds + 3)
                continue
            return False, f"FloodWait de {fmt_min_sec(e.seconds)} ao fixar mensagem"
        except Exception as e:
            return False, str(e)
    return False, "Não foi possível fixar a mensagem"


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


async def tele_get_forum_topics(
    client: TelegramClient, entity, page_delay: float = 0.65
) -> List[dict]:
    cls = _get_tl_request_cls("GetForumTopicsRequest")
    input_peer = await client.get_input_entity(entity)
    topics: List[dict] = []
    seen = set()
    off_date = 0
    off_id = 0
    off_topic = 0
    page = 0

    while True:
        if page > 0 and page_delay > 0:
            await asyncio.sleep(page_delay)
        page += 1
        kw = _build_forum_kwargs(
            cls,
            input_peer,
            q="",
            offset_date=off_date,
            offset_id=off_id,
            offset_topic=off_topic,
            limit=100,
        )
        try:
            res = await client(cls(**kw))
        except tel_errors.FloodWaitError as e:
            await asyncio.sleep(e.seconds + 3)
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
