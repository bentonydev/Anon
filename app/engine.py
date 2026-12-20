"""Motor principal do Thrudheim: Auth, Dialogs, Topics, Fila Sequencial e Batch Forwarding."""

import asyncio
import gc
import json
import os
import re
import time
import traceback
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import HTTPException, WebSocket
from telethon import TelegramClient, errors as tel_errors
from telethon.tl import functions as tl_functions
from telethon.tl.functions.messages import ForwardMessagesRequest
from telethon.tl.types import InputChatUploadedPhoto

from app.config import (
    BASE_DIR,
    CACHE_DIR,
    CONFIG_FILE,
    JOBS_STATE_DIR,
    QUEUE_FILE,
    SPEED_PROFILES,
    detect_bg_image,
    fmt_eta,
    list_local_sessions,
    load_config,
    load_initial_queue,
    load_json,
    parse_chat_ref,
    save_json,
)
from app.telegram_helpers import (
    media_cache_path,
    strip_hashtags_telethon,
    tele_create_forum_topic,
    tele_edit_forum_topic_icon,
    tele_get_forum_topics,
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

    def _save_queue(self):
        save_json(QUEUE_FILE, self.queue)

    def _job_ckpt_path(self, job_id: str) -> Path:
        return JOBS_STATE_DIR / f"{job_id}_checkpoint.json"

    def _job_map_path(self, job_id: str) -> Path:
        return JOBS_STATE_DIR / f"{job_id}_mapa.json"

    def _job_err_path(self, job_id: str) -> Path:
        return JOBS_STATE_DIR / f"{job_id}_erros.json"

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

    async def _init_client(self, api_id: int, api_hash: str, session_name: str):
        if self.client is not None:
            try:
                await self.client.disconnect()
            except Exception:
                pass
        self.client = None
        self.authenticated = False
        self.user_info = None
        safe_session = (
            re.sub(r"[^A-Za-z0-9_.-]", "_", session_name.strip()) or "minha_sessao"
        )
        session_path = str(BASE_DIR / safe_session)
        self.client = TelegramClient(session_path, int(api_id), str(api_hash).strip())
        await self.client.connect()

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
            await self.push_state()

    def _require_auth(self):
        if not self.authenticated or not self.client:
            raise HTTPException(401, "Faça login na sua conta Telegram primeiro.")

    # ── Canais, Grupos e Tópicos ──────────────────────────────────────────────

    async def resolve_entity(self, ref_raw: Any, role: str = "canal"):
        self._require_auth()
        ref = parse_chat_ref(ref_raw)
        try:
            return await self.client.get_entity(ref)
        except Exception:
            pass

        if isinstance(ref, str):
            match = re.search(r"(?:t\.me/\+|joinchat/)([A-Za-z0-9_-]+)", ref)
            if match:
                try:
                    updates = await self.client(
                        tl_functions.messages.ImportChatInviteRequest(match.group(1))
                    )
                    if getattr(updates, "chats", None):
                        return updates.chats[0]
                except tel_errors.UserAlreadyParticipantError:
                    pass
                except tel_errors.InviteRequestSentError:
                    raise RuntimeError(
                        f"Pedido de entrada enviado no {role}. Aguarde aprovação."
                    )
                except Exception as e:
                    await self.log(f"Aviso ao ingressar em {role}: {e}", "warn")

        await self.client.get_dialogs(limit=400)
        return await self.client.get_entity(ref)

    async def fetch_dialogs(self, force: bool = False) -> List[dict]:
        self._require_auth()
        if self.dialogs_cache and not force:
            return self.dialogs_cache

        items = []
        async for d in self.client.iter_dialogs(limit=400):
            if d.is_channel or d.is_group:
                ent = d.entity
                is_forum = bool(getattr(ent, "forum", False))
                kind = "Fórum" if is_forum else ("Canal" if d.is_channel else "Grupo")
                items.append(
                    {
                        "id": str(d.id),
                        "title": d.name or str(d.id),
                        "kind": kind,
                        "is_forum": is_forum,
                        "username": getattr(ent, "username", None) or "",
                        "participants": getattr(ent, "participants_count", None),
                    }
                )
        self.dialogs_cache = items
        await self.log(f"📡 {len(items)} canais/grupos carregados da conta.", "ok")
        return items

    async def inspect_chat(self, ref_raw: str) -> dict:
        ent = await self.resolve_entity(ref_raw, "chat")
        is_forum = bool(getattr(ent, "forum", False))
        raw_id = ent.id
        prefixed_id = raw_id
        if hasattr(ent, "broadcast") or hasattr(ent, "megagroup"):
            if raw_id > 0:
                prefixed_id = int(f"-100{raw_id}")

        topics = []
        if is_forum:
            try:
                topics = await tele_get_forum_topics(self.client, ent)
            except Exception as e:
                await self.log(
                    f"Aviso ao buscar tópicos de '{getattr(ent, 'title', raw_id)}': {e}",
                    "warn",
                )

        return {
            "id": str(prefixed_id),
            "title": getattr(ent, "title", str(prefixed_id)),
            "is_forum": is_forum,
            "kind": (
                "Fórum"
                if is_forum
                else ("Canal" if getattr(ent, "broadcast", False) else "Grupo")
            ),
            "topics": topics,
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
            "route_summary": f"{orig_summary} → {dest_summary}",
            "speed_profile": payload.get("speed_profile", "turbo_seguro"),
            "copy_profile": bool(payload.get("copy_profile", False)),
            "copy_icons": bool(payload.get("copy_icons", True)),
            "clean_hashtags": bool(payload.get("clean_hashtags", False)),
            "drop_author": bool(payload.get("drop_author", True)),
            "only_media": bool(payload.get("only_media", False)),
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
                self.shield_status = f"{reason} ({int(rem)}s)"
                await self.push_state()
            await asyncio.sleep(min(1.0, max(0.05, rem)))
        return not (self.stop_requested or self.cancel_current_job)

    async def _wait_if_paused(self) -> bool:
        while self.paused and not self.stop_requested and not self.cancel_current_job:
            await asyncio.sleep(0.35)
        return not (self.stop_requested or self.cancel_current_job)

    async def _handle_floodwait(self, seconds: int, context: str = ""):
        wait_s = int(seconds) + 4
        self.floodwait_until = time.time() + wait_s
        self.shield_status = f"Escudo FloodWait ({wait_s}s)"
        await self.log(
            f"🛡 FloodWait ({context}): pausando {wait_s}s para proteger a conta...",
            "warn",
        )
        await self.push_state()
        await self._sleep_interruptible(wait_s, "FloodWait")
        self.floodwait_until = 0.0
        self.shield_status = "Ativo (Throttle Adaptativo)"
        await self.push_state()

    async def _worker_loop(self):
        try:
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
                    await self._sleep_interruptible(2.5, "Próximo clone")
        except asyncio.CancelledError:
            pass
        except Exception as e:
            await self.log(f"Erro no worker: {e}", "error")
        finally:
            self.running = False
            self.paused = False
            self.active_job_id = None
            self.shield_status = "Pronto"
            await self.push_state()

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
    ) -> bool:
        """Fallback de desbloqueio: baixa via Telethon e reenvia com limpeza de disco/RAM."""
        if job.get("clean_hashtags"):
            caption, entities = strip_hashtags_telethon(message)
        else:
            caption = message.message or ""
            entities = message.entities or None

        if not message.media:
            if not caption:
                return True
            for _ in range(3):
                try:
                    await self.client.send_message(
                        dest_ent,
                        caption,
                        reply_to=reply_tid,
                        formatting_entities=entities,
                        link_preview=False,
                    )
                    return True
                except tel_errors.FloodWaitError as e:
                    await self._handle_floodwait(e.seconds, f"Texto ID {message.id}")
                except Exception:
                    await asyncio.sleep(1.5)
            return False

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
                return False

            for _ in range(3):
                try:
                    await self.client.send_file(
                        dest_ent,
                        path_str,
                        caption=caption,
                        reply_to=reply_tid,
                        formatting_entities=entities,
                        supports_streaming=bool(message.video),
                    )
                    return True
                except tel_errors.FloodWaitError as e:
                    await self._handle_floodwait(e.seconds, f"Upload ID {message.id}")
                except Exception:
                    await asyncio.sleep(2)
            return False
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
        batch_size = target_prof["batch_size"]
        batch_delay = target_prof["batch_delay"]
        single_delay = target_prof["single_delay"]
        pause_every = target_prof["pause_every"]
        pause_seconds = target_prof["pause_seconds"]
        topic_delay = target_prof["topic_delay"]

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

            # ── Coleta rápida apenas de IDs (baixo consumo de RAM) ──
            topic_buckets: Dict[str, List[int]] = {k: [] for k in orig_topics_dict}
            selected_set = set(orig_topics_dict.keys())

            # Fast-path: até 20 tópicos específicos (sem General) → lê direto via reply_to
            if (
                origem_is_forum
                and 1 <= len(orig_topics_dict) <= 20
                and "1" not in orig_topics_dict
            ):
                for tid_s, tinfo in orig_topics_dict.items():
                    job["progress"]["current_topic"] = f"Lendo IDs: {tinfo['title']}..."
                    await self.push_state()
                    async for msg in self.client.iter_messages(
                        origem_ent, reply_to=int(tid_s), reverse=True
                    ):
                        if not await self._wait_if_paused():
                            job["status"] = (
                                "cancelled" if self.cancel_current_job else "paused"
                            )
                            return
                        if msg.action or not (msg.message or msg.media or msg.file):
                            continue
                        if job.get("only_media") and not (msg.media or msg.file):
                            continue
                        topic_buckets[tid_s].append(msg.id)
            else:
                scanned = 0
                async for msg in self.client.iter_messages(origem_ent, reverse=True):
                    if not await self._wait_if_paused():
                        job["status"] = (
                            "cancelled" if self.cancel_current_job else "paused"
                        )
                        return
                    if msg.action or not (msg.message or msg.media or msg.file):
                        continue
                    if job.get("only_media") and not (msg.media or msg.file):
                        continue

                    if not origem_is_forum:
                        topic_buckets["__all__"].append(msg.id)
                    else:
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
                        if tid_s in selected_set:
                            topic_buckets[tid_s].append(msg.id)

                    scanned += 1
                    if scanned % 1000 == 0:
                        job["progress"]["current_topic"] = (
                            f"Indexando origem ({scanned} msgs)..."
                        )
                        await self.push_state()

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

            for b_idx, (key, title, dest_tid, pending, done_set) in enumerate(
                blocks, 1
            ):
                job["progress"]["current_topic"] = f"{title} ({b_idx}/{len(blocks)})"
                await self.push_state()

                if not pending:
                    job["progress"]["topics_done"] = b_idx
                    continue

                reply_tid = dest_tid if (dest_tid and dest_tid > 1) else None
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
                            await self.client(ForwardMessagesRequest(**fwd_kw))
                            batch_ok = True
                            for mid in batch_ids:
                                done_set.add(mid)
                            job["progress"]["copied"] += len(batch_ids)
                            job["progress"]["done"] += len(batch_ids)
                            processed_run += len(batch_ids)
                            since_pause += len(batch_ids)
                            clean_batches += 1

                            # Recuperação gradual de velocidade após 15 lotes limpos
                            if (
                                clean_batches >= 15
                                and batch_size < target_prof["batch_size"]
                            ):
                                batch_size = min(
                                    target_prof["batch_size"], batch_size + 3
                                )
                                batch_delay = max(
                                    target_prof["batch_delay"],
                                    round(batch_delay * 0.9, 2),
                                )
                                clean_batches = 0
                        except tel_errors.FloodWaitError as e_fw:
                            pos -= len(batch_ids)
                            clean_batches = 0
                            batch_size = max(5, int(batch_size * 0.75))
                            batch_delay = min(4.5, round(batch_delay * 1.3, 2))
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
                                    await self.client(ForwardMessagesRequest(**fwd_kw))
                                    item_ok = True
                                    job["progress"]["copied"] += 1
                                except tel_errors.FloodWaitError as e_fw:
                                    await self._handle_floodwait(
                                        e_fw.seconds, f"ID {mid}"
                                    )
                                    try:
                                        await self.client(
                                            ForwardMessagesRequest(**fwd_kw)
                                        )
                                        item_ok = True
                                        job["progress"]["copied"] += 1
                                    except Exception:
                                        pass
                                except tel_errors.ChatForwardsRestrictedError:
                                    job["restricted_mode"] = True
                                except Exception:
                                    pass

                            if not item_ok:
                                item_ok = await self._send_protected_single(
                                    job, m_obj, dest_ent, reply_tid
                                )
                                if item_ok:
                                    job["progress"]["fallback"] += 1

                            if item_ok:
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

                            await asyncio.sleep(single_delay)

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
                        await asyncio.sleep(batch_delay)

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
        self._require_auth()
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
        self._require_auth()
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
            ok = await self._send_protected_single(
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
