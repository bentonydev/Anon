"""Motor principal do Thrudheim: Auth, Dialogs, Topics, Fila Sequencial e Batch Forwarding."""

import asyncio
from collections import deque
import gc
import json
import os
import random
import re
import time
import traceback
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException, WebSocket
from telethon import TelegramClient, errors as tel_errors, utils as tel_utils
from telethon.tl import functions as tl_functions, types as tl_types
from telethon.tl.functions.messages import ForwardMessagesRequest
from telethon.tl.types import InputChatUploadedPhoto

from app.config import (
    BASE_DIR,
    CACHE_DIR,
    CONFIG_FILE,
    JOBS_STATE_DIR,
    QUEUE_FILE,
    SPEED_PROFILES,
    WARMUP_CONFIG,
    detect_bg_image,
    fmt_eta,
    fmt_min_sec,
    list_local_sessions,
    load_config,
    load_initial_queue,
    load_json,
    parse_chat_ref,
    save_json,
)
from app.telegram_helpers import (
    describe_entity,
    extract_sent_msg_ids,
    media_cache_path,
    parse_telegram_ref,
    strip_hashtags_telethon,
    tele_create_chat,
    tele_create_forum_topic,
    tele_edit_forum_topic_icon,
    tele_get_community_chats,
    tele_get_forum_topics,
    tele_get_joined_communities,
    tele_join_channel,
    tele_link_peer_to_community,
    tele_pin_message,
)


class ThrudheimEngine:
    def __init__(self):
        self.config: dict = load_config()
        self.queue: List[dict] = load_initial_queue()
        for job in self.queue:
            if job.get("status") == "running":
                job["status"] = "paused"
        self._save_queue()

        self.client: Optional[TelegramClient] = None
        self.authenticated = False
        self.user_info: Optional[dict] = None
        self.pending_phone: Optional[str] = None
        self.pending_hash: Optional[str] = None
        self.dialogs_cache: List[dict] = []
        self.communities_cache: List[dict] = []
        self._entity_cache: Dict[str, Any] = {}
        self._inspect_cache: Dict[str, Tuple[float, dict]] = {}
        self._last_fallback_dialogs_ts: float = 0.0

        self.warming_up: bool = False
        self.warmed_up: bool = False
        self.warmup_task: Optional[asyncio.Task] = None
        self._msg_rate_window: deque = deque()

        self.worker_task: Optional[asyncio.Task] = None
        self.running = False
        self.paused = False
        self.stop_requested = False
        self.cancel_current_job = False
        self.active_job_id: Optional[str] = None
        self.shield_status = "Pronto"
        self.floodwait_until = 0.0

        self.logs: List[dict] = []
        self.ws_clients: set[WebSocket] = set()
        self._auth_lock = asyncio.Lock()
        self._dialogs_lock = asyncio.Lock()

    def _save_queue(self):
        save_json(QUEUE_FILE, self.queue)

    def _job_ckpt_path(self, job_id: str) -> Path:
        return JOBS_STATE_DIR / f"{job_id}_checkpoint.json"

    def _job_map_path(self, job_id: str) -> Path:
        return JOBS_STATE_DIR / f"{job_id}_mapa.json"

    def _job_err_path(self, job_id: str) -> Path:
        return JOBS_STATE_DIR / f"{job_id}_erros.json"

    def _job_index_path(self, job_id: str) -> Path:
        return JOBS_STATE_DIR / f"{job_id}_index.json"

    @staticmethod
    def _jitter(base: float, low: float = 0.85, high: float = 1.25) -> float:
        return max(0.05, round(base * random.uniform(low, high), 2))

    async def broadcast(self, payload: dict):
        dead = []
        txt = json.dumps(payload, ensure_ascii=False)
        for ws in list(self.ws_clients):
            try:
                await ws.send_text(txt)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.ws_clients.discard(ws)

    async def log(self, msg: str, level: str = "info"):
        entry = {
            "ts": datetime.now().strftime("%H:%M:%S"),
            "level": level,
            "msg": msg,
        }
        self.logs.append(entry)
        if len(self.logs) > 400:
            self.logs = self.logs[-400:]
        print(f"[{entry['ts']}] [{level.upper()}] {msg}")
        await self.broadcast({"type": "log", "data": entry})

    async def push_state(self):
        await self.broadcast({"type": "state", "data": self.snapshot()})

    def snapshot(self) -> dict:
        fw_left = max(0, int(self.floodwait_until - time.time()))
        return {
            "authenticated": self.authenticated,
            "user": self.user_info,
            "warming_up": self.warming_up,
            "warmed_up": self.warmed_up,
            "sessions": list_local_sessions(),
            "running": self.running,
            "paused": self.paused,
            "active_job_id": self.active_job_id,
            "shield_status": self.shield_status,
            "floodwait_left": fw_left,
            "queue": self.queue,
            "profiles": SPEED_PROFILES,
            "has_bg": detect_bg_image() is not None,
            "config": {
                "api_id": self.config.get("api_id", ""),
                "api_hash": self.config.get("api_hash", ""),
                "session_name": self.config.get("session_name", "minha_sessao"),
            },
        }

    # ── Autenticação via Web ──────────────────────────────────────────────────

    async def _cancel_warmup(self):
        if self.warmup_task and not self.warmup_task.done():
            self.warmup_task.cancel()
            try:
                await self.warmup_task
            except (asyncio.CancelledError, Exception):
                pass
        self.warmup_task = None
        self.warming_up = False
        self.warmed_up = False

    async def _init_client(self, api_id: int, api_hash: str, session_name: str):
        await self._cancel_warmup()
        if self.client is not None:
            try:
                await self.client.disconnect()
            except Exception:
                pass
        self.client = None
        self.authenticated = False
        self.user_info = None
        self.dialogs_cache = []
        self.communities_cache = []
        self._entity_cache = {}
        self._inspect_cache = {}
        self._last_fallback_dialogs_ts = 0.0
        self._msg_rate_window.clear()
        safe_session = (
            re.sub(r"[^A-Za-z0-9_.-]", "_", session_name.strip()) or "minha_sessao"
        )
        session_path = str(BASE_DIR / safe_session)
        self.client = TelegramClient(session_path, int(api_id), str(api_hash).strip())
        await self.client.connect()

    async def _run_warmup(self):
        """
        Aquecimento suave da sessão logo após o login, antes de qualquer serviço:
        sincroniza estado MTProto, carrega amostra leve de diálogos e comunidades
        com pausas naturais para estabilizar a conta sem gerar picos de requisições.
        """
        if not self.authenticated or not self.client:
            return
        if not WARMUP_CONFIG.get("enabled", True):
            self.warmed_up = True
            self.warming_up = False
            return

        self.warming_up = True
        self.warmed_up = False
        d_min = float(WARMUP_CONFIG.get("step_delay_min", 2.2))
        d_max = float(WARMUP_CONFIG.get("step_delay_max", 3.8))
        preview_limit = int(WARMUP_CONFIG.get("dialogs_preview_limit", 40))
        final_cool = float(WARMUP_CONFIG.get("final_cooldown", 4.0))

        try:
            await self.log(
                "🔥 Iniciando aquecimento da conta antes de liberar os serviços...",
                "info",
            )

            # Etapa 1/4: Sincronização leve de estado MTProto
            self.shield_status = "Aquecendo conta (1/4)..."
            await self.push_state()
            try:
                await self.client(tl_functions.updates.GetStateRequest())
            except tel_errors.FloodWaitError as e:
                await self._handle_floodwait(e.seconds, "Aquecimento (Estado)")
            except Exception:
                pass
            await asyncio.sleep(random.uniform(d_min, d_max))

            # Etapa 2/4: Pré-aquecimento de cache com amostra leve de diálogos
            self.shield_status = "Aquecendo conta (2/4)..."
            await self.push_state()
            warm_count = 0
            community_cls = getattr(tl_types, "Community", None)
            try:
                async for d in self.client.iter_dialogs(limit=preview_limit):
                    ent = d.entity
                    is_comm = bool(
                        getattr(d, "is_community", False)
                        or (community_cls and isinstance(ent, community_cls))
                    )
                    if d.is_channel or d.is_group or is_comm:
                        self._cache_entity(ent)
                        warm_count += 1
            except tel_errors.FloodWaitError as e:
                await self._handle_floodwait(e.seconds, "Aquecimento (Diálogos)")
            except Exception:
                pass
            await asyncio.sleep(random.uniform(d_min, d_max))

            # Etapa 3/4: Leitura leve de comunidades da conta
            self.shield_status = "Aquecendo conta (3/4)..."
            await self.push_state()
            warm_comms = 0
            try:
                for comm in await tele_get_joined_communities(self.client):
                    self._cache_entity(comm)
                    warm_comms += 1
            except tel_errors.FloodWaitError as e:
                await self._handle_floodwait(e.seconds, "Aquecimento (Comunidades)")
            except Exception:
                pass
            await asyncio.sleep(random.uniform(d_min, d_max))

            # Etapa 4/4: Janela de estabilização final antes de liberar serviços
            self.shield_status = "Aquecendo conta (4/4)..."
            await self.push_state()
            await asyncio.sleep(final_cool)

            self.warmed_up = True
            self.warming_up = False
            if not self.running:
                self.shield_status = "Pronto (Conta aquecida)"
            await self.log(
                f"✅ Conta aquecida ({warm_count} chats e {warm_comms} comunidade(s) pré-carregados). Serviços liberados!",
                "ok",
            )
            await self.push_state()
        except asyncio.CancelledError:
            self.warming_up = False
            raise
        except Exception as e:
            self.warming_up = False
            self.warmed_up = True
            if not self.running:
                self.shield_status = "Pronto"
            await self.log(f"Aviso durante aquecimento da conta: {e}", "warn")
            await self.push_state()

    def _start_warmup(self):
        if self.warmup_task and not self.warmup_task.done():
            return
        self.warming_up = True
        self.warmed_up = False
        self.shield_status = "Aquecendo conta..."
        self.warmup_task = asyncio.create_task(self._run_warmup())

    async def _ensure_warmed_up(self, action_label: str = "continuar"):
        """Garante que o aquecimento inicial terminou antes de executar qualquer serviço."""
        self._require_auth()
        if self.warmed_up:
            return
        if self.warmup_task and not self.warmup_task.done():
            await self.log(
                f"⏳ Aguardando aquecimento da conta finalizar antes de {action_label}...",
                "info",
            )
            await self.warmup_task
            return
        if WARMUP_CONFIG.get("enabled", True):
            self._start_warmup()
            if self.warmup_task:
                await self.warmup_task

    async def _finalize_login(self):
        me = await self.client.get_me()
        self.authenticated = True
        self.user_info = {
            "id": me.id,
            "name": f"{me.first_name or ''} {me.last_name or ''}".strip() or str(me.id),
            "username": me.username or "",
            "phone": me.phone or "",
        }
        self.pending_phone = None
        self.pending_hash = None
        await self.log(
            f"🔐 Conectado como {self.user_info['name']} (@{self.user_info['username'] or me.id})",
            "ok",
        )
        self._start_warmup()
        await self.push_state()

    async def check_existing_session(
        self, api_id: int, api_hash: str, session_name: str
    ) -> dict:
        async with self._auth_lock:
            self.config.update(
                {
                    "api_id": int(api_id),
                    "api_hash": str(api_hash).strip(),
                    "session_name": session_name.strip(),
                }
            )
            save_json(CONFIG_FILE, self.config)
            await self._init_client(int(api_id), str(api_hash), session_name)
            if await self.client.is_user_authorized():
                await self._finalize_login()
                return {"status": "authorized", "user": self.user_info}
            return {"status": "login_required"}

    async def send_login_code(
        self, api_id: int, api_hash: str, session_name: str, phone: str
    ) -> dict:
        async with self._auth_lock:
            self.config.update(
                {
                    "api_id": int(api_id),
                    "api_hash": str(api_hash).strip(),
                    "session_name": session_name.strip(),
                }
            )
            save_json(CONFIG_FILE, self.config)
            await self._init_client(int(api_id), str(api_hash), session_name)
            if await self.client.is_user_authorized():
                await self._finalize_login()
                return {"status": "authorized", "user": self.user_info}
            sent = await self.client.send_code_request(phone.strip())
            self.pending_phone = phone.strip()
            self.pending_hash = sent.phone_code_hash
            await self.log(f"📩 Código enviado para {self.pending_phone}.", "info")
            return {"status": "code_sent"}

    async def verify_login_code(self, code: str) -> dict:
        async with self._auth_lock:
            if not self.client or not self.pending_phone or not self.pending_hash:
                raise HTTPException(400, "Envie o número de telefone primeiro.")
            try:
                await self.client.sign_in(
                    phone=self.pending_phone,
                    code=code.strip().replace("-", "").replace(" ", ""),
                    phone_code_hash=self.pending_hash,
                )
                await self._finalize_login()
                return {"status": "authorized", "user": self.user_info}
            except tel_errors.SessionPasswordNeededError:
                return {"status": "2fa_required"}
            except tel_errors.PhoneCodeInvalidError:
                raise HTTPException(400, "Código inválido. Verifique e tente novamente.")
            except tel_errors.PhoneCodeExpiredError:
                raise HTTPException(400, "Código expirado. Solicite um novo código.")

    async def verify_2fa(self, password: str) -> dict:
        async with self._auth_lock:
            if not self.client:
                raise HTTPException(400, "Sessão não iniciada.")
            try:
                await self.client.sign_in(password=password)
                await self._finalize_login()
                return {"status": "authorized", "user": self.user_info}
            except tel_errors.PasswordHashInvalidError:
                raise HTTPException(400, "Senha de verificação em 2 etapas incorreta.")

    async def disconnect_session(self, full_logout: bool = False):
        if self.running:
            raise HTTPException(400, "Pare a fila em andamento antes de sair da conta.")
        async with self._auth_lock:
            await self._cancel_warmup()
            if self.client:
                try:
                    if full_logout and self.authenticated:
                        await self.client.log_out()
                    else:
                        await self.client.disconnect()
                except Exception:
                    pass
            self.client = None
            self.authenticated = False
            self.user_info = None
            self.dialogs_cache = []
            self.communities_cache = []
            self._entity_cache = {}
            self._inspect_cache = {}
            self._last_fallback_dialogs_ts = 0.0
            self._msg_rate_window.clear()
            self.shield_status = "Pronto"
            await self.push_state()

    def _require_auth(self):
        if not self.authenticated or not self.client:
            raise HTTPException(401, "Faça login na sua conta Telegram primeiro.")

    def _cache_entity(self, ent: Any) -> dict:
        info = describe_entity(ent)
        self._entity_cache[info["id"]] = ent
        return info

    def _upsert_dialog_cache(self, info: dict) -> None:
        self.dialogs_cache = [
            info,
            *[d for d in self.dialogs_cache if d["id"] != info["id"]],
        ]
        if info.get("is_community"):
            self.communities_cache = [
                info,
                *[c for c in self.communities_cache if c["id"] != info["id"]],
            ]

    # ── Canais, Grupos, Comunidades e Tópicos ─────────────────────────────────

    async def _ensure_joined(self, ent: Any, role: str = "canal") -> Tuple[Any, bool]:
        """Garante que a conta entrou no canal/supergrupo se ainda não for membro."""
        if not isinstance(ent, tl_types.Channel):
            return ent, False
        if not bool(getattr(ent, "left", False)):
            return ent, False

        title = getattr(ent, "title", str(getattr(ent, "id", "")))
        try:
            joined_ent = await tele_join_channel(self.client, ent)
            info = self._cache_entity(joined_ent)
            self._upsert_dialog_cache(info)
            await self.log(
                f"✅ Conta entrou automaticamente em '{info['title']}' ({role}).", "ok"
            )
            return joined_ent, True
        except tel_errors.UserAlreadyParticipantError:
            return ent, False
        except tel_errors.InviteRequestSentError:
            raise RuntimeError(
                f"Pedido de entrada enviado para '{title}' ({role}). Aguarde aprovação de um admin."
            )
        except tel_errors.FloodWaitError as e:
            raise RuntimeError(
                f"FloodWait de {fmt_min_sec(e.seconds)} ao tentar entrar em '{title}'."
            )
        except Exception as e:
            await self.log(
                f"Aviso ao tentar entrar em '{title}' ({role}): {e}", "warn"
            )
            return ent, False

    async def resolve_entity(
        self, ref_raw: Any, role: str = "canal", auto_join: bool = True
    ):
        self._require_auth()
        kind, val = parse_telegram_ref(ref_raw)
        ent = None

        # 1) Cache em memória (inclui canais/supergrupos descobertos dentro de Comunidades)
        if kind == "id":
            cached = self._entity_cache.get(str(val))
            if cached is not None:
                ent = cached

        # 2) Link de convite privado (t.me/+... / joinchat/...)
        if ent is None and kind == "invite":
            inv_hash = val
            try:
                inv = await self.client(
                    tl_functions.messages.CheckChatInviteRequest(inv_hash)
                )
                if getattr(inv, "chat", None) is not None and isinstance(
                    inv, tl_types.ChatInviteAlready
                ):
                    ent = inv.chat
            except Exception:
                pass

            if ent is None and auto_join:
                try:
                    updates = await self.client(
                        tl_functions.messages.ImportChatInviteRequest(inv_hash)
                    )
                    if getattr(updates, "chats", None):
                        ent = updates.chats[0]
                        info = self._cache_entity(ent)
                        self._upsert_dialog_cache(info)
                        await self.log(
                            f"✅ Conta entrou via convite em '{info['title']}' ({role}).",
                            "ok",
                        )
                except tel_errors.UserAlreadyParticipantError:
                    try:
                        inv = await self.client(
                            tl_functions.messages.CheckChatInviteRequest(inv_hash)
                        )
                        if getattr(inv, "chat", None) is not None:
                            ent = inv.chat
                    except Exception:
                        pass
                except tel_errors.InviteRequestSentError:
                    raise RuntimeError(
                        f"Pedido de entrada enviado no {role}. Aguarde aprovação."
                    )
                except Exception as e:
                    await self.log(f"Aviso ao ingressar em {role}: {e}", "warn")

        # 3) Resolução direta por ID, @username ou link público
        if ent is None:
            lookup = val if kind in ("id", "username") else parse_chat_ref(ref_raw)
            try:
                ent = await self.client.get_entity(lookup)
            except Exception:
                now = time.time()
                if now - self._last_fallback_dialogs_ts >= 60.0:
                    self._last_fallback_dialogs_ts = now
                    await self.client.get_dialogs(limit=500)
                ent = await self.client.get_entity(lookup)

        # 4) Se for canal/supergrupo em que a conta ainda não entrou, entra automaticamente
        if auto_join:
            ent, _ = await self._ensure_joined(ent, role=role)

        self._cache_entity(ent)
        return ent

    async def fetch_dialogs(self, force: bool = False) -> List[dict]:
        await self._ensure_warmed_up("carregar os canais")
        async with self._dialogs_lock:
            if self.dialogs_cache and not force:
                return self.dialogs_cache

            items_by_id: Dict[str, dict] = {}
            communities_by_id: Dict[str, dict] = {}
            community_cls = getattr(tl_types, "Community", None)
            seen_count = 0

            async for d in self.client.iter_dialogs(limit=800):
                seen_count += 1
                ent = d.entity
                is_comm = bool(
                    getattr(d, "is_community", False)
                    or (community_cls and isinstance(ent, community_cls))
                )
                if d.is_channel or d.is_group or is_comm:
                    info = self._cache_entity(ent)
                    items_by_id[info["id"]] = info
                    if info["is_community"]:
                        communities_by_id[info["id"]] = info
                if seen_count % 100 == 0:
                    await asyncio.sleep(0.35)

            await asyncio.sleep(0.4)
            # Garante leitura completa de todas as Comunidades em que a conta participa
            for comm in await tele_get_joined_communities(self.client):
                info = self._cache_entity(comm)
                items_by_id[info["id"]] = info
                communities_by_id[info["id"]] = info

            items = list(items_by_id.values())
            communities = sorted(
                communities_by_id.values(), key=lambda x: x["title"].lower()
            )
            self.dialogs_cache = items
            self.communities_cache = communities
            await self.log(
                f"📡 {len(items)} chats carregados ({len(communities)} comunidade(s)).",
                "ok",
            )
            return items

    async def inspect_chat(
        self, ref_raw: str, auto_join: bool = True, force: bool = False
    ) -> dict:
        await self._ensure_warmed_up("inspecionar o chat")
        kind, val = parse_telegram_ref(ref_raw)
        cache_key = f"{kind}:{val}"
        if not force:
            cached_entry = self._inspect_cache.get(cache_key)
            if cached_entry and (time.time() - cached_entry[0]) < 60.0:
                cached_data = cached_entry[1]
                if cached_data.get("joined", True) or not auto_join:
                    return cached_data

        ent = await self.resolve_entity(ref_raw, "chat", auto_join=auto_join)
        info = self._cache_entity(ent)

        # Se for uma Comunidade, lê todos os canais e supergrupos vinculados a ela
        if info["is_community"]:
            about = ""
            community_chats: List[dict] = []
            try:
                about, community_chats, entity_map = await tele_get_community_chats(
                    self.client, ent
                )
                self._entity_cache.update(entity_map)
                await self.log(
                    f"Comunidade '{info['title']}': {len(community_chats)} canal(is)/supergrupo(s) encontrado(s).",
                    "ok",
                )
            except Exception as e:
                await self.log(
                    f"Aviso ao ler canais da comunidade '{info['title']}': {e}", "warn"
                )
            result = {
                **info,
                "about": about,
                "topics": [],
                "community_chats": community_chats,
                "linked_chat": None,
            }
            self._inspect_cache[cache_key] = (time.time(), result)
            self._inspect_cache[f"id:{info['id']}"] = (time.time(), result)
            return result

        topics = []
        if info["is_forum"]:
            try:
                topics = await tele_get_forum_topics(self.client, ent)
            except Exception as e:
                await self.log(
                    f"Aviso ao buscar tópicos de '{info['title']}': {e}",
                    "warn",
                )

        # Verifica se há grupo de discussão / supergrupo vinculado (linked_chat_id)
        linked_chat = None
        if isinstance(ent, tl_types.Channel):
            try:
                full = await self.client(
                    tl_functions.channels.GetFullChannelRequest(
                        tel_utils.get_input_channel(ent)
                    )
                )
                linked_id = getattr(full.full_chat, "linked_chat_id", None)
                if linked_id:
                    for ch in getattr(full, "chats", None) or []:
                        if getattr(ch, "id", None) == linked_id:
                            linked_chat = self._cache_entity(ch)
                            break
            except Exception:
                pass

        result = {
            **info,
            "topics": topics,
            "community_chats": [],
            "linked_chat": linked_chat,
        }
        self._inspect_cache[cache_key] = (time.time(), result)
        self._inspect_cache[f"id:{info['id']}"] = (time.time(), result)
        return result

    async def join_chat(self, ref_raw: str) -> dict:
        return await self.inspect_chat(ref_raw, auto_join=True, force=True)

    async def link_chat_to_community(
        self, community_id: str, target_id: str, visibility: str = "visible"
    ) -> dict:
        await self._ensure_warmed_up("conectar à comunidade")
        vis = (
            "hidden"
            if str(visibility or "").strip().lower() == "hidden"
            else "visible"
        )
        vis_label = "Oculto" if vis == "hidden" else "Visível"
        comm_ent = await self.resolve_entity(
            community_id, "comunidade", auto_join=False
        )
        target_ent = await self.resolve_entity(
            target_id, "destino", auto_join=False
        )
        try:
            await tele_link_peer_to_community(
                self.client, comm_ent, target_ent, visibility=vis
            )
        except tel_errors.FloodWaitError as e:
            raise HTTPException(
                429,
                f"Telegram solicitou pausa de {fmt_min_sec(e.seconds)} antes de conectar à comunidade.",
            )
        comm_info = describe_entity(comm_ent)
        target_info = describe_entity(target_ent)
        await self.log(
            f"🔗 '{target_info['title']}' conectado à comunidade '{comm_info['title']}' ({vis_label}).",
            "ok",
        )
        return {
            "ok": True,
            "community": {"id": comm_info["id"], "title": comm_info["title"]},
            "target": {"id": target_info["id"], "title": target_info["title"]},
            "visibility": vis,
        }

    async def create_destination_chat(
        self,
        title: str,
        kind: str = "forum",
        about: str = "",
        community_id: Optional[str] = None,
        community_visibility: str = "visible",
    ) -> dict:
        await self._ensure_warmed_up("criar canal/grupo no destino")
        try:
            ent = await tele_create_chat(
                self.client, title=title, kind=kind, about=about
            )
        except tel_errors.FloodWaitError as e:
            raise HTTPException(
                429,
                f"Telegram solicitou pausa de {fmt_min_sec(e.seconds)} antes de criar outro canal/grupo.",
            )
        except ValueError as e:
            raise HTTPException(400, str(e))

        info = self._cache_entity(ent)
        if kind == "forum":
            info["is_forum"] = True
            info["kind"] = "Fórum"
        elif kind == "channel":
            info["is_broadcast"] = True
            info["kind"] = "Canal"
        elif kind == "group":
            info["is_megagroup"] = True
            info["kind"] = "Supergrupo"
        info["participants"] = 1

        topics = []
        if info["is_forum"]:
            try:
                topics = await tele_get_forum_topics(self.client, ent)
            except Exception:
                topics = [
                    {
                        "id": 1,
                        "title": "General",
                        "icon_emoji_id": None,
                        "pinned": False,
                        "closed": False,
                    }
                ]

        self._upsert_dialog_cache(info)
        await self.log(
            f"{info['kind']} criado no destino: '{info['title']}' (id={info['id']})",
            "ok",
        )

        # Conexão automática opcional a uma Comunidade (visível ou oculto)
        linked_community = None
        community_warning = ""
        if community_id and str(community_id).strip():
            vis = (
                "hidden"
                if str(community_visibility or "").strip().lower() == "hidden"
                else "visible"
            )
            vis_label = "Oculto" if vis == "hidden" else "Visível"
            try:
                comm_ent = await self.resolve_entity(
                    community_id, "comunidade", auto_join=False
                )
                await tele_link_peer_to_community(
                    self.client, comm_ent, ent, visibility=vis
                )
                comm_info = describe_entity(comm_ent)
                linked_community = {
                    "id": comm_info["id"],
                    "title": comm_info["title"],
                    "visibility": vis,
                }
                await self.log(
                    f"🔗 '{info['title']}' conectado à comunidade '{comm_info['title']}' ({vis_label}).",
                    "ok",
                )
            except Exception as e_link:
                community_warning = (
                    f"Canal/grupo criado, mas falhou ao conectar na comunidade: {e_link}"
                )
                await self.log(f"⚠ {community_warning}", "warn")

        return {
            **info,
            "topics": topics,
            "community_chats": [],
            "linked_chat": None,
            "linked_community": linked_community,
            "community_warning": community_warning,
        }

    # ── Gestão da Fila ────────────────────────────────────────────────────────

    def create_job(self, payload: dict) -> dict:
        job_id = uuid.uuid4().hex[:10]
        origin = str(payload.get("origin", "")).strip()
        destination = str(payload.get("destination", "")).strip()
        origin_title = str(payload.get("origin_title", "")).strip() or origin
        dest_title = str(payload.get("destination_title", "")).strip() or destination
        name = str(payload.get("name", "")).strip() or f"{origin_title} → {dest_title}"

        sel_topics = payload.get("selected_origin_topics")
        sel_topics = [int(x) for x in sel_topics] if sel_topics else []

        dest_mode = payload.get("dest_mode", "mirror")
        dest_single_target = payload.get("dest_single_target")
        custom_topic_map = payload.get("custom_topic_map") or {}

        orig_summary = (
            f"{len(sel_topics)} tópico(s)" if sel_topics else "Todos os tópicos"
        )
        if dest_mode == "single":
            if isinstance(dest_single_target, str) and dest_single_target.startswith(
                "new::"
            ):
                dest_summary = f"Novo tópico '{dest_single_target[5:]}'"
            elif dest_single_target:
                dest_summary = f"Tópico destino #{dest_single_target}"
            else:
                dest_summary = "Feed / General"
        elif dest_mode == "custom":
            dest_summary = "Mapeamento personalizado"
        else:
            dest_summary = "Espelhar tópicos"

        community_note = str(payload.get("community_note", "")).strip()
        pin_first = bool(payload.get("pin_first_message", False))
        route_summary = f"{orig_summary} → {dest_summary}"
        if community_note:
            route_summary += f" • {community_note}"
        if pin_first:
            route_summary += " • 📌 Fixar 1ª msg"

        job = {
            "id": job_id,
            "name": name,
            "origin": origin,
            "origin_title": origin_title,
            "destination": destination,
            "destination_title": dest_title,
            "selected_origin_topics": sel_topics,
            "dest_mode": dest_mode,
            "dest_single_target": dest_single_target,
            "custom_topic_map": custom_topic_map,
            "route_summary": route_summary,
            "speed_profile": payload.get("speed_profile", "turbo_seguro"),
            "copy_profile": bool(payload.get("copy_profile", False)),
            "copy_icons": bool(payload.get("copy_icons", True)),
            "clean_hashtags": bool(payload.get("clean_hashtags", False)),
            "drop_author": bool(payload.get("drop_author", True)),
            "only_media": bool(payload.get("only_media", False)),
            "pin_first_message": pin_first,
            "status": "queued",
            "restricted_mode": False,
            "last_error": "",
            "created_at": datetime.now().strftime("%d/%m %H:%M"),
            "started_at": "",
            "finished_at": "",
            "progress": {
                "done": 0,
                "total": 0,
                "copied": 0,
                "fallback": 0,
                "skipped": 0,
                "errors": 0,
                "speed_mpm": 0.0,
                "eta": "--",
                "current_topic": "Na fila",
                "topics_done": 0,
                "topics_total": 0,
            },
        }
        self.queue.append(job)
        self._save_queue()
        return job

    def get_job(self, job_id: str) -> Optional[dict]:
        return next((j for j in self.queue if j["id"] == job_id), None)

    async def start_queue(self):
        self._require_auth()
        if self.running:
            if self.paused:
                self.paused = False
                self.shield_status = "Ativo"
                await self.log("▶ Fila retomada.", "ok")
                await self.push_state()
            return
        self.running = True
        self.paused = False
        self.stop_requested = False
        self.cancel_current_job = False
        self.shield_status = "Ativo"
        self.worker_task = asyncio.create_task(self._worker_loop())
        await self.log("🚀 Motor de fila iniciado!", "ok")
        await self.push_state()

    async def toggle_pause(self):
        if not self.running:
            return
        self.paused = not self.paused
        self.shield_status = "Pausado" if self.paused else "Ativo"
        await self.log(
            "⏸ Execução pausada." if self.paused else "▶ Execução retomada.",
            "warn" if self.paused else "ok",
        )
        await self.push_state()

    async def stop_queue(self):
        self.stop_requested = True
        self.paused = False
        self.shield_status = "Parando..."
        await self.log("⏹ Parada solicitada após o lote atual...", "warn")
        await self.push_state()

    async def _sleep_interruptible(self, seconds: float, reason: str = "") -> bool:
        end = time.time() + seconds
        while time.time() < end:
            if self.stop_requested or self.cancel_current_job:
                return False
            rem = end - time.time()
            if reason and rem >= 1:
                self.shield_status = f"{reason} ({fmt_min_sec(rem)})"
                await self.push_state()
            await asyncio.sleep(min(1.0, max(0.05, rem)))
        return not (self.stop_requested or self.cancel_current_job)

    async def _wait_if_paused(self) -> bool:
        while self.paused and not self.stop_requested and not self.cancel_current_job:
            await asyncio.sleep(0.35)
        return not (self.stop_requested or self.cancel_current_job)

    async def _handle_floodwait(self, seconds: int, context: str = ""):
        wait_s = int(seconds) + 4
        wait_txt = fmt_min_sec(wait_s)
        self.floodwait_until = time.time() + wait_s
        self.shield_status = f"Escudo FloodWait ({wait_txt})"
        await self.log(
            f"🛡 FloodWait ({context}): pausando {wait_txt} para proteger a conta...",
            "warn",
        )
        await self.push_state()
        await self._sleep_interruptible(wait_s, "FloodWait")
        self.floodwait_until = 0.0
        self.shield_status = "Ativo (Throttle Adaptativo)"
        await self.push_state()

    async def _worker_loop(self):
        try:
            await self._ensure_warmed_up("iniciar a clonagem")
            if self.stop_requested:
                return
            self.shield_status = "Ativo"
            await self.push_state()

            while not self.stop_requested:
                next_job = next(
                    (j for j in self.queue if j["status"] in ("queued", "paused")),
                    None,
                )
                if not next_job:
                    await self.log("🏁 Todas as operações da fila foram concluídas!", "ok")
                    break

                self.active_job_id = next_job["id"]
                self.cancel_current_job = False
                await self._execute_job(next_job)
                self.active_job_id = None
                self._save_queue()
                await self.push_state()

                if not self.stop_requested:
                    has_more = any(
                        j["status"] in ("queued", "paused") for j in self.queue
                    )
                    if has_more:
                        prof_k = next_job.get("speed_profile", "turbo_seguro")
                        prof = SPEED_PROFILES.get(
                            prof_k, SPEED_PROFILES["turbo_seguro"]
                        )
                        cooldown_s = float(prof.get("job_cooldown", 12))
                        await self.log(
                            f"🛡 Resfriamento entre operações ({int(cooldown_s)}s)...",
                            "info",
                        )
                        await self._sleep_interruptible(
                            cooldown_s, "Resfriamento entre clones"
                        )
        except asyncio.CancelledError:
            pass
        except Exception as e:
            await self.log(f"Erro no worker: {e}", "error")
        finally:
            self.running = False
            self.paused = False
            self.active_job_id = None
            self.shield_status = (
                "Pronto (Conta aquecida)" if self.warmed_up else "Pronto"
            )
            await self.push_state()

    def _record_forwarded(self, count: int) -> None:
        now = time.time()
        self._msg_rate_window.append((now, count))
        cutoff = now - 60.0
        while self._msg_rate_window and self._msg_rate_window[0][0] < cutoff:
            self._msg_rate_window.popleft()

    async def _enforce_rate_cap(self, max_mpm: int) -> bool:
        """
        Impede picos acima do limite seguro de mensagens/minuto do perfil,
        suavizando o ritmo antes de o Telegram disparar FloodWait.
        """
        if max_mpm <= 0:
            return True
        while True:
            now = time.time()
            cutoff = now - 60.0
            while self._msg_rate_window and self._msg_rate_window[0][0] < cutoff:
                self._msg_rate_window.popleft()
            sent_last_min = sum(c for _, c in self._msg_rate_window)
            if sent_last_min < max_mpm:
                return True
            oldest_ts = self._msg_rate_window[0][0]
            wait_s = max(1.0, (oldest_ts + 60.0) - now + 0.5)
            if not await self._sleep_interruptible(wait_s, "Controle de ritmo"):
                return False
            self.shield_status = "Ativo"

    async def _collect_topic_ids(
        self,
        job: dict,
        origem_ent,
        origem_is_forum: bool,
        orig_topics_dict: Dict[str, dict],
        scan_wait: float,
    ) -> Optional[Dict[str, List[int]]]:
        """
        Coleta IDs de mensagens sem sobrecarregar a API do Telegram:
        - Reutiliza índice em cache (_index.json) quando compatível, consultando apenas novas mensagens (min_id).
        - Usa wait_time nativo do Telethon + pausas periódicas a cada 500 mensagens.
        - Trata FloodWaitError sem perder o progresso da varredura.
        - Para fóruns com 5+ tópicos (ou General), faz 1 única varredura sequencial em vez de dezenas de GetReplies.
        """
        topic_buckets: Dict[str, List[int]] = {k: [] for k in orig_topics_dict}
        selected_set = set(orig_topics_dict.keys())
        index_sig = {
            "origin": str(job.get("origin", "")),
            "only_media": bool(job.get("only_media", False)),
            "topics": sorted(selected_set),
        }
        index_path = self._job_index_path(job["id"])
        cached_idx = load_json(index_path, {})

        start_min_id = 0
        if (
            isinstance(cached_idx, dict)
            and cached_idx.get("sig") == index_sig
            and isinstance(cached_idx.get("buckets"), dict)
            and int(cached_idx.get("last_msg_id", 0)) > 0
        ):
            for k in topic_buckets:
                topic_buckets[k] = [
                    int(mid) for mid in cached_idx["buckets"].get(k, [])
                ]
            start_min_id = int(cached_idx["last_msg_id"])
            cached_total = sum(len(v) for v in topic_buckets.values())
            await self.log(
                f"♻️ Índice em cache reutilizado ({cached_total} IDs); verificando novidades após #{start_min_id}...",
                "info",
            )

        def _classify_msg(msg) -> Optional[str]:
            if msg.action or not (msg.message or msg.media or msg.file):
                return None
            if job.get("only_media") and not (msg.media or msg.file):
                return None
            if not origem_is_forum:
                return "__all__"
            tid = 1
            if msg.reply_to:
                rt = msg.reply_to
                top_id = getattr(rt, "reply_to_top_id", None)
                msg_id_ = getattr(rt, "reply_to_msg_id", None)
                is_f = getattr(rt, "forum_topic", False)
                if top_id:
                    tid = top_id
                elif is_f and msg_id_:
                    tid = msg_id_
            tid_s = str(tid)
            return tid_s if tid_s in selected_set else None

        max_seen_id = start_min_id

        # Fast-path seguro: apenas de 1 a 4 tópicos específicos (sem General e sem cache prévio)
        use_reply_fastpath = (
            start_min_id == 0
            and origem_is_forum
            and 1 <= len(orig_topics_dict) <= 4
            and "1" not in orig_topics_dict
        )

        if use_reply_fastpath:
            topics_items = list(orig_topics_dict.items())
            for idx_t, (tid_s, tinfo) in enumerate(topics_items, 1):
                job["progress"]["current_topic"] = (
                    f"Lendo IDs ({idx_t}/{len(topics_items)}): {tinfo['title']}..."
                )
                await self.push_state()
                local_min_id = 0
                scanned_topic = 0
                while True:
                    try:
                        async for msg in self.client.iter_messages(
                            origem_ent,
                            reply_to=int(tid_s),
                            reverse=True,
                            min_id=local_min_id,
                            wait_time=scan_wait,
                        ):
                            if not await self._wait_if_paused():
                                job["status"] = (
                                    "cancelled"
                                    if self.cancel_current_job
                                    else "paused"
                                )
                                return None
                            local_min_id = max(local_min_id, int(msg.id))
                            max_seen_id = max(max_seen_id, int(msg.id))
                            if msg.action or not (msg.message or msg.media or msg.file):
                                continue
                            if job.get("only_media") and not (msg.media or msg.file):
                                continue
                            topic_buckets[tid_s].append(int(msg.id))
                            scanned_topic += 1
                            if scanned_topic % 500 == 0:
                                await asyncio.sleep(self._jitter(0.75))
                        break
                    except tel_errors.FloodWaitError as e_fw:
                        await self._handle_floodwait(
                            e_fw.seconds, f"Leitura de IDs ({tinfo['title']})"
                        )
                        if self.stop_requested or self.cancel_current_job:
                            job["status"] = (
                                "cancelled" if self.cancel_current_job else "paused"
                            )
                            return None
                if idx_t < len(topics_items):
                    await asyncio.sleep(self._jitter(1.1))
        else:
            scanned = 0
            cursor_min_id = start_min_id
            while True:
                try:
                    async for msg in self.client.iter_messages(
                        origem_ent,
                        reverse=True,
                        min_id=cursor_min_id,
                        wait_time=scan_wait,
                    ):
                        if not await self._wait_if_paused():
                            job["status"] = (
                                "cancelled" if self.cancel_current_job else "paused"
                            )
                            if max_seen_id > start_min_id:
                                save_json(
                                    index_path,
                                    {
                                        "sig": index_sig,
                                        "last_msg_id": max_seen_id,
                                        "buckets": topic_buckets,
                                    },
                                )
                            return None
                        cursor_min_id = max(cursor_min_id, int(msg.id))
                        max_seen_id = max(max_seen_id, int(msg.id))
                        bucket_key = _classify_msg(msg)
                        if bucket_key is not None:
                            topic_buckets[bucket_key].append(int(msg.id))

                        scanned += 1
                        if scanned % 500 == 0:
                            job["progress"]["current_topic"] = (
                                f"Indexando origem ({scanned} msgs)..."
                            )
                            await self.push_state()
                            await asyncio.sleep(self._jitter(0.7))
                        if scanned % 2000 == 0 and max_seen_id > 0:
                            save_json(
                                index_path,
                                {
                                    "sig": index_sig,
                                    "last_msg_id": max_seen_id,
                                    "buckets": topic_buckets,
                                },
                            )
                    break
                except tel_errors.FloodWaitError as e_fw:
                    if max_seen_id > 0:
                        save_json(
                            index_path,
                            {
                                "sig": index_sig,
                                "last_msg_id": max_seen_id,
                                "buckets": topic_buckets,
                            },
                        )
                    await self._handle_floodwait(e_fw.seconds, "Indexação de IDs")
                    if self.stop_requested or self.cancel_current_job:
                        job["status"] = (
                            "cancelled" if self.cancel_current_job else "paused"
                        )
                        return None

        # Dedup & ordenação segura + salva índice em disco para futuras retomadas
        for k in topic_buckets:
            if topic_buckets[k]:
                topic_buckets[k] = sorted(set(topic_buckets[k]))
        if max_seen_id > 0:
            save_json(
                index_path,
                {
                    "sig": index_sig,
                    "last_msg_id": max_seen_id,
                    "buckets": topic_buckets,
                },
            )
        return topic_buckets

    # ── Helpers de Execução ───────────────────────────────────────────────────

    async def _copy_profile(self, origem_ent, dest_ent):
        foto_path = CACHE_DIR / f"_perfil_{uuid.uuid4().hex[:6]}.jpg"
        try:
            full = await self.client(
                tl_functions.channels.GetFullChannelRequest(origem_ent)
            )
            titulo = (getattr(origem_ent, "title", "") or "").strip()
            bio = (getattr(full.full_chat, "about", "") or "").strip()

            if titulo:
                try:
                    await self.client(
                        tl_functions.channels.EditTitleRequest(
                            channel=dest_ent, title=titulo
                        )
                    )
                    await self.log(f"Título copiado: {titulo}", "ok")
                except Exception:
                    pass
            if bio:
                try:
                    await self.client(
                        tl_functions.messages.EditChatAboutRequest(
                            peer=dest_ent, about=bio
                        )
                    )
                    await self.log("Descrição/bio copiada.", "ok")
                except Exception:
                    pass
            baixado = await self.client.download_profile_photo(
                origem_ent, file=str(foto_path)
            )
            if baixado and foto_path.exists() and foto_path.stat().st_size > 0:
                try:
                    uploaded = await self.client.upload_file(str(foto_path))
                    await self.client(
                        tl_functions.channels.EditPhotoRequest(
                            channel=dest_ent,
                            photo=InputChatUploadedPhoto(file=uploaded),
                        )
                    )
                    await self.log("Foto de perfil copiada.", "ok")
                except Exception:
                    pass
        except Exception as e:
            await self.log(f"Perfil ignorado: {e}", "warn")
        finally:
            if foto_path.exists():
                foto_path.unlink(missing_ok=True)

    async def _send_protected_single(
        self, job: dict, message, dest_ent, reply_tid: Optional[int]
    ) -> Tuple[bool, Optional[int]]:
        """Fallback de desbloqueio: baixa via Telethon e reenvia com limpeza de disco/RAM."""
        if job.get("clean_hashtags"):
            caption, entities = strip_hashtags_telethon(message)
        else:
            caption = message.message or ""
            entities = message.entities or None

        if not message.media:
            if not caption:
                return True, None
            for _ in range(3):
                try:
                    sent = await self.client.send_message(
                        dest_ent,
                        caption,
                        reply_to=reply_tid,
                        formatting_entities=entities,
                        link_preview=False,
                    )
                    sent_ids = extract_sent_msg_ids(sent)
                    return True, (sent_ids[0] if sent_ids else None)
                except tel_errors.FloodWaitError as e:
                    await self._handle_floodwait(e.seconds, f"Texto ID {message.id}")
                except Exception:
                    await asyncio.sleep(1.5)
            return False, None

        cache_file = media_cache_path(job["id"], message)
        path_str = None
        try:
            for _ in range(3):
                try:
                    path_str = await self.client.download_media(
                        message, file=str(cache_file)
                    )
                    if path_str:
                        break
                except tel_errors.FloodWaitError as e:
                    await self._handle_floodwait(e.seconds, f"Download ID {message.id}")
                except Exception:
                    await asyncio.sleep(2)

            if not path_str or not os.path.exists(path_str):
                return False, None

            for _ in range(3):
                try:
                    sent = await self.client.send_file(
                        dest_ent,
                        path_str,
                        caption=caption,
                        reply_to=reply_tid,
                        formatting_entities=entities,
                        supports_streaming=bool(message.video),
                    )
                    sent_ids = extract_sent_msg_ids(sent)
                    return True, (sent_ids[0] if sent_ids else None)
                except tel_errors.FloodWaitError as e:
                    await self._handle_floodwait(e.seconds, f"Upload ID {message.id}")
                except Exception:
                    await asyncio.sleep(2)
            return False, None
        finally:
            if path_str and os.path.exists(path_str):
                try:
                    os.remove(path_str)
                except Exception:
                    pass
            gc.collect()

    async def _resolve_dest_topic_for_key(
        self,
        job: dict,
        dest_ent,
        dest_is_forum: bool,
        orig_key: str,
        orig_info: dict,
        mapa: dict,
        dest_topics_by_name: dict,
        created_custom_cache: dict,
        topic_delay: float,
    ) -> Optional[int]:
        if not dest_is_forum:
            return None

        dest_mode = job.get("dest_mode", "mirror")

        if dest_mode == "single":
            spec = job.get("dest_single_target")
            if not spec:
                return None
            spec_str = str(spec)
        elif dest_mode == "custom":
            cmap = job.get("custom_topic_map") or {}
            spec_str = str(cmap.get(orig_key, "mirror"))
        else:
            spec_str = "mirror"

        # 1) Novo tópico customizado ("new::Nome")
        if spec_str.startswith("new::"):
            custom_name = spec_str[5:].strip() or orig_info["title"]
            cname_low = custom_name.lower()
            if cname_low in created_custom_cache:
                return created_custom_cache[cname_low]
            if cname_low in dest_topics_by_name:
                tid = dest_topics_by_name[cname_low]
                created_custom_cache[cname_low] = tid
                await self.log(
                    f"🔗 Tópico reutilizado: '{custom_name}' (id={tid})", "info"
                )
                return tid
            tid = await tele_create_forum_topic(
                self.client,
                dest_ent,
                custom_name,
                orig_info.get("icon_emoji_id") if job.get("copy_icons") else None,
                log_cb=self.log,
            )
            created_custom_cache[cname_low] = tid
            dest_topics_by_name[cname_low] = tid
            await self.log(
                f"➕ Tópico customizado criado: '{custom_name}' (id={tid})", "ok"
            )
            await asyncio.sleep(topic_delay)
            return tid

        # 2) ID numérico específico do destino
        if re.fullmatch(r"\d+", spec_str):
            tid_int = int(spec_str)
            return tid_int if tid_int > 1 else None

        # 3) Modo Espelhar ("mirror")
        if orig_key == "__all__":
            return None
        if orig_key == "1":
            mapa["1"] = 1
            return None
        if orig_key in mapa:
            val = int(mapa[orig_key])
            return val if val > 1 else None

        t_name_low = orig_info["title"].lower()
        if t_name_low in dest_topics_by_name:
            tid = dest_topics_by_name[t_name_low]
            mapa[orig_key] = tid
            await self.log(
                f"🔗 Tópico reutilizado no destino: '{orig_info['title']}' (id={tid})",
                "info",
            )
            return tid if tid > 1 else None

        tid = await tele_create_forum_topic(
            self.client,
            dest_ent,
            orig_info["title"],
            orig_info.get("icon_emoji_id") if job.get("copy_icons") else None,
            log_cb=self.log,
        )
        mapa[orig_key] = tid
        dest_topics_by_name[t_name_low] = tid
        await self.log(
            f"➕ Tópico espelhado criado: '{orig_info['title']}' (id={tid})", "ok"
        )
        await asyncio.sleep(topic_delay)
        return tid

    async def _execute_job(self, job: dict):
        job["status"] = "running"
        job["last_error"] = ""
        if not job.get("started_at"):
            job["started_at"] = datetime.now().strftime("%d/%m %H:%M")
        self._save_queue()
        await self.push_state()

        prof_key = job.get("speed_profile", "turbo_seguro")
        target_prof = SPEED_PROFILES.get(prof_key, SPEED_PROFILES["turbo_seguro"])
        target_batch = int(target_prof["batch_size"])
        target_delay = float(target_prof["batch_delay"])
        # Partida suave (ramp-up): começa menor e acelera gradualmente sem dar pico frio
        batch_size = min(int(target_prof.get("ramp_start_batch", 8)), target_batch)
        batch_delay = round(target_delay * 1.25, 2)
        max_batch_cap = target_batch
        min_delay_floor = target_delay
        single_delay = float(target_prof["single_delay"])
        pause_every = int(target_prof["pause_every"])
        pause_seconds = int(target_prof["pause_seconds"])
        topic_delay = float(target_prof["topic_delay"])
        scan_wait = float(target_prof.get("scan_wait", 1.2))
        max_mpm = int(target_prof.get("max_mpm", 380))

        ckpt = load_json(self._job_ckpt_path(job["id"]), {})
        mapa = load_json(self._job_map_path(job["id"]), {})
        erros_log = load_json(self._job_err_path(job["id"]), [])

        try:
            await self.log(
                f"▶ Iniciando: {job['name']} [{target_prof['label']}]", "ok"
            )
            origem_ent = await self.resolve_entity(job["origin"], "origem")
            dest_ent = await self.resolve_entity(job["destination"], "destino")

            if job.get("copy_profile"):
                await self._copy_profile(origem_ent, dest_ent)

            origem_is_forum = bool(getattr(origem_ent, "forum", False))
            dest_is_forum = bool(getattr(dest_ent, "forum", False))

            job["progress"]["current_topic"] = "Mapeando tópicos..."
            await self.push_state()

            orig_topics_dict: Dict[str, dict] = {}
            if origem_is_forum:
                tlist = await tele_get_forum_topics(self.client, origem_ent)
                selected_ids = set(
                    int(x) for x in (job.get("selected_origin_topics") or [])
                )
                for t in tlist:
                    if selected_ids and t["id"] not in selected_ids:
                        continue
                    orig_topics_dict[str(t["id"])] = t
                if not orig_topics_dict:
                    raise RuntimeError(
                        "Nenhum tópico selecionado foi encontrado na origem."
                    )
            else:
                orig_topics_dict["__all__"] = {
                    "id": None,
                    "title": getattr(origem_ent, "title", "Canal"),
                    "icon_emoji_id": None,
                }

            dest_topics_by_name: Dict[str, int] = {}
            if dest_is_forum:
                try:
                    for dt in await tele_get_forum_topics(self.client, dest_ent):
                        dest_topics_by_name[dt["title"].lower()] = dt["id"]
                except Exception:
                    pass

            resolved_dest_tid: Dict[str, Optional[int]] = {}
            created_custom_cache: Dict[str, int] = {}

            for orig_key, orig_info in orig_topics_dict.items():
                if not await self._wait_if_paused():
                    job["status"] = (
                        "cancelled" if self.cancel_current_job else "paused"
                    )
                    return
                dtid = await self._resolve_dest_topic_for_key(
                    job,
                    dest_ent,
                    dest_is_forum,
                    orig_key,
                    orig_info,
                    mapa,
                    dest_topics_by_name,
                    created_custom_cache,
                    topic_delay,
                )
                resolved_dest_tid[orig_key] = dtid
                if dtid:
                    mapa[orig_key] = dtid
                save_json(self._job_map_path(job["id"]), mapa)

            # ── Coleta segura e cacheada de IDs (sem sobrecarregar a API) ──
            topic_buckets = await self._collect_topic_ids(
                job,
                origem_ent,
                origem_is_forum,
                orig_topics_dict,
                scan_wait=scan_wait,
            )
            if topic_buckets is None:
                return

            # Pequeno respiro entre a leitura de IDs e o início dos encaminhamentos
            if not await self._sleep_interruptible(2.0, "Preparando envio"):
                job["status"] = "cancelled" if self.cancel_current_job else "paused"
                return
            self.shield_status = "Ativo"

            blocks = []
            total_msgs = 0
            already_done = 0
            for key, ids in topic_buckets.items():
                if not ids:
                    continue
                done_set = set(ckpt.get(key, []))
                pending = [mid for mid in sorted(ids) if mid not in done_set]
                blocks.append(
                    (
                        key,
                        orig_topics_dict[key]["title"],
                        resolved_dest_tid.get(key),
                        pending,
                        done_set,
                    )
                )
                total_msgs += len(ids)
                already_done += len(ids) - len(pending)

            job["progress"]["total"] = total_msgs
            job["progress"]["done"] = already_done
            job["progress"]["topics_total"] = len(blocks)
            job["progress"]["topics_done"] = 0
            await self.log(
                f"📋 {total_msgs} msgs em {len(blocks)} bloco(s) ({total_msgs - already_done} pendentes).",
                "ok",
            )
            await self.push_state()

            # ── Loop de Clonagem em Alta Velocidade Segura ──
            t_start = time.time()
            processed_run = 0
            since_pause = 0
            clean_batches = 0
            pinned_targets = set(ckpt.get("__pinned_targets__", []))

            async def _maybe_pin_first(
                pin_key: str, dest_msg_id: Optional[int], block_title: str
            ) -> None:
                if (
                    not job.get("pin_first_message")
                    or pin_key in pinned_targets
                    or not dest_msg_id
                ):
                    return
                ok_pin, err_pin = await tele_pin_message(
                    self.client, dest_ent, int(dest_msg_id), notify=False
                )
                pinned_targets.add(pin_key)
                ckpt["__pinned_targets__"] = sorted(pinned_targets)
                save_json(self._job_ckpt_path(job["id"]), ckpt)
                if ok_pin:
                    await self.log(
                        f"📌 Primeira mensagem fixada em '{block_title}' (ID #{dest_msg_id}).",
                        "ok",
                    )
                else:
                    await self.log(
                        f"⚠ Não foi possível fixar a 1ª mensagem em '{block_title}': {err_pin}",
                        "warn",
                    )
                await asyncio.sleep(0.4)

            for b_idx, (key, title, dest_tid, pending, done_set) in enumerate(
                blocks, 1
            ):
                job["progress"]["current_topic"] = f"{title} ({b_idx}/{len(blocks)})"
                await self.push_state()

                if not pending:
                    job["progress"]["topics_done"] = b_idx
                    continue

                reply_tid = dest_tid if (dest_tid and dest_tid > 1) else None
                pin_target_key = f"topic:{reply_tid}" if reply_tid else "root"
                pos = 0

                while pos < len(pending):
                    if not await self._wait_if_paused():
                        job["status"] = (
                            "cancelled" if self.cancel_current_job else "paused"
                        )
                        ckpt[key] = list(done_set)
                        save_json(self._job_ckpt_path(job["id"]), ckpt)
                        return

                    if since_pause >= pause_every:
                        since_pause = 0
                        await self.log(
                            f"🛡 Micro-pausa preventiva ({pause_seconds}s)...", "warn"
                        )
                        if not await self._sleep_interruptible(
                            pause_seconds, "Pausa Anti-Ban"
                        ):
                            job["status"] = (
                                "cancelled" if self.cancel_current_job else "paused"
                            )
                            ckpt[key] = list(done_set)
                            save_json(self._job_ckpt_path(job["id"]), ckpt)
                            return
                        self.shield_status = "Ativo"

                    if not await self._enforce_rate_cap(max_mpm):
                        job["status"] = (
                            "cancelled" if self.cancel_current_job else "paused"
                        )
                        ckpt[key] = list(done_set)
                        save_json(self._job_ckpt_path(job["id"]), ckpt)
                        return

                    cur_batch = (
                        1
                        if (job.get("restricted_mode") or job.get("clean_hashtags"))
                        else batch_size
                    )
                    batch_ids = pending[pos : pos + cur_batch]
                    pos += len(batch_ids)

                    batch_ok = False
                    if not job.get("restricted_mode") and not job.get("clean_hashtags"):
                        try:
                            fwd_kw = dict(
                                from_peer=origem_ent,
                                id=batch_ids,
                                to_peer=dest_ent,
                                drop_author=job.get("drop_author", True),
                                drop_media_captions=False,
                                noforwards=False,
                            )
                            if reply_tid:
                                fwd_kw["top_msg_id"] = reply_tid
                            fwd_res = await self.client(ForwardMessagesRequest(**fwd_kw))
                            batch_ok = True
                            self._record_forwarded(len(batch_ids))
                            if (
                                job.get("pin_first_message")
                                and pin_target_key not in pinned_targets
                            ):
                                sent_ids = extract_sent_msg_ids(fwd_res)
                                if sent_ids:
                                    await _maybe_pin_first(
                                        pin_target_key, sent_ids[0], title
                                    )
                            for mid in batch_ids:
                                done_set.add(mid)
                            job["progress"]["copied"] += len(batch_ids)
                            job["progress"]["done"] += len(batch_ids)
                            processed_run += len(batch_ids)
                            since_pause += len(batch_ids)
                            clean_batches += 1

                            # Aceleração gradual (ramp-up) ou recuperação cautelosa pós-FloodWait
                            ramp_needed = 4 if max_batch_cap == target_batch else 20
                            if (
                                clean_batches >= ramp_needed
                                and (
                                    batch_size < max_batch_cap
                                    or batch_delay > min_delay_floor
                                )
                            ):
                                batch_size = min(max_batch_cap, batch_size + 3)
                                batch_delay = max(
                                    min_delay_floor,
                                    round(batch_delay * 0.92, 2),
                                )
                                clean_batches = 0
                        except tel_errors.FloodWaitError as e_fw:
                            pos -= len(batch_ids)
                            clean_batches = 0
                            batch_size = max(5, int(batch_size * 0.6))
                            batch_delay = min(6.0, round(batch_delay * 1.45, 2))
                            if e_fw.seconds >= 120:
                                max_batch_cap = max(8, int(target_batch * 0.75))
                                min_delay_floor = max(
                                    min_delay_floor, round(target_delay * 1.3, 2)
                                )
                                max_mpm = max(120, int(max_mpm * 0.75))
                            await self._handle_floodwait(
                                e_fw.seconds, f"Lote {len(batch_ids)}"
                            )
                            continue
                        except tel_errors.ChatForwardsRestrictedError:
                            job["restricted_mode"] = True
                            await self.log(
                                "🔒 Origem protegida detectada → Modo Desbloqueio ativado.",
                                "warn",
                            )
                        except Exception as e_b:
                            await self.log(
                                f"Lote ({type(e_b).__name__}) → processando item a item...",
                                "warn",
                            )

                    if not batch_ok:
                        msgs_objs = await self.client.get_messages(
                            origem_ent, ids=batch_ids
                        )
                        for mid, m_obj in zip(batch_ids, msgs_objs):
                            if not await self._wait_if_paused():
                                job["status"] = (
                                    "cancelled"
                                    if self.cancel_current_job
                                    else "paused"
                                )
                                ckpt[key] = list(done_set)
                                save_json(self._job_ckpt_path(job["id"]), ckpt)
                                return

                            if not m_obj or m_obj.action:
                                done_set.add(mid)
                                job["progress"]["skipped"] += 1
                                job["progress"]["done"] += 1
                                continue

                            item_ok = False
                            sent_dest_mid: Optional[int] = None
                            if not job.get("restricted_mode") and not job.get(
                                "clean_hashtags"
                            ):
                                try:
                                    fwd_kw = dict(
                                        from_peer=origem_ent,
                                        id=[mid],
                                        to_peer=dest_ent,
                                        drop_author=job.get("drop_author", True),
                                        drop_media_captions=False,
                                        noforwards=False,
                                    )
                                    if reply_tid:
                                        fwd_kw["top_msg_id"] = reply_tid
                                    fwd_res = await self.client(
                                        ForwardMessagesRequest(**fwd_kw)
                                    )
                                    item_ok = True
                                    sent_ids = extract_sent_msg_ids(fwd_res)
                                    sent_dest_mid = sent_ids[0] if sent_ids else None
                                    job["progress"]["copied"] += 1
                                except tel_errors.FloodWaitError as e_fw:
                                    await self._handle_floodwait(
                                        e_fw.seconds, f"ID {mid}"
                                    )
                                    try:
                                        fwd_res = await self.client(
                                            ForwardMessagesRequest(**fwd_kw)
                                        )
                                        item_ok = True
                                        sent_ids = extract_sent_msg_ids(fwd_res)
                                        sent_dest_mid = (
                                            sent_ids[0] if sent_ids else None
                                        )
                                        job["progress"]["copied"] += 1
                                    except Exception:
                                        pass
                                except tel_errors.ChatForwardsRestrictedError:
                                    job["restricted_mode"] = True
                                except Exception:
                                    pass

                            if not item_ok:
                                item_ok, sent_dest_mid = (
                                    await self._send_protected_single(
                                        job, m_obj, dest_ent, reply_tid
                                    )
                                )
                                if item_ok:
                                    job["progress"]["fallback"] += 1

                            if item_ok:
                                if (
                                    sent_dest_mid
                                    and job.get("pin_first_message")
                                    and pin_target_key not in pinned_targets
                                ):
                                    await _maybe_pin_first(
                                        pin_target_key, sent_dest_mid, title
                                    )
                                self._record_forwarded(1)
                                done_set.add(mid)
                                job["progress"]["done"] += 1
                                processed_run += 1
                                since_pause += 1
                            else:
                                job["progress"]["errors"] += 1
                                erros_log.append(
                                    {
                                        "id": mid,
                                        "topic_key": key,
                                        "dest_tid": reply_tid,
                                        "ts": datetime.now().isoformat(),
                                    }
                                )
                                save_json(self._job_err_path(job["id"]), erros_log)
                                await self.log(f"❌ Falha na msg ID {mid}", "error")

                            await asyncio.sleep(self._jitter(single_delay))

                    ckpt[key] = list(done_set)
                    save_json(self._job_ckpt_path(job["id"]), ckpt)

                    elapsed = max(0.5, time.time() - t_start)
                    mpm = (processed_run / elapsed) * 60.0
                    rem = max(0, job["progress"]["total"] - job["progress"]["done"])
                    eta_s = (rem / (mpm / 60.0)) if mpm > 0.1 else 0
                    job["progress"]["speed_mpm"] = round(mpm, 1)
                    job["progress"]["eta"] = fmt_eta(eta_s)
                    self._save_queue()
                    await self.push_state()

                    if batch_ok:
                        await asyncio.sleep(self._jitter(batch_delay))

                job["progress"]["topics_done"] = b_idx
                await self.log(f"✅ Bloco concluído: {title}", "ok")

            job["status"] = "completed"
            job["finished_at"] = datetime.now().strftime("%d/%m %H:%M")
            job["progress"]["current_topic"] = "Concluído"
            job["progress"]["eta"] = "0s"
            await self.log(
                f"🏁 Finalizado: {job['name']} | Copiadas: {job['progress']['copied']} | "
                f"Fallback: {job['progress']['fallback']} | Erros: {job['progress']['errors']}",
                "ok",
            )
        except Exception as e:
            job["status"] = "error"
            job["last_error"] = str(e)
            await self.log(f"❌ Erro em '{job['name']}': {e}", "error")
            traceback.print_exc()
        finally:
            self._save_queue()
            await self.push_state()

    # ── Ações Extras por Job ──────────────────────────────────────────────────

    async def fix_job_icons(self, job_id: str):
        await self._ensure_warmed_up("corrigir ícones")
        job = self.get_job(job_id)
        if not job:
            raise HTTPException(404, "Operação não encontrada")
        mapa = load_json(self._job_map_path(job_id), {})
        if not mapa:
            raise HTTPException(400, "Nenhum mapa de tópicos salvo para esta operação.")

        origem_ent = await self.resolve_entity(job["origin"], "origem")
        dest_ent = await self.resolve_entity(job["destination"], "destino")
        orig_topics = {
            str(t["id"]): t
            for t in await tele_get_forum_topics(self.client, origem_ent)
        }

        applied = 0
        for orig_tid, dest_tid in mapa.items():
            tinfo = orig_topics.get(str(orig_tid))
            if not tinfo or not tinfo.get("icon_emoji_id") or int(dest_tid) <= 1:
                continue
            ok = await tele_edit_forum_topic_icon(
                self.client, dest_ent, int(dest_tid), int(tinfo["icon_emoji_id"])
            )
            if ok:
                applied += 1
            await asyncio.sleep(1.1)
        await self.log(
            f"🎨 {applied} ícone(s) aplicado(s) em '{job['name']}'.", "ok"
        )
        return {"applied": applied}

    async def reprocess_job_errors(self, job_id: str):
        await self._ensure_warmed_up("reprocessar erros")
        job = self.get_job(job_id)
        if not job:
            raise HTTPException(404, "Operação não encontrada")
        erros = load_json(self._job_err_path(job_id), [])
        if not erros:
            return {"retried": 0, "ok": 0}

        origem_ent = await self.resolve_entity(job["origin"], "origem")
        dest_ent = await self.resolve_entity(job["destination"], "destino")
        ckpt = load_json(self._job_ckpt_path(job_id), {})

        remaining = []
        ok_count = 0
        await self.log(
            f"🔁 Reprocessando {len(erros)} erro(s) de '{job['name']}'...", "info"
        )

        for item in erros:
            mid = item["id"]
            msgs = await self.client.get_messages(origem_ent, ids=[mid])
            m_obj = msgs[0] if msgs else None
            if not m_obj:
                continue
            ok, _ = await self._send_protected_single(
                job, m_obj, dest_ent, item.get("dest_tid")
            )
            if ok:
                ok_count += 1
                tkey = item.get("topic_key", "__all__")
                ckpt.setdefault(tkey, [])
                if mid not in ckpt[tkey]:
                    ckpt[tkey].append(mid)
            else:
                remaining.append(item)
            await asyncio.sleep(0.45)

        save_json(self._job_ckpt_path(job_id), ckpt)
        save_json(self._job_err_path(job_id), remaining)
        job["progress"]["errors"] = len(remaining)
        self._save_queue()
        await self.push_state()
        await self.log(f"✅ Recuperados: {ok_count}/{len(erros)}.", "ok")
        return {"retried": len(erros), "ok": ok_count}
