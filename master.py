#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Telegram Uploader Pro — Backend completo em Pyrogram (master.py)
Compatível com static/index.html e static/style.css.
Otimizado para baixo uso de RAM, partições secundárias (NTFS/exFAT) e organização segura/rápida por tópico.
"""

import asyncio
import gc
import html as _html
import importlib.util
import inspect
import json
import logging
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import time
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import parse_qs, quote, urlencode, urlparse

import aiohttp
from aiohttp import web
from PIL import Image

try:
    from PIL import ImageEnhance
except ImportError:
    ImageEnhance = None
from pyrogram import Client, enums
from pyrogram.errors import (
    FloodWait,
    PasswordHashInvalid,
    SessionPasswordNeeded,
)
from pyrogram.raw.functions.account import UpdateStatus
from pyrogram.raw.functions.channels import (
    CreateChannel,
    EditAdmin,
    InviteToChannel,
    ToggleForum,
)
from pyrogram.raw.functions.messages import MigrateChat
from pyrogram.raw.types import ChatAdminRights

try:
    from pyrogram.raw.functions.messages import CreateForumTopic, GetForumTopics
except ImportError:
    from pyrogram.raw.functions.channels import CreateForumTopic, GetForumTopics


# ======================== CONFIGURAÇÃO GLOBAL ========================

APP_VERSION = "3.0.0"
APP_RELEASE_DATE = "2026-12-28"
APP_DEFAULT_UPDATE_URL = "https://github.com/bentonydev/Anon"
APP_CHANGELOG = [
    "v3.0.0 — Organizar: Capa Quadrada (1:1, 320×320 Q98 4:4:4) para PDFs via streaming rápido em RAM + Troca de Capa Full HD em vídeos sem download (Kurigram video_cover).",
    "Organizar: controle completo e opcional para remover #hashtags e excesso de info (tamanho, duração, resolução), com paleta de emojis, ícones, separadores, Dica, Sumário só das aulas e legendas em blockquote.",
    "Upload Local + Organizar: modo 'Matérias Completas' (1° + 2° Semestre no mesmo tópico, Frentes 1/2/3 separadas) e associação inteligente de PDFs ANTES de cada aula.",
    "Capa Full HD 1920px 4:4:4 no Upload Local e Google Drive, progresso em tempo real corrigido e aviso automático de atualização.",
]

THUMB_MAX_DIM = 320
THUMB_MAX_BYTES = 195 * 1024
COVER_MAX_DIM = 1920
COVER_MAX_BYTES = 9_500_000

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
SESSIONS_DIR = BASE_DIR / "sessoes" / "pyrogram"
TEMP_DIR = BASE_DIR / "temp_uploader"
CONFIG_FILE = BASE_DIR / "config.json"
GDRIVE_TOKEN_FILE = BASE_DIR / "gdrive_token.json"
GDRIVE_CREDS_FILE = BASE_DIR / "credentials.json"
GDRIVE_DL_DIR = TEMP_DIR / "gdrive_dl"
LOG_FILE = BASE_DIR / "erros.log"

GDRIVE_SCOPES = "https://www.googleapis.com/auth/drive.readonly"
GDRIVE_EXPORT_MAP = {
    "application/vnd.google-apps.document": ("application/pdf", ".pdf"),
    "application/vnd.google-apps.spreadsheet": ("application/pdf", ".pdf"),
    "application/vnd.google-apps.presentation": ("application/pdf", ".pdf"),
}

# Mantém o SQLite na pasta pessoal (ext4) para evitar travamentos/locks em NTFS/exFAT
DB_FILE = Path.home() / ".tg_uploader_progresso.db"

SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
TEMP_DIR.mkdir(parents=True, exist_ok=True)

VIDEO_EXTS = {
    ".mp4",
    ".mkv",
    ".mov",
    ".avi",
    ".webm",
    ".m4v",
    ".ts",
    ".flv",
    ".wmv",
    ".mpeg",
    ".mpg",
    ".3gp",
    ".m2ts",
    ".ogv",
}
PDF_EXTS = {".pdf"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}
NON_LESSON_EXTS = {
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
    ".gif",
    ".bmp",
    ".txt",
    ".zip",
    ".rar",
    ".7z",
    ".tar",
    ".gz",
    ".doc",
    ".docx",
    ".xls",
    ".xlsx",
    ".ppt",
    ".pptx",
    ".html",
    ".htm",
    ".json",
    ".xml",
    ".csv",
    ".py",
    ".exe",
    ".apk",
    ".mp3",
    ".ogg",
    ".wav",
    ".m4a",
}

LOTE_ENCAMINHAMENTO_ORG = 100
LIMITE_NOVAS_MENSAGENS_ORG: Optional[int] = None

# Ritmo padrão pré-ajustado no script (seguro contra FloodWait/ban e rápido na organização)
ORG_DEFAULT_BATCH_SIZE = 25
ORG_DEFAULT_SEND_DELAY = 0.35
ORG_DEFAULT_BATCH_PAUSE = 2.5

FORUM_USES_PEER = "peer" in inspect.signature(GetForumTopics.__init__).parameters
CREATE_TOPIC_SIG_PARAMS = inspect.signature(CreateForumTopic.__init__).parameters
CREATE_TOPIC_USES_PEER = "peer" in CREATE_TOPIC_SIG_PARAMS
CREATE_TOPIC_NEEDS_RANDOM_ID = "random_id" in CREATE_TOPIC_SIG_PARAMS

CHANNEL_LIKE_TYPES = tuple(
    t
    for t in (
        getattr(enums.ChatType, "CHANNEL", None),
        getattr(enums.ChatType, "SUPERGROUP", None),
        getattr(enums.ChatType, "FORUM", None),
    )
    if t is not None
)

SPEED_PROFILES = {
    "seguro": {"connections": 2, "delay": 2.2, "batch": 12, "batch_pause": 6.0},
    "equilibrado": {"connections": 4, "delay": 1.0, "batch": 25, "batch_pause": 4.0},
    "turbo": {"connections": 6, "delay": 0.4, "batch": 45, "batch_pause": 3.0},
}

DEFAULT_PRESETS = [
    {
        "id": "didatico_modular",
        "nome": "Didático Modular",
        "enviar_nome_subpasta_antes": True,
        "pasta_icon": "📂",
        "pasta_template": "{icon} **{pasta}**\n━━━━━━━━━━━━━━━",
        "pasta_block_format": "none",
        "usar_figurinha_invisivel": True,
        "figurinha_posicao": "antes",
        "sticker_modo": "auto",
        "sticker_altura": 120,
        "sticker_ref": "",
        "video_icon": "🎬",
        "video_template": "{icon} **{indice:02d} — {nome}**\n⏱ {duracao} • 📐 {resolucao}",
        "video_block_format": "none",
        "pdf_icon": "📄",
        "pdf_template": "{icon} **{indice:02d} — {nome}** (PDF • {tamanho})",
        "pdf_block_format": "none",
        "outros_icon": "📎",
        "outros_template": "{icon} **{nome}** ({tamanho})",
        "outros_block_format": "none",
    },
    {
        "id": "limpo_minimalista",
        "nome": "Limpo Minimalista",
        "enviar_nome_subpasta_antes": True,
        "pasta_icon": "▸",
        "pasta_template": "{icon} **{pasta}**",
        "pasta_block_format": "none",
        "usar_figurinha_invisivel": False,
        "figurinha_posicao": "antes",
        "sticker_modo": "auto",
        "sticker_altura": 100,
        "sticker_ref": "",
        "video_icon": "▶",
        "video_template": "{icon} {nome}",
        "video_block_format": "none",
        "pdf_icon": "📑",
        "pdf_template": "{icon} {nome}",
        "pdf_block_format": "none",
        "outros_icon": "📎",
        "outros_template": "{icon} {nome}",
        "outros_block_format": "none",
    },
]

logging.basicConfig(
    filename=str(LOG_FILE),
    level=logging.WARNING,
    format="%(asctime)s [%(levelname)s] %(message)s",
)


# ======================== UTILITÁRIOS ========================


class _NamedBinaryStream:
    """Wrapper de arquivo binário com .name gravável sem mutar _io.BufferedReader."""

    def __init__(self, fp, name: str):
        self._fp = fp
        self._name = str(name)

    @property
    def name(self) -> str:
        return self._name

    @name.setter
    def name(self, value: str):
        self._name = str(value)

    def read(self, size: int = -1):
        return self._fp.read(size)

    def seek(self, offset: int, whence: int = 0):
        return self._fp.seek(offset, whence)

    def tell(self):
        return self._fp.tell()

    def readable(self):
        return True

    def seekable(self):
        return self._fp.seekable()

    def close(self):
        return self._fp.close()

    def __enter__(self):
        self._fp.__enter__()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        return self._fp.__exit__(exc_type, exc_val, exc_tb)


def natural_sort_key(texto: str):
    return [
        int(tok) if tok.isdigit() else tok.lower()
        for tok in re.split(r"(\d+)", str(texto or ""))
    ]


def formatar_tamanho(n_bytes: int) -> str:
    valor = float(max(0, int(n_bytes or 0)))
    for unidade in ("B", "KB", "MB", "GB", "TB"):
        if valor < 1024.0 or unidade == "TB":
            return f"{valor:.2f} {unidade}"
        valor /= 1024.0
    return f"{valor:.2f} TB"


def formatar_duracao(segundos: float) -> str:
    s = max(0, int(round(segundos or 0)))
    h, resto = divmod(s, 3600)
    m, seg = divmod(resto, 60)
    return f"{h:02d}:{m:02d}:{seg:02d}" if h else f"{m:02d}:{seg:02d}"


def _texto_canonico(texto: str) -> str:
    decomp = unicodedata.normalize("NFKD", texto or "")
    sem_acentos = "".join(ch for ch in decomp if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]+", " ", sem_acentos.lower()).strip()


def _normalizar_nome_arquivo(nome: str) -> Tuple[str, str, str]:
    limpo = (nome or "").strip()
    limpo = re.sub(r"^reproc_\d+_", "", limpo, flags=re.IGNORECASE)
    limpo = re.sub(r"\.part\d+$", "", limpo, flags=re.IGNORECASE)
    p = Path(limpo)
    return limpo.lower(), p.stem.strip().lower(), _texto_canonico(p.stem)


def _categoria_ext(ext: str) -> str:
    ext = (ext or "").lower()
    if ext in VIDEO_EXTS:
        return "video"
    if ext in PDF_EXTS:
        return "pdf"
    if ext in IMAGE_EXTS:
        return "image"
    return "other"


def eh_pdf_ou_mp4_path(caminho: str) -> bool:
    ext = Path(caminho or "").suffix.lower()
    return ext in PDF_EXTS or ext in VIDEO_EXTS


def _ext_real_arquivo(file_name: Optional[str]) -> str:
    """Extrai apenas extensões reais (evita confundir '01. Aula' com extensão '. aula')."""
    if not file_name:
        return ""
    limpo = str(file_name).strip()
    suf = Path(limpo).suffix.lower()
    if suf and re.fullmatch(r"\.[a-z0-9]{1,5}", suf):
        return suf
    m = re.search(
        r"\.(pdf|mp4|mkv|mov|avi|webm|m4v|ts|flv|wmv|mpeg|mpg|3gp|m2ts|ogv)\b",
        limpo,
        re.IGNORECASE,
    )
    return f".{m.group(1).lower()}" if m else ""


def _extrair_info_midia_pyro(msg) -> Optional[dict]:
    if not msg or getattr(msg, "sticker", None):
        return None
    media_enum = str(getattr(msg, "media", "") or "").lower()
    for attr in ("video", "document", "animation", "video_note", "audio", "photo", "voice"):
        media_obj = getattr(msg, attr, None)
        if not media_obj:
            continue

        file_name = getattr(media_obj, "file_name", None)
        file_size = int(getattr(media_obj, "file_size", 0) or 0)
        mime_type = (getattr(media_obj, "mime_type", "") or "").lower()
        file_id = getattr(media_obj, "file_id", None)
        ext = _ext_real_arquivo(file_name)
        has_thumb = bool(
            getattr(media_obj, "thumbs", None) or getattr(media_obj, "thumbnail", None)
        )

        is_video = (
            attr in ("video", "video_note")
            or (
                attr == "animation"
                and (mime_type.startswith("video/") or ext in VIDEO_EXTS or not ext)
            )
            or ext in VIDEO_EXTS
            or mime_type.startswith("video/")
            or mime_type
            in (
                "application/mp4",
                "application/x-matroska",
                "application/vnd.apple.mpegurl",
            )
            or (attr == "document" and "video" in media_enum)
        )
        is_pdf = ext == ".pdf" or mime_type == "application/pdf"

        # Trata vídeos enviados como documento genérico (sem extensão ou octet-stream)
        if (
            not is_video
            and not is_pdf
            and attr == "document"
            and mime_type in ("", "application/octet-stream", "binary/octet-stream")
            and ext not in NON_LESSON_EXTS
            and (has_thumb or file_size >= 1 * 1024 * 1024)
        ):
            is_video = True

        if not ext:
            if attr == "photo":
                ext = ".jpg"
            elif is_video:
                ext = ".mp4"
            elif is_pdf:
                ext = ".pdf"

        return {
            "kind": attr,
            "name": file_name,
            "size": file_size,
            "mime": mime_type,
            "ext": ext,
            "file_id": file_id,
            "is_video": is_video,
            "is_pdf": is_pdf,
        }
    return None


def eh_pdf_ou_mp4_msg(msg) -> bool:
    info = _extrair_info_midia_pyro(msg)
    if not info:
        return False
    return bool(info["is_video"] or info["is_pdf"])


def _filtrar_kwargs_assinatura(fn, kwargs: dict) -> dict:
    """Mantém apenas argumentos aceitos pelo método do Pyrogram instalado (adapta thumb/thumbnail)."""
    try:
        sig = inspect.signature(fn)
    except Exception:
        return dict(kwargs)

    params = sig.parameters
    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    resultado = {}
    for k, v in kwargs.items():
        if k in params or has_var_kw:
            resultado[k] = v
        elif k == "thumb" and "thumbnail" in params:
            resultado["thumbnail"] = v
        elif k == "thumbnail" and "thumb" in params:
            resultado["thumb"] = v
    return resultado


def _aplicar_bloco_html(texto: str, fmt: str = "none") -> str:
    txt = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", texto or "")
    if not txt or not fmt or fmt == "none":
        return txt
    if fmt == "blockquote-expandable":
        return f"<blockquote expandable>{txt}</blockquote>"
    return f"<{fmt}>{txt}</{fmt}>"


_SAFE_TG_HTML_RE = re.compile(
    r"</?(?:b|strong|i|em|u|ins|s|strike|del|code|pre|blockquote(?:\s+expandable)?|tg-spoiler|a(?:\s+href=\"[^\"]+\")?)\s*>",
    re.IGNORECASE,
)
TEXT_MSG_EXTS = {".txt", ".md", ".rtf", ".nfo"}


def _texto_personalizado_para_html(texto: str, block_format: str = "none") -> str:
    """
    Converte texto editado pelo usuário em HTML seguro do Telegram:
    - Suporta **negrito**, __itálico__ e tags HTML válidas do Telegram (<b>, <i>, <code>, <blockquote>, <a>).
    - Escapa caracteres especiais (&, <, >) fora das tags válidas para evitar falhas de parse.
    """
    raw = str(texto or "").strip()
    if not raw:
        return ""
    tokens: List[str] = []

    def _stash(m):
        tokens.append(m.group(0))
        return f"\x00TGHTML{len(tokens) - 1}\x00"

    protegido = _SAFE_TG_HTML_RE.sub(_stash, raw)
    escapado = _html.escape(protegido)
    escapado = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", escapado, flags=re.DOTALL)
    escapado = re.sub(r"__(.+?)__", r"<i>\1</i>", escapado, flags=re.DOTALL)
    for idx, tag in enumerate(tokens):
        escapado = escapado.replace(f"\x00TGHTML{idx}\x00", tag)
    return _aplicar_bloco_html(escapado, block_format)


def _render_placeholders_texto(tpl: str, vars_map: dict) -> str:
    txt = str(tpl or "")
    for k, v in (vars_map or {}).items():
        val = "" if v is None else str(v)
        txt = txt.replace("{" + str(k) + "}", val)
    txt = re.sub(r"\{indice:02d\}", f"{int(vars_map.get('indice', 0) or 0):02d}", txt)
    return txt


def _montar_msg_e_legenda_personalizada(
    texto_base: str,
    nome_item: str,
    caption_mode: str = "caption",
    include_filename: bool = True,
    footer: str = "",
    block_format: str = "none",
) -> Tuple[str, str]:
    """
    Retorna (mensagem_separada_html, legenda_arquivo_html) conforme a preferência do usuário:
      - caption: texto na legenda do arquivo / .mp4 (se >1024 chars, envia o texto completo acima e o nome na legenda)
      - separate_before: envia o texto como mensagem separada antes do arquivo (arquivo vai limpo)
      - both: envia o texto como mensagem separada + mantém o respectivo nome na legenda do arquivo / .mp4
    """
    modo = (caption_mode or "caption").strip().lower()
    corpo = str(texto_base or "").strip()
    nome_limpo = str(nome_item or "").strip()

    if include_filename and nome_limpo:
        if not corpo:
            corpo = f"**{nome_limpo}**"
        elif nome_limpo.lower() not in corpo.lower():
            corpo = f"**{nome_limpo}**\n{corpo}"

    rodape = str(footer or "").strip()
    if rodape:
        corpo = f"{corpo}\n\n{rodape}" if corpo else rodape

    html_final = _texto_personalizado_para_html(corpo, block_format)
    legenda_nome = f"<b>{_html.escape(nome_limpo)}</b>" if nome_limpo else ""

    if modo == "separate_before":
        return html_final, ""
    if modo == "both":
        return html_final, legenda_nome
    if len(html_final) > 1024:
        return html_final, legenda_nome
    return "", html_final


def _montar_capa_html(cover_cfg: dict, hashes_texto: str, hash_fmt: str) -> str:
    """Monta a legenda da capa permitindo texto antes das #, as # e texto depois."""
    partes: List[str] = []

    before_txt = (cover_cfg.get("before_text") or "").strip()
    use_before = cover_cfg.get("use_before_text")
    if (use_before is True or (use_before is None and bool(before_txt))) and before_txt:
        before_fmt = cover_cfg.get(
            "before_text_block_format",
            cover_cfg.get("text_block_format", "none"),
        )
        partes.append(_aplicar_bloco_html(before_txt, before_fmt))

    if (hashes_texto or "").strip():
        partes.append(_aplicar_bloco_html(hashes_texto.strip(), hash_fmt))

    after_txt = (cover_cfg.get("text") or "").strip()
    if cover_cfg.get("use_text") and after_txt:
        partes.append(
            _aplicar_bloco_html(after_txt, cover_cfg.get("text_block_format", "none"))
        )

    return "\n\n".join(p for p in partes if p.strip())


def _render_template_html(template: str, variaveis: dict, block_fmt: str = "none") -> str:
    def _sub(match):
        chave = match.group(1)
        espec = match.group(2)
        val = variaveis.get(chave, match.group(0))
        if espec:
            try:
                return format(val, espec)
            except Exception:
                return str(val)
        return str(val)

    preenchido = re.sub(r"\{(\w+)(?::([^}]+))?\}", _sub, template or "")
    return _aplicar_bloco_html(preenchido, block_fmt)


def detectar_encoder() -> str:
    if not shutil.which("ffmpeg"):
        return "Sem FFmpeg"
    try:
        out = subprocess.check_output(
            ["ffmpeg", "-hide_banner", "-encoders"],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
        )
        if "h264_nvenc" in out:
            return "NVENC (GPU)"
        return "CPU (FFmpeg)"
    except Exception:
        return "FFmpeg"


def limpar_temporarios():
    for item in TEMP_DIR.glob("*"):
        try:
            if item.is_file():
                item.unlink()
        except Exception:
            pass


def criar_status_limpo(phase: str = "idle") -> dict:
    return {
        "running": False,
        "current_file": "",
        "phase": phase,
        "file_pct": 0.0,
        "speed_mb": 0.0,
        "done": 0,
        "skipped": 0,
        "failed": 0,
        "total": 0,
    }


def _link_mensagem(chat_obj, msg_id: int) -> str:
    uname = getattr(chat_obj, "username", None)
    if uname:
        return f"https://t.me/{uname}/{msg_id}"
    cid = str(getattr(chat_obj, "id", 0))
    if cid.startswith("-100"):
        cid = cid[4:]
    elif cid.startswith("-"):
        cid = cid[1:]
    return f"https://t.me/c/{cid}/{msg_id}"


def _thread_kwargs(method, topic_id: Optional[int]) -> dict:
    if topic_id is None:
        return {}
    tid = int(topic_id)
    if tid <= 0:
        return {}
    sig = inspect.signature(method).parameters
    if "message_thread_id" in sig:
        return {"message_thread_id": tid}
    if "reply_to_message_id" in sig:
        return {"reply_to_message_id": tid}
    return {}


def _chat_id_from_raw(raw_chat) -> int:
    cid = int(getattr(raw_chat, "id", 0))
    cls_name = type(raw_chat).__name__.lower()
    if "channel" in cls_name:
        return int(f"-100{cid}")
    return -cid if cid > 0 else cid


def _build_pyro_client(
    session_name: str,
    api_id: int,
    api_hash: str,
    bot_token: Optional[str] = None,
    parallel_conns: int = 2,
    in_memory: bool = False,
) -> Client:
    kwargs = {
        "name": session_name,
        "api_id": int(api_id),
        "api_hash": str(api_hash),
        "workdir": str(SESSIONS_DIR),
        "no_updates": True,
        "in_memory": in_memory,
    }
    if bot_token:
        kwargs["bot_token"] = str(bot_token)
    return Client(**kwargs)


async def _garantir_me_pyro(client: Client):
    if not getattr(client, "is_connected", False):
        await asyncio.wait_for(client.start(), timeout=20.0)
    if getattr(client, "me", None) is None:
        try:
            await asyncio.wait_for(client.get_me(), timeout=10.0)
        except Exception:
            pass


# ======================== CONFIGURAÇÃO JSON ========================


def carregar_config() -> dict:
    padrao = {
        "api_id": "",
        "api_hash": "",
        "session_name": "conta_principal",
        "ghost_mode": True,
        "use_progress_db": True,
        "enable_tables": True,
        "enable_topics": True,
        "tag_style": "letras000",
        "tag_prefix": "AA",
        "pin_general_table": True,
        "tag_blockquote": True,
        "active_preset_id": DEFAULT_PRESETS[0]["id"],
        "presets": json.loads(json.dumps(DEFAULT_PRESETS)),
        "bots": [],
        "gdrive": {
            "client_id": "",
            "client_secret": "",
            "api_key": "",
            "redirect_uri": "http://127.0.0.1:8080/api/gdrive/oauth/callback",
        },
        "update": {
            "check_url": APP_DEFAULT_UPDATE_URL,
            "auto_check": True,
            "dismissed_version": "",
        },
    }
    if CONFIG_FILE.is_file():
        try:
            dados = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            padrao.update(dados)
        except Exception:
            pass
    if not isinstance(padrao.get("update"), dict):
        padrao["update"] = {
            "check_url": APP_DEFAULT_UPDATE_URL,
            "auto_check": True,
            "dismissed_version": "",
        }
    else:
        padrao["update"].setdefault("check_url", APP_DEFAULT_UPDATE_URL)
        padrao["update"].setdefault("auto_check", True)
        padrao["update"].setdefault("dismissed_version", "")
    if not padrao.get("presets"):
        padrao["presets"] = json.loads(json.dumps(DEFAULT_PRESETS))
        padrao["active_preset_id"] = DEFAULT_PRESETS[0]["id"]
    return padrao


def salvar_config(cfg: dict):
    tmp = CONFIG_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(CONFIG_FILE)


# ======================== BANCO DE PROGRESSO (SQLITE) ========================


class ProgressDB:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA busy_timeout = 15000;")
        self.conn.execute("PRAGMA journal_mode = DELETE;")
        self.conn.execute("PRAGMA synchronous = NORMAL;")
        self.conn.execute("PRAGMA temp_store = MEMORY;")
        self._init_schema()

    def _init_schema(self):
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS uploads (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                dest_id INTEGER NOT NULL,
                rel_path TEXT NOT NULL,
                file_size INTEGER DEFAULT 0,
                msg_id INTEGER DEFAULT 0,
                topic_id INTEGER,
                module_key TEXT DEFAULT '',
                module_title TEXT DEFAULT '',
                lesson_tag TEXT DEFAULT '',
                seq_order INTEGER DEFAULT 0,
                created_at REAL DEFAULT 0,
                UNIQUE(dest_id, rel_path)
            );
            CREATE TABLE IF NOT EXISTS topics (
                dest_id INTEGER NOT NULL,
                topic_name TEXT NOT NULL,
                topic_id INTEGER NOT NULL,
                PRIMARY KEY(dest_id, topic_name)
            );
            CREATE INDEX IF NOT EXISTS idx_uploads_dest ON uploads(dest_id);
            """
        )
        self.conn.commit()

    def ja_enviado(self, dest_id: int, rel_path: str) -> Optional[dict]:
        row = self.conn.execute(
            "SELECT * FROM uploads WHERE dest_id = ? AND rel_path = ?",
            (int(dest_id), rel_path),
        ).fetchone()
        return dict(row) if row else None

    def registrar_upload(
        self,
        dest_id: int,
        rel_path: str,
        file_size: int,
        msg_id: int,
        topic_id: Optional[int],
        module_key: str,
        module_title: str,
        lesson_tag: str,
        seq_order: int,
        commit: bool = True,
    ):
        self.conn.execute(
            """
            INSERT INTO uploads (
                dest_id, rel_path, file_size, msg_id, topic_id,
                module_key, module_title, lesson_tag, seq_order, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(dest_id, rel_path) DO UPDATE SET
                file_size = excluded.file_size,
                msg_id = excluded.msg_id,
                topic_id = excluded.topic_id,
                module_key = excluded.module_key,
                module_title = excluded.module_title,
                lesson_tag = excluded.lesson_tag,
                seq_order = excluded.seq_order
            """,
            (
                int(dest_id),
                rel_path,
                int(file_size or 0),
                int(msg_id or 0),
                topic_id,
                module_key or "",
                module_title or "",
                lesson_tag or "",
                int(seq_order),
                time.time(),
            ),
        )
        if commit:
            self.conn.commit()

    def registrar_lote(self, registros: List[tuple]):
        if not registros:
            return
        self.conn.executemany(
            """
            INSERT INTO uploads (
                dest_id, rel_path, file_size, msg_id, topic_id,
                module_key, module_title, lesson_tag, seq_order, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(dest_id, rel_path) DO UPDATE SET
                file_size = excluded.file_size,
                msg_id = excluded.msg_id,
                topic_id = excluded.topic_id,
                module_key = excluded.module_key,
                module_title = excluded.module_title,
                lesson_tag = excluded.lesson_tag,
                seq_order = excluded.seq_order
            """,
            registros,
        )
        self.conn.commit()

    def obter_topico(self, dest_id: int, topic_name: str) -> Optional[int]:
        row = self.conn.execute(
            "SELECT topic_id FROM topics WHERE dest_id = ? AND lower(topic_name) = lower(?)",
            (int(dest_id), topic_name),
        ).fetchone()
        return int(row["topic_id"]) if row else None

    def salvar_topico(self, dest_id: int, topic_name: str, topic_id: int):
        self.conn.execute(
            """
            INSERT INTO topics (dest_id, topic_name, topic_id)
            VALUES (?, ?, ?)
            ON CONFLICT(dest_id, topic_name) DO UPDATE SET topic_id = excluded.topic_id
            """,
            (int(dest_id), topic_name, int(topic_id)),
        )
        self.conn.commit()

    def listar_uploads_por_destino(self, dest_id: int) -> List[dict]:
        rows = self.conn.execute(
            "SELECT * FROM uploads WHERE dest_id = ? ORDER BY seq_order ASC, msg_id ASC",
            (int(dest_id),),
        ).fetchall()
        return [dict(r) for r in rows]

    def stats(self) -> dict:
        u = self.conn.execute("SELECT COUNT(*) FROM uploads").fetchone()[0]
        t = self.conn.execute("SELECT COUNT(*) FROM topics").fetchone()[0]
        return {"uploads": int(u), "topics": int(t)}

    def limpar(self):
        self.conn.execute("DELETE FROM uploads")
        self.conn.execute("DELETE FROM topics")
        self.conn.commit()

    def close(self):
        try:
            self.conn.close()
        except Exception:
            pass


# ======================== MODO FANTASMA & ANTI-BAN ========================


class GhostManager:
    def __init__(self, client: Client, enabled: bool = True):
        self.client = client
        self.enabled = enabled
        self._last_ts = 0.0

    async def forcar_offline(self):
        if not self.enabled or not getattr(self.client, "is_connected", False):
            return
        agora = time.monotonic()
        if agora - self._last_ts < 4.0:
            return
        self._last_ts = agora
        try:
            await asyncio.wait_for(
                self.client.invoke(UpdateStatus(offline=True)), timeout=4.0
            )
        except Exception:
            pass


class AntiBanManager:
    def __init__(self, profile: dict, log_fn, cancel_event: asyncio.Event):
        self.delay = float(profile.get("delay", 1.0))
        self.batch = int(profile.get("batch", 25))
        self.batch_pause = float(profile.get("batch_pause", 4.0))
        self.log = log_fn
        self.cancel_event = cancel_event
        self.contador = 0

    async def aguardar(self):
        self.contador += 1
        espera = self.batch_pause if (self.contador % self.batch == 0) else self.delay
        if espera <= 0:
            return
        fim = time.monotonic() + espera
        while time.monotonic() < fim:
            if self.cancel_event.is_set():
                raise asyncio.CancelledError()
            await asyncio.sleep(min(0.25, max(0.0, fim - time.monotonic())))


class OrganizeRateLimiter:
    """
    Controlador de ritmo para organização de tópicos:
    combina boa vazão por bloco com pausas seguras e recuo automático
    quando o Telegram sinaliza FloodWait ou pressão de rede.
    """

    def __init__(
        self,
        batch_size: int,
        base_delay: float,
        batch_pause: float,
        log_fn,
        cancel_event: asyncio.Event,
    ):
        self.batch_size = max(5, min(100, int(batch_size or ORG_DEFAULT_BATCH_SIZE)))
        self.base_delay = max(
            0.08,
            min(5.0, float(base_delay if base_delay is not None else ORG_DEFAULT_SEND_DELAY)),
        )
        self.batch_pause = max(
            0.5,
            min(
                30.0,
                float(batch_pause if batch_pause is not None else ORG_DEFAULT_BATCH_PAUSE),
            ),
        )
        self.log = log_fn
        self.cancel_event = cancel_event
        self.count = 0
        self._penalty_factor = 1.0

    def registrar_floodwait(self, wait_seconds: int):
        incremento = 0.35 if wait_seconds <= 15 else 0.65
        self._penalty_factor = min(2.5, round(self._penalty_factor + incremento, 2))

    def aliviar_pressao(self):
        if self._penalty_factor > 1.0:
            self._penalty_factor = max(1.0, round(self._penalty_factor - 0.1, 2))

    async def dormir(self, segundos: float):
        if segundos <= 0:
            return
        fim = time.monotonic() + segundos
        while time.monotonic() < fim:
            if self.cancel_event.is_set():
                raise asyncio.CancelledError()
            await asyncio.sleep(min(0.2, max(0.0, fim - time.monotonic())))

    async def passo(self, peso: int = 1):
        self.count += max(1, int(peso))
        if self.count % self.batch_size == 0:
            pausa = round(self.batch_pause * self._penalty_factor, 2)
            self.log(
                f"Rajada de {self.batch_size} concluída — respiro de {pausa:.1f}s...",
                "info",
            )
            await self.dormir(pausa)
        else:
            atraso = round(self.base_delay * self._penalty_factor, 3)
            await self.dormir(atraso)


# ======================== POOL DE ENVIO PYROGRAM ========================


class PyrogramWorkerPool:
    """
    Gerencia trabalhadores Pyrogram (bots em rotação + conta principal)
    com fallback automático para a conta principal caso algum bot falhe.
    """

    def __init__(self, workers: List[dict]):
        self.workers = workers
        self.bot_workers = [w for w in workers if w["is_bot"]]
        self.user_worker = next(w for w in workers if not w["is_bot"])
        self._rot_idx = 0

    def escolher_worker(self, file_size: int, limite_bot_bytes: int) -> dict:
        if self.bot_workers and file_size <= limite_bot_bytes:
            w = self.bot_workers[self._rot_idx % len(self.bot_workers)]
            self._rot_idx += 1
            return w
        return self.user_worker


# ======================== METADADOS DE VÍDEO, THUMB & FIGURINHA ========================


def inspecionar_video(caminho: Path) -> dict:
    info = {"duration": 0, "width": 0, "height": 0}
    if not shutil.which("ffprobe"):
        return info
    try:
        out = subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=width,height:format=duration",
                "-of",
                "json",
                str(caminho),
            ],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=10,
        )
        data = json.loads(out)
        streams = data.get("streams") or []
        if streams:
            info["width"] = int(streams[0].get("width") or 0)
            info["height"] = int(streams[0].get("height") or 0)
        fmt = data.get("format") or {}
        if fmt.get("duration"):
            info["duration"] = int(float(fmt["duration"]))
    except Exception:
        pass
    return info


def _imagem_valida(caminho: Optional[Path]) -> bool:
    if not caminho or not caminho.is_file() or caminho.stat().st_size <= 0:
        return False
    try:
        with Image.open(caminho) as im:
            im.verify()
        return True
    except Exception:
        return False


def _pil_lanczos():
    resampling = getattr(Image, "Resampling", None)
    if resampling is not None and hasattr(resampling, "LANCZOS"):
        return resampling.LANCZOS
    return getattr(Image, "LANCZOS", getattr(Image, "BICUBIC", 1))


def _converter_rgb_limpo(im: Image.Image) -> Image.Image:
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in getattr(im, "info", {})):
        rgba = im.convert("RGBA")
        fundo = Image.new("RGB", rgba.size, (0, 0, 0))
        fundo.paste(rgba, mask=rgba.split()[-1])
        return fundo
    if im.mode != "RGB":
        return im.convert("RGB")
    return im.copy()


def _salvar_jpeg_max_qualidade(
    im: Image.Image,
    destino: Path,
    max_dim: int,
    max_bytes: int,
    nitidez: float = 1.0,
) -> Optional[Path]:
    try:
        work = _converter_rgb_limpo(im)
        if work.width > max_dim or work.height > max_dim:
            work.thumbnail((max_dim, max_dim), _pil_lanczos())
        if nitidez != 1.0 and ImageEnhance is not None:
            try:
                work = ImageEnhance.Sharpness(work).enhance(nitidez)
            except Exception:
                pass

        destino.parent.mkdir(parents=True, exist_ok=True)
        for q in (98, 95, 92, 88, 85, 80, 75):
            try:
                work.save(
                    destino,
                    "JPEG",
                    quality=q,
                    subsampling=0,
                    optimize=True,
                    progressive=False,
                )
            except TypeError:
                work.save(destino, "JPEG", quality=q)
            if destino.is_file() and destino.stat().st_size <= max_bytes:
                break

        return destino if _imagem_valida(destino) else None
    except Exception:
        return None


def _extrair_frame_png_lossless(video_path: Path, segundo: int, destino_png: Path) -> Optional[Path]:
    if not shutil.which("ffmpeg"):
        return None
    sec_inicial = max(0, int(segundo))
    tentativas = [sec_inicial] if sec_inicial == 0 else [sec_inicial, 0]
    for sec in tentativas:
        try:
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-ss",
                    str(sec),
                    "-i",
                    str(video_path),
                    "-frames:v",
                    "1",
                    "-vf",
                    f"scale='min({COVER_MAX_DIM},iw)':-2:flags=lanczos",
                    "-compression_level",
                    "3",
                    str(destino_png),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=20,
                check=False,
            )
            if _imagem_valida(destino_png):
                return destino_png
        except Exception:
            pass
    return None


def preparar_imagem_capa_hd(origem: Path, destino_hd: Path) -> Optional[Path]:
    try:
        with Image.open(origem) as im:
            return _salvar_jpeg_max_qualidade(
                im,
                destino_hd,
                max_dim=COVER_MAX_DIM,
                max_bytes=COVER_MAX_BYTES,
                nitidez=1.05,
            )
    except Exception:
        return None


def preparar_imagem_thumb(origem: Path, destino: Path) -> Optional[Path]:
    try:
        with Image.open(origem) as im:
            return _salvar_jpeg_max_qualidade(
                im,
                destino,
                max_dim=THUMB_MAX_DIM,
                max_bytes=THUMB_MAX_BYTES,
                nitidez=1.12,
            )
    except Exception:
        return None


def preparar_imagem_capa_pdf_quadrada(origem: Path, destino: Path) -> Optional[Path]:
    """
    Prepara capa quadrada (1:1, 320x320) em máxima qualidade para PDFs no Telegram:
    recorte central quadrado sem distorção + LANCZOS + nitidez 1.12 + JPEG 4:4:4 Q98 (<= 195 KB).
    """
    try:
        with Image.open(origem) as im:
            work = _converter_rgb_limpo(im)
            w, h = work.size
            lado = min(w, h)
            if w != h and lado > 0:
                left = (w - lado) // 2
                top = (h - lado) // 2
                work = work.crop((left, top, left + lado, top + lado))
            if work.width != THUMB_MAX_DIM or work.height != THUMB_MAX_DIM:
                work = work.resize((THUMB_MAX_DIM, THUMB_MAX_DIM), _pil_lanczos())
            return _salvar_jpeg_max_qualidade(
                work,
                destino,
                max_dim=THUMB_MAX_DIM,
                max_bytes=THUMB_MAX_BYTES,
                nitidez=1.12,
            )
    except Exception:
        return None


def extrair_frame_video_hd(
    video_path: Path,
    segundo: int,
    destino_hd: Path,
    destino_thumb: Path,
) -> Tuple[Optional[Path], Optional[Path]]:
    png_tmp = TEMP_DIR / f"frame_hd_{secrets.token_hex(4)}.png"
    try:
        frame = _extrair_frame_png_lossless(video_path, segundo, png_tmp)
        if not frame:
            return None, None
        cover_ok = preparar_imagem_capa_hd(frame, destino_hd)
        thumb_ok = preparar_imagem_thumb(frame, destino_thumb)
        return cover_ok, thumb_ok
    finally:
        if png_tmp.is_file():
            try:
                png_tmp.unlink()
            except Exception:
                pass


def extrair_frame_video(video_path: Path, segundo: int, destino: Path) -> Optional[Path]:
    png_tmp = TEMP_DIR / f"frame_th_{secrets.token_hex(4)}.png"
    try:
        frame = _extrair_frame_png_lossless(video_path, segundo, png_tmp)
        if not frame:
            return None
        return preparar_imagem_thumb(frame, destino)
    finally:
        if png_tmp.is_file():
            try:
                png_tmp.unlink()
            except Exception:
                pass


def gerar_figurinha_invisivel(altura: int = 120) -> Path:
    alt = max(32, min(512, int(altura or 120)))
    destino = TEMP_DIR / f"invisible_sticker_{alt}.webp"
    if not destino.is_file():
        img = Image.new("RGBA", (512, alt), (0, 0, 0, 0))
        img.save(destino, "WEBP", lossless=True)
    return destino


async def _preparar_thumb_fixa(params: dict) -> dict:
    modo = params.get("thumb_mode", "video_auto")
    segundo = int(params.get("thumb_second", 5) or 5)
    raw_path = (params.get("thumb_path") or "").strip().strip('"')
    fixed_path: Optional[Path] = None
    fixed_cover_path: Optional[Path] = None

    if modo == "imagem" and raw_path:
        p = Path(raw_path).expanduser()
        if p.is_file():
            fixed_cover_path = await asyncio.to_thread(
                preparar_imagem_capa_hd, p, TEMP_DIR / "fixed_cover_hd.jpg"
            )
            fixed_path = await asyncio.to_thread(
                preparar_imagem_thumb, p, TEMP_DIR / "fixed_thumb.jpg"
            )
    elif modo == "video_fixo" and raw_path:
        p = Path(raw_path).expanduser()
        if p.is_file():
            fixed_cover_path, fixed_path = await asyncio.to_thread(
                extrair_frame_video_hd,
                p,
                segundo,
                TEMP_DIR / "fixed_video_cover_hd.jpg",
                TEMP_DIR / "fixed_video_thumb.jpg",
            )

    return {
        "mode": modo,
        "second": segundo,
        "fixed_path": fixed_path,
        "fixed_cover_path": fixed_cover_path,
    }


# ======================== ESTADO DA APLICAÇÃO ========================


class AppState:
    def __init__(self):
        self.cfg = carregar_config()
        self.encoder = detectar_encoder()
        self.tokens: set = set()
        self.ws_clients: set = set()
        self._bg_tasks: set = set()
        self.logs: List[dict] = []
        self.user_client: Optional[Client] = None
        self.pending_auth_client: Optional[Client] = None
        self.pending_phone: str = ""
        self.pending_phone_code_hash: str = ""
        self.ghost: Optional[GhostManager] = None
        self.account_info: Optional[dict] = None
        self.upload_task: Optional[asyncio.Task] = None
        self.cancel_event = asyncio.Event()
        self.active_run_id = 0
        self.upload_status = criar_status_limpo("idle")
        self._last_status_emit = 0.0
        self.gdrive_oauth_states: Dict[str, float] = {}
        self.gdrive_last_scan: Optional[dict] = None
        self.gdrive_queue: List[dict] = []
        self.gdrive_queue_running: bool = False
        self._avatar_file_id: Optional[str] = None
        self._avatar_path: Optional[Path] = None
        self._update_cache: Optional[dict] = None
        self._update_cache_ts: float = 0.0
        self._update_cache_url: str = ""
        self._user_client_lock: Optional[asyncio.Lock] = None
        self._main_loop: Optional[asyncio.AbstractEventLoop] = None

    def _schedule_bg(self, coro):
        try:
            loop = asyncio.get_running_loop()
            self._main_loop = loop
        except RuntimeError:
            main_loop = self._main_loop
            if main_loop is not None and not main_loop.is_closed():
                try:
                    main_loop.call_soon_threadsafe(self._schedule_bg, coro)
                    return
                except Exception:
                    pass
            coro.close()
            return
        task = loop.create_task(coro)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    def emit(self, ev_type: str, data, force: bool = False):
        if ev_type == "status" and not force:
            agora = time.monotonic()
            if agora - self._last_status_emit < 0.25:
                return
            self._last_status_emit = agora
        if not self.ws_clients:
            return
        payload = json.dumps({"type": ev_type, "data": data}, ensure_ascii=False)
        for ws in list(self.ws_clients):
            if ws.closed:
                self.ws_clients.discard(ws)
                continue
            self._schedule_bg(self._safe_ws_send(ws, payload))

    async def _safe_ws_send(self, ws: web.WebSocketResponse, payload: str):
        try:
            await ws.send_str(payload)
        except Exception:
            self.ws_clients.discard(ws)

    def log(self, msg: str, level: str = "info"):
        item = {"msg": msg, "level": level}
        self.logs.append(item)
        if len(self.logs) > 200:
            self.logs = self.logs[-150:]
        self.emit("log", item, force=True)

    async def garantir_user_client(self, parallel_conns: int = 2) -> Client:
        if self._user_client_lock is None:
            self._user_client_lock = asyncio.Lock()
        async with self._user_client_lock:
            if self.user_client and getattr(self.user_client, "is_connected", False):
                try:
                    await asyncio.wait_for(self.user_client.get_me(), timeout=10.0)
                    return self.user_client
                except Exception:
                    try:
                        await self.user_client.stop()
                    except Exception:
                        pass
                    self.user_client = None

            api_id = self.cfg.get("api_id")
            api_hash = self.cfg.get("api_hash")
            session_name = self.cfg.get("session_name") or "conta_principal"
            if not api_id or not api_hash:
                raise RuntimeError("Conta Telegram não configurada.")

            session_file = SESSIONS_DIR / f"{session_name}.session"
            if not session_file.is_file():
                raise RuntimeError(
                    "Sessão Pyrogram não encontrada. Faça login novamente na aba Conta."
                )

            self.user_client = _build_pyro_client(
                session_name=session_name,
                api_id=int(api_id),
                api_hash=str(api_hash),
                parallel_conns=parallel_conns,
            )
            await asyncio.wait_for(self.user_client.start(), timeout=25.0)
            self.ghost = GhostManager(
                self.user_client, bool(self.cfg.get("ghost_mode", True))
            )
            return self.user_client

    async def atualizar_diagnostico_conta(self) -> Optional[dict]:
        client = await self.garantir_user_client()
        me = await asyncio.wait_for(client.get_me(), timeout=15.0)
        is_premium = bool(getattr(me, "is_premium", False))
        nome = " ".join(x for x in [me.first_name, me.last_name] if x).strip() or "Usuário"
        username = f"@{me.username}" if me.username else f"ID {me.id}"

        avatar_path = SESSIONS_DIR / f"avatar_{me.id}.jpg"
        has_avatar = avatar_path.is_file() and avatar_path.stat().st_size > 0
        photo_obj = getattr(me, "photo", None)
        photo_fid = (
            getattr(photo_obj, "big_file_id", None)
            or getattr(photo_obj, "small_file_id", None)
            if photo_obj
            else None
        )
        if photo_fid and (not has_avatar or self._avatar_file_id != photo_fid):
            try:
                dl = await asyncio.wait_for(
                    client.download_media(photo_fid, file_name=str(avatar_path)),
                    timeout=15.0,
                )
                if dl and Path(dl).is_file() and Path(dl).stat().st_size > 0:
                    avatar_path = Path(dl)
                    has_avatar = True
                    self._avatar_file_id = photo_fid
                    self._avatar_path = avatar_path
            except Exception as e_av:
                logging.warning(f"Não foi possível baixar foto da conta: {e_av}")
        elif has_avatar:
            self._avatar_path = avatar_path
        else:
            self._avatar_path = None

        avatar_url = ""
        if has_avatar and avatar_path.is_file():
            avatar_url = f"/api/account/avatar?uid={me.id}&t={int(avatar_path.stat().st_mtime)}"

        self.account_info = {
            "id": me.id,
            "nome": nome,
            "username": username,
            "is_premium": is_premium,
            "max_file_bytes": (4000 if is_premium else 2000) * 1024 * 1024,
            "has_avatar": bool(has_avatar),
            "avatar_url": avatar_url,
        }
        return self.account_info


state = AppState()


# ======================== SCANNER LOCAL E TAGS ========================


def _norm_texto_busca(txt: str) -> str:
    sem_acento = "".join(
        c for c in unicodedata.normalize("NFKD", txt or "") if not unicodedata.combining(c)
    )
    return re.sub(r"\s+", " ", sem_acento).strip().lower()


def _eh_pasta_periodo(nome: str) -> bool:
    n = _norm_texto_busca(nome)
    return bool(
        re.search(
            r"^\s*\d+\s*[°ºªo]?\s*(?:semestre|sem\.?|bimestre|trimestre|periodo)\b"
            r"|\b(?:semestre|bimestre|trimestre|periodo)\s*\d+\b",
            n,
        )
    )


def _eh_pasta_materiais(nome: str) -> bool:
    n = _norm_texto_busca(nome).lstrip("_- ")
    return bool(
        re.search(
            r"\b(materiais|material|apostilas|pdfs|slides|anexos|complementares|folhinhas)\b",
            n,
        )
    )


def _detectar_frente_arquivo(
    arq: Path,
    materia: str,
    em_materiais: bool = False,
    rel_sub: str = "",
) -> Tuple[int, str]:
    """
    Detecta automaticamente a Frente (Frente 1/2/3/4, F1/F2/F3, BIO 1/2/3,
    História do Brasil/Geral, Atualidades, Literatura, Int. Texto/Gramática,
    Redação, Filosofia, Sociologia, Aulas Extras) a partir do nome do arquivo.
    """
    mat_n = _norm_texto_busca(materia)
    stem_n = _norm_texto_busca(arq.stem)
    sub_n = _norm_texto_busca(rel_sub)

    if not em_materiais and rel_sub and re.search(r"\bextra", sub_n):
        return (90, "Aulas Extras")

    # 1. História (unifica 'História do Brasil' + 'F1' e 'História Geral' + 'HG')
    if "historia" in mat_n:
        if re.search(r"\bhistoria\s+do\s+brasil\b|\bhb\b|(?:^|[\s_\-\(\[])f1(?=$|[\s_\-\)\].])|\bfrente\s*1\b", stem_n):
            return (10, "História do Brasil")
        if re.search(r"\bhistoria\s+geral\b|\bhg\b|(?:^|[\s_\-\(\[])f2(?=$|[\s_\-\)\].])|\bfrente\s*2\b", stem_n):
            return (20, "História Geral")

    # 2. Português (Literatura / Interpretação de Texto e Gramática / Redação)
    if "portugues" in mat_n:
        if re.search(r"\bliteratura\b", stem_n):
            return (10, "Literatura")
        if re.search(r"\bint(?:er)?\.?\s*(?:de\s*)?texto\b|\bgramatica\b", stem_n):
            return (20, "Interpretação de Texto e Gramática")
        if re.search(r"\bredacao\b", stem_n):
            return (30, "Redação")

    # 3. Geografia (Atualidades além de Frente 1 / Frente 2)
    if "geografia" in mat_n and re.search(r"\batualidades\b", stem_n):
        return (35, "Atualidades")

    # 4. Filosofia e Sociologia
    if "filosofia" in mat_n and "sociologia" in mat_n:
        if re.search(
            r"\bfilosofia\b|\bpre[- ]?socratic|\bsocrates\b|\bplatao\b|\baristoteles\b"
            r"|\bpatristica\b|\bescolastica\b|\bkant\b|\bnietzsche\b|\bs?chopenhauer\b"
            r"|\bshopenhauer\b|\bkierkegaard\b|\barendt\b|\bexistencialismo\b|\babsurdismo\b"
            r"|\bdescartes\b|\blocke\b|\bhume\b|\bmaquiavel\b|\brousseau\b|\bhobbes\b|\bhegel\b",
            stem_n,
        ):
            return (10, "Filosofia")
        if re.search(
            r"\bsociologia\b|\bpositivismo\b|\bdurkheim\b|\bmarx\b|\bweber\b|\bbourdieu\b"
            r"|\bbiopolitica\b|\bnecropolitica\b|\bfoucault\b|\bsergio\s+buarque\b"
            r"|\bgilberto\s+freyre\b|\bcaio\s+prado\b|\bbauman\b|\bff[- ]?fhc\b",
            stem_n,
        ):
            return (20, "Sociologia")

    # 5. Frentes numéricas (Frente 1..4, F1..F4, BIO 1..3, FIS 1..3, QUI 1..3, MAT 1..3, GEO 1..3)
    m_fr = re.search(r"\bfrente\s*([1-4])(?:\b|\d(?=$))", stem_n)
    if m_fr:
        num = int(m_fr.group(1))
        return (num, f"Frente {num}")

    m_fshort = re.search(r"(?:^|[\s_\-\(\[])f([1-4])(?=$|[\s_\-\)\].])", stem_n)
    if m_fshort:
        num = int(m_fshort.group(1))
        return (num, f"Frente {num}")

    m_mat_num = re.search(
        r"(?:^|[\s_\-\(\[])(?:bio|fis|fisica|qui|quimica|mat|matematica|geo|geografia)\s*([1-4])(?=$|[\s_\-\)\].]|\d$)",
        stem_n,
    )
    if m_mat_num:
        num = int(m_mat_num.group(1))
        return (num, f"Frente {num}")

    # 6. Subpastas temáticas não-materiais (ex.: Redação EXT NOITE/CEU - 2026)
    if not em_materiais and rel_sub:
        return (80, rel_sub)

    return (50, "")


_MAT_STOPWORDS = {
    "de", "da", "do", "das", "dos", "e", "a", "o", "os", "as", "em", "na", "no",
    "nas", "nos", "com", "sem", "para", "por", "um", "uma", "uns", "umas", "que",
    "sobre", "entre", "suas", "seus", "sua", "seu", "como", "ao", "aos", "pelo",
    "pela", "ate", "ou", "se", "em", "noite", "not", "noturno", "online", "on",
    "ext", "extensivo", "extn", "poliedro", "sp", "2024", "2025", "2026", "2027",
    "aula", "aulas", "semana", "semanas", "frente", "parte", "partes", "continuacao",
    "contunuacao", "reposicao", "gravada", "extra", "extras", "camera", "so",
    "slides", "slide", "folhinha", "folhinhas", "ppt", "pptx", "pdf", "docx", "zoom",
    "lacunas", "preencher", "gabarito", "revisado", "copia", "lista", "listas",
    "complementar", "complementares", "aprofundamento", "roteiro", "tabela",
    "tabelas", "comparativa", "comparativas", "projecao", "rabiscada", "exercicios",
    "exercicio", "questoes", "questao", "resumo", "apostila", "fa", "prof", "edu",
    "leite", "bio", "fis", "fisica", "qui", "quimica", "mat", "matematica", "geo",
    "geografia", "hist", "historia", "port", "portugues", "filosofia", "sociologia",
    "ingles", "biologia", "atualidades", "literatura", "redacao", "inter", "int",
    "texto", "gramatica", "hg", "hb", "f1", "f2", "f3", "f4", "bio1", "bio2",
    "bio3", "fis1", "fis2", "fis3", "qui1", "qui2", "qui3", "mat1", "mat2", "mat3",
    "geo1", "geo2", "geo3", "i", "ii", "iii", "iv", "v",
}

_MAT_ABREV_MAP = {
    "introd": ["introducao"],
    "intro": ["introducao"],
    "prot": ["proteinas", "proteica"],
    "acid": ["acidos"],
    "ac": ["acidos"],
    "nucl": ["nucleicos"],
    "sint": ["sintese"],
    "orig": ["origem"],
    "cel": ["celular", "celulares"],
    "resp": ["respiracao", "respiratorios"],
    "ferm": ["fermentacao"],
    "fotos": ["fotossintese"],
    "quimios": ["quimiossintese"],
    "biomol": ["biomoleculas", "composicao", "quimica"],
    "biomoleculas": ["biomoleculas", "composicao", "quimica"],
    "membrana": ["membrana", "envoltorios"],
    "envoltorios": ["envoltorios", "membrana"],
    "especiacao": ["especiacao", "formacao", "novas", "especies"],
    "interacoes": ["interacoes", "relacoes", "ecologicas"],
    "cadeias": ["cadeias", "ciclos", "biogeoquimicos"],
    "sintetica": ["sintetica", "moderna"],
    "trigo": ["trigonometria"],
    "eq": ["equacao"],
    "sist": ["sistema", "sistemas"],
    "hidrostat": ["hidrostatica"],
    "eletromagnet": ["eletromagnetismo"],
    "cinemat": ["cinematica"],
    "dinam": ["dinamica"],
    "termoquim": ["termoquimica"],
    "equil": ["equilibrio"],
    "inorg": ["inorganicas"],
    "org": ["organica", "organicas"],
    "socio": ["sociologia"],
    "filo": ["filo", "filos"],
    "vertebrados": ["vertebrados", "cordados"],
}


def _extrair_tokens_titulo(nome_arquivo: str) -> List[str]:
    stem = Path(nome_arquivo).stem
    s = _norm_texto_busca(stem)
    s = re.sub(r"__so_camera", " ", s)
    # Remove prefixo de índice + data no início dos vídeos (ex.: "01 - 09-02 - ")
    s = re.sub(r"^\s*\d{1,3}\s*[-–]\s*\d{2}[-/]\d{2}\s*[-–]?\s*", " ", s)
    # Remove sufixo numérico de cópia do Drive colado em palavra (ex: "algas1", "ambientais1", "evolucao2")
    s = re.sub(r"([a-z]{4,})\d{1,2}\b", r"\1", s)
    raw_tokens = re.findall(r"[a-z]{2,}", s)

    tokens: List[str] = []
    seen = set()
    for t in raw_tokens:
        if t in _MAT_STOPWORDS:
            continue
        expanded = _MAT_ABREV_MAP.get(t, [t])
        for ex in expanded:
            if len(ex) >= 3 and ex not in _MAT_STOPWORDS and ex not in seen:
                seen.add(ex)
                tokens.append(ex)
    return tokens


def _extrair_indices_aula_material(nome_arquivo: str) -> Tuple[Optional[int], Optional[int]]:
    """
    Retorna (aula_idx_1based, semana_par_idx_1based) extraídos do nome do PDF.
    Ex.: 'folhinha_not_bio1_aula03_...' -> (3, None)
         'BIO 2 Folhinha Aula 5 ...' -> (5, None)
         'FOLHINHA - BIO 3 - semanas 5 e 6' -> (None, 3)
    """
    s = _norm_texto_busca(Path(nome_arquivo).stem)
    m_sem = re.search(r"\bsemanas?\s*(\d{1,2})\b", s)
    if m_sem:
        sem_n = int(m_sem.group(1))
        if 1 <= sem_n <= 40:
            return (None, (sem_n + 1) // 2)

    m_aula = re.search(r"\baulas?\s*0*(\d{1,2})\b", s)
    if m_aula:
        a_n = int(m_aula.group(1))
        if 1 <= a_n <= 40:
            return (a_n, None)

    m_aula_colada = re.search(r"\baulas?0*(\d{1,2})(?:[ea]\d{1,2})?\b", s)
    if m_aula_colada:
        a_n = int(m_aula_colada.group(1))
        if 1 <= a_n <= 40:
            return (a_n, None)

    return (None, None)


def _extrair_data_video(nome_arquivo: str) -> str:
    m = re.search(r"\b(\d{2}-\d{2})\b", nome_arquivo or "")
    return m.group(1) if m else ""


def _prioridade_ordem_material(nome_arquivo: str) -> Tuple[int, list]:
    """Ordena materiais da mesma aula: Folhinha/Roteiro -> Slides/PPT -> Listas/Tabelas/Gabarito."""
    s = _norm_texto_busca(nome_arquivo)
    if "gabarito" in s:
        p = 4
    elif any(k in s for k in ("tabela", "filogenia", "lista", "exercicio", "questo", "aprofundamento")):
        p = 3
    elif any(k in s for k in ("slide", "ppt", "projecao")):
        p = 2
    elif any(k in s for k in ("folhinha", "roteiro")):
        p = 1
    else:
        p = 2
    return (p, natural_sort_key(nome_arquivo))


def _token_combina(t1: str, t2: str) -> float:
    if t1 == t2:
        return 1.0
    if len(t1) >= 5 and len(t2) >= 5:
        pref_len = min(len(t1), len(t2), 6)
        if t1[:pref_len] == t2[:pref_len] and abs(len(t1) - len(t2)) <= 5:
            return 0.88
        if len(t1) >= 6 and len(t2) >= 6 and abs(len(t1) - len(t2)) <= 3 and (t1 in t2 or t2 in t1):
            return 0.82
        ratio = SequenceMatcher(None, t1, t2).ratio()
        if ratio >= 0.82:
            return ratio * 0.9
    return 0.0


def _parear_materiais_com_aulas(
    aulas: List[dict],
    materiais: List[dict],
) -> Tuple[Dict[int, List[dict]], List[dict]]:
    """
    Associa cada material (PDF/doc) à respectiva aula (vídeo), suportando
    múltiplos materiais para a mesma aula.
    Cada item em `aulas` tem: {"name": str, "period": int, "front": str, ...}
    Cada item em `materiais` tem: {"name": str, "period": int, "front": str, ...}
    Retorna: (mapa video_idx -> List[material_dict], lista de materiais não associados).
    """
    if not aulas or not materiais:
        return {}, list(materiais)

    vid_tokens = [_extrair_tokens_titulo(v["name"]) for v in aulas]
    vid_dates = [_extrair_data_video(v["name"]) for v in aulas]

    pos_front_period: List[int] = [0] * len(aulas)
    pos_front_date: List[int] = [0] * len(aulas)
    pos_front_all: List[int] = [0] * len(aulas)
    cnt_fp: Dict[Tuple[str, int], int] = {}
    cnt_fa: Dict[str, int] = {}
    dates_fp: Dict[Tuple[str, int], List[str]] = {}

    for i, v in enumerate(aulas):
        fk = (v.get("front") or "", int(v.get("period", 0)))
        cnt_fp[fk] = cnt_fp.get(fk, 0) + 1
        pos_front_period[i] = cnt_fp[fk]

        fonly = v.get("front") or ""
        cnt_fa[fonly] = cnt_fa.get(fonly, 0) + 1
        pos_front_all[i] = cnt_fa[fonly]

        d = vid_dates[i] or f"idx_{i}"
        dlist = dates_fp.setdefault(fk, [])
        if d not in dlist:
            dlist.append(d)
        pos_front_date[i] = dlist.index(d) + 1

    # Detecta se uma frente usa numeração dupla de apostila (ex.: 2 aulas da apostila por vídeo)
    max_aula_por_frente: Dict[str, int] = {}
    for mat in materiais:
        mf = mat.get("front") or ""
        a_n, _ = _extrair_indices_aula_material(mat["name"])
        if a_n is not None and a_n > max_aula_por_frente.get(mf, 0):
            max_aula_por_frente[mf] = a_n

    doc_freq: Dict[str, int] = {}
    for toks in vid_tokens:
        for t in set(toks):
            doc_freq[t] = doc_freq.get(t, 0) + 1
    n_vids = max(1, len(aulas))

    associados: Dict[int, List[dict]] = {}
    nao_associados: List[dict] = []

    for mat in materiais:
        m_name = mat["name"]
        m_front = mat.get("front") or ""
        m_period = mat.get("period")
        m_tokens = _extrair_tokens_titulo(m_name)
        m_aula_num, m_sem_idx = _extrair_indices_aula_material(m_name)

        if not m_tokens and m_aula_num is None and m_sem_idx is None:
            nao_associados.append(mat)
            continue

        total_vids_frente = cnt_fa.get(m_front, 0)
        usa_dupla_apostila = bool(
            total_vids_frente >= 4 and max_aula_por_frente.get(m_front, 0) > int(total_vids_frente * 1.45)
        )

        melhor_idx = -1
        melhor_score = 0.0

        for i, v in enumerate(aulas):
            v_front = v.get("front") or ""
            v_period = v.get("period")

            if m_front and v_front and m_front != v_front:
                continue

            v_toks = vid_tokens[i]
            mesma_frente = bool(m_front and v_front and m_front == v_front)
            mesmo_escopo = mesma_frente or (not m_front and not v_front)
            mesmo_periodo = (m_period is not None and v_period is not None and m_period == v_period)

            soma_pesos = 0.0
            matched_cnt = 0
            matched_raro = False
            for mt in m_tokens:
                best_t = 0.0
                best_vt = ""
                for vt in v_toks:
                    sim = _token_combina(mt, vt)
                    if sim > best_t:
                        best_t = sim
                        best_vt = vt
                if best_t >= 0.80:
                    matched_cnt += 1
                    freq = doc_freq.get(best_vt, 1)
                    idf = 1.0 + max(0.0, (n_vids - freq) / n_vids) * 2.0
                    if freq <= 2 and len(mt) >= 5:
                        matched_raro = True
                        idf += 0.6
                    soma_pesos += best_t * idf

            overlap_m = (matched_cnt / max(1, len(m_tokens))) if m_tokens else 0.0
            overlap_v = (matched_cnt / max(1, len(v_toks))) if v_toks else 0.0
            title_score = soma_pesos * 2.1 + (overlap_m * 2.5) + (overlap_v * 1.5)

            num_score = 0.0
            if mesmo_escopo:
                if m_sem_idx is not None and pos_front_date[i] == m_sem_idx:
                    num_score = 6.5 if mesmo_periodo else 2.2
                elif m_aula_num is not None:
                    alvo_duplo = (m_aula_num + 1) // 2
                    if usa_dupla_apostila and pos_front_all[i] == alvo_duplo:
                        num_score = 5.5 if mesmo_periodo else 4.2
                    elif mesmo_periodo and pos_front_period[i] == m_aula_num:
                        num_score = 7.2
                    elif pos_front_all[i] == m_aula_num:
                        num_score = 4.0
                    elif mesmo_periodo and abs(pos_front_period[i] - m_aula_num) == 1 and matched_cnt >= 1:
                        num_score = 2.0

            passou_criterio = (
                (matched_cnt >= 2 and title_score >= 4.2)
                or (matched_cnt == 1 and matched_raro and (mesmo_escopo or overlap_m >= 0.34 or overlap_v >= 0.25))
                or (mesmo_escopo and num_score >= 4.2 and (matched_cnt >= 1 or len(m_tokens) <= 2))
            )
            if not passou_criterio:
                continue

            total_score = title_score + num_score
            if mesma_frente:
                total_score += 2.4
            if mesmo_periodo:
                total_score += 1.6

            if total_score > melhor_score:
                melhor_score = total_score
                melhor_idx = i

        if melhor_idx >= 0 and melhor_score >= 4.8:
            associados.setdefault(melhor_idx, []).append(mat)
        else:
            nao_associados.append(mat)

    for idx_v in associados:
        associados[idx_v].sort(key=lambda m: _prioridade_ordem_material(m["name"]))

    return associados, nao_associados


def _reorganizar_itens_modulo_com_materiais(
    items: List[dict],
    titulo_modulo: str,
) -> Tuple[List[dict], int]:
    """
    Para o Organizar: pega vídeos e PDFs/materiais de um módulo do Telegram,
    reconhece frentes (se houver), associa cada PDF antes do respectivo vídeo
    e mantém textos/materiais sem par organizados sem perder nenhum item.
    """
    aulas_info: List[dict] = []
    mats_info: List[dict] = []
    textos: List[dict] = []

    for orig_idx, it in enumerate(items):
        if it.get("is_text"):
            textos.append((orig_idx, it))
            continue
        fname = str(it.get("file_name") or it.get("name") or f"item_{orig_idx}")
        eh_vid = bool(it.get("is_video"))
        ord_f, nome_f = _detectar_frente_arquivo(
            Path(fname), titulo_modulo, em_materiais=not eh_vid
        )
        entry = {
            "name": fname,
            "period": 0,
            "front": nome_f,
            "front_ord": ord_f,
            "orig_idx": orig_idx,
            "item": it,
        }
        if eh_vid:
            aulas_info.append(entry)
        else:
            mats_info.append(entry)

    if not aulas_info or not mats_info:
        return items, 0

    # Ordena aulas por Frente (se houver frentes detectadas) preservando ordem original dentro de cada frente
    tem_frentes = any(a["front"] for a in aulas_info)
    if tem_frentes:
        aulas_info.sort(key=lambda a: (a["front_ord"], natural_sort_key(a["front"]), a["orig_idx"]))

    mapa_pareado, sobras = _parear_materiais_com_aulas(aulas_info, mats_info)
    qtd_pareados = sum(len(v) for v in mapa_pareado.values())

    # Agrupa por frente para manter PDFs avulsos da mesma frente ao final daquela frente
    resultado: List[dict] = []

    def _anexar_bloco_aula(idx_a: int, aula_entry: dict):
        aula_it = dict(aula_entry["item"])
        aula_it["_is_material_before_lesson"] = False
        aula_it["_is_unpaired_material"] = False
        aula_it["_start_of_lesson_block"] = None
        mats_da_aula = mapa_pareado.get(idx_a, [])
        aula_it["_has_materials_before"] = bool(mats_da_aula)
        for m_pos, m in enumerate(mats_da_aula):
            mat_it = dict(m["item"])
            mat_it["_is_material_before_lesson"] = True
            mat_it["_is_unpaired_material"] = False
            mat_it["_paired_to_video_msg_id"] = aula_it["msg_id"]
            mat_it["_start_of_lesson_block"] = aula_it["msg_id"] if m_pos == 0 else None
            resultado.append(mat_it)
        resultado.append(aula_it)

    def _anexar_sobra(sobra_entry: dict):
        s_it = dict(sobra_entry["item"])
        s_it["_is_material_before_lesson"] = False
        s_it["_is_unpaired_material"] = True
        s_it["_start_of_lesson_block"] = None
        resultado.append(s_it)

    if tem_frentes:
        sobras_por_frente: Dict[str, List[dict]] = {}
        sobras_gerais: List[dict] = []
        for s in sobras:
            if s["front"]:
                sobras_por_frente.setdefault(s["front"], []).append(s)
            else:
                sobras_gerais.append(s)

        frentes_vistos: List[str] = []
        for a in aulas_info:
            if a["front"] not in frentes_vistos:
                frentes_vistos.append(a["front"])

        for f_nome in frentes_vistos:
            for idx_a, a in enumerate(aulas_info):
                if a["front"] != f_nome:
                    continue
                _anexar_bloco_aula(idx_a, a)
            for s in sorted(sobras_por_frente.pop(f_nome, []), key=lambda x: _prioridade_ordem_material(x["name"])):
                _anexar_sobra(s)

        for f_rest in sorted(sobras_por_frente.keys(), key=natural_sort_key):
            for s in sorted(sobras_por_frente[f_rest], key=lambda x: _prioridade_ordem_material(x["name"])):
                _anexar_sobra(s)
        for s in sorted(sobras_gerais, key=lambda x: _prioridade_ordem_material(x["name"])):
            _anexar_sobra(s)
    else:
        for idx_a, a in enumerate(aulas_info):
            _anexar_bloco_aula(idx_a, a)
        for s in sorted(sobras, key=lambda x: _prioridade_ordem_material(x["name"])):
            _anexar_sobra(s)

    for _, t_it in textos:
        resultado.append(t_it)

    return resultado, qtd_pareados


def _escanear_materias_com_frentes(
    raiz: Path,
    pair_materials: bool = True,
) -> List[Tuple[Optional[str], List[Tuple[str, List[Path]]]]]:
    """
    Modo 'materias_frentes':
    - Detecta pastas de semestre/período (ex.: 1° Semestre, 2° semestre) e une
      automaticamente todas as matérias com o mesmo nome no MESMO tópico.
    - Dentro de cada tópico (matéria), reconhece e separa as Frentes (Frente 1,
      Frente 2, Frente 3, História do Brasil/Geral, Literatura, Filosofia/Sociologia, etc.),
      preservando a ordem 1° Semestre -> 2° Semestre dentro de cada Frente.
    - Quando pair_materials=True, associa os PDFs/materiais de _Materiais Complementares
      e os coloca IMEDIATAMENTE ANTES da respectiva aula (suportando 1 ou vários PDFs por aula).
    """
    subdirs = [
        p
        for p in sorted(raiz.iterdir(), key=lambda x: natural_sort_key(x.name))
        if p.is_dir() and not p.name.startswith(".")
    ]
    soltos_raiz = [
        p
        for p in sorted(raiz.iterdir(), key=lambda x: natural_sort_key(x.name))
        if p.is_file() and not p.name.startswith(".")
    ]

    materias_map: Dict[str, dict] = {}
    ordem_materias: List[str] = []

    def _coletar_pasta_materia(pasta_mat: Path, titulo_mat: str, period_idx: int):
        chave = _norm_texto_busca(titulo_mat)
        if chave not in materias_map:
            materias_map[chave] = {"titulo": titulo_mat, "itens": []}
            ordem_materias.append(chave)

        for dirpath, dirnames, filenames in os.walk(pasta_mat):
            dirnames.sort(key=natural_sort_key)
            arqs = [
                Path(dirpath) / f
                for f in sorted(filenames, key=natural_sort_key)
                if not f.startswith(".")
            ]
            if not arqs:
                continue
            rel_parts = Path(dirpath).relative_to(pasta_mat).parts
            is_mat = any(_eh_pasta_materiais(part) for part in rel_parts)
            rel_sub = " / ".join(rel_parts) if rel_parts else ""
            for a in arqs:
                materias_map[chave]["itens"].append((period_idx, is_mat, rel_sub, a))

    period_dirs = [d for d in subdirs if _eh_pasta_periodo(d.name)]
    other_dirs = [d for d in subdirs if not _eh_pasta_periodo(d.name)]

    if period_dirs:
        for p_idx, p_dir in enumerate(period_dirs):
            p_subs = [
                s
                for s in sorted(p_dir.iterdir(), key=lambda x: natural_sort_key(x.name))
                if s.is_dir() and not s.name.startswith(".")
            ]
            p_files = [
                f
                for f in sorted(p_dir.iterdir(), key=lambda x: natural_sort_key(x.name))
                if f.is_file() and not f.name.startswith(".")
            ]
            for s_dir in p_subs:
                _coletar_pasta_materia(s_dir, s_dir.name, p_idx)
            if p_files:
                chave_g = _norm_texto_busca("Geral")
                if chave_g not in materias_map:
                    materias_map[chave_g] = {"titulo": "Geral", "itens": []}
                    ordem_materias.append(chave_g)
                for f in p_files:
                    materias_map[chave_g]["itens"].append((p_idx, False, "", f))
        for o_dir in other_dirs:
            _coletar_pasta_materia(o_dir, o_dir.name, len(period_dirs))
    elif other_dirs and not (len(other_dirs) == 1 and _eh_pasta_materiais(other_dirs[0].name)):
        for o_dir in other_dirs:
            _coletar_pasta_materia(o_dir, o_dir.name, 0)
    else:
        _coletar_pasta_materia(raiz, raiz.name or "Geral", 0)
        soltos_raiz = []

    plano: List[Tuple[Optional[str], List[Tuple[str, List[Path]]]]] = []

    if soltos_raiz:
        plano.append((None, [(raiz.name or "Geral", soltos_raiz)]))

    ordem_materias.sort(key=lambda ch: natural_sort_key(materias_map[ch]["titulo"]))

    for chave in ordem_materias:
        info = materias_map[chave]
        titulo = info["titulo"]
        itens = info["itens"]
        if not itens:
            continue

        aulas_entries: List[dict] = []
        mats_entries: List[dict] = []

        for period_idx, is_mat, rel_sub, arq in itens:
            ord_f, nome_f = _detectar_frente_arquivo(arq, titulo, em_materiais=is_mat, rel_sub=rel_sub)
            entry = {
                "path": arq,
                "name": arq.name,
                "period": period_idx,
                "front_ord": ord_f,
                "front": nome_f,
                "is_mat": is_mat,
            }
            if is_mat:
                mats_entries.append(entry)
            else:
                aulas_entries.append(entry)

        # Ordena aulas por Frente -> Semestre -> Ordem natural
        aulas_entries.sort(
            key=lambda e: (e["front_ord"], natural_sort_key(e["front"]), e["period"], natural_sort_key(e["name"]))
        )

        # Associa materiais (1 ou vários PDFs) antes de cada respectiva aula
        mapa_pareado: Dict[int, List[dict]] = {}
        mats_sobras: List[dict] = mats_entries
        if pair_materials and aulas_entries and mats_entries:
            aulas_video = [e for e in aulas_entries if e["path"].suffix.lower() in VIDEO_EXTS]
            if aulas_video:
                # Mapeia índices de aulas_entries que são vídeos
                vid_global_indices = [
                    idx for idx, e in enumerate(aulas_entries) if e["path"].suffix.lower() in VIDEO_EXTS
                ]
                mapa_v, mats_sobras = _parear_materiais_com_aulas(aulas_video, mats_entries)
                for local_v_idx, mlist in mapa_v.items():
                    mapa_pareado[vid_global_indices[local_v_idx]] = mlist

        # Agrupa em seções por Frente
        frentes_map: Dict[Tuple[int, str], dict] = {}
        for idx_a, e in enumerate(aulas_entries):
            f_key = (e["front_ord"], e["front"])
            bucket = frentes_map.setdefault(f_key, {"aulas": [], "materiais": []})
            # Coloca os PDFs associados IMEDIATAMENTE ANTES do vídeo!
            for m in mapa_pareado.get(idx_a, []):
                bucket["aulas"].append(m["path"])
            bucket["aulas"].append(e["path"])

        for m in sorted(mats_sobras, key=lambda x: (x["period"], _prioridade_ordem_material(x["name"]))):
            f_key = (m["front_ord"], m["front"])
            bucket = frentes_map.setdefault(f_key, {"aulas": [], "materiais": []})
            bucket["materiais"].append(m["path"])

        frentes_nomeadas = [k for k in frentes_map.keys() if k[1]]
        secoes_top: List[Tuple[str, List[Path]]] = []

        for f_key in sorted(frentes_map.keys(), key=lambda x: (x[0], natural_sort_key(x[1]))):
            _, nome_f = f_key
            bucket = frentes_map[f_key]
            aulas_ord = bucket["aulas"]
            mats_ord = bucket["materiais"]

            if nome_f:
                if aulas_ord:
                    secoes_top.append((nome_f, aulas_ord))
                if mats_ord:
                    lbl_mat = (
                        f"{nome_f} — Materiais Complementares (Extras)"
                        if pair_materials and aulas_ord
                        else f"{nome_f} — Materiais Complementares"
                    )
                    secoes_top.append((lbl_mat, mats_ord))
            else:
                if aulas_ord:
                    sec_lbl = "Aulas Gerais" if frentes_nomeadas else titulo
                    secoes_top.append((sec_lbl, aulas_ord))
                if mats_ord:
                    sec_mat_lbl = (
                        "Materiais Complementares (Avulsos)"
                        if (pair_materials and aulas_entries)
                        else ("Materiais Complementares (Geral)" if frentes_nomeadas else "Materiais Complementares")
                    )
                    secoes_top.append((sec_mat_lbl, mats_ord))

        if secoes_top:
            plano.append((titulo, secoes_top))

    return plano


def escanear_por_topicos(
    raiz: Path, modo: str = "subpastas", pair_materials: bool = True
) -> List[Tuple[Optional[str], List[Tuple[str, List[Path]]]]]:
    if not raiz.is_dir():
        raise FileNotFoundError(f"Pasta não encontrada: {raiz}")

    if modo == "materias_frentes":
        return _escanear_materias_com_frentes(raiz, pair_materials=pair_materials)

    if modo == "linha_unica":
        secoes_map: Dict[str, List[Path]] = {}
        for dirpath, dirnames, filenames in os.walk(raiz):
            dirnames.sort(key=natural_sort_key)
            arqs = [
                Path(dirpath) / f
                for f in sorted(filenames, key=natural_sort_key)
                if not f.startswith(".")
            ]
            if not arqs:
                continue
            rel_dir = str(Path(dirpath).relative_to(raiz))
            sec_nome = raiz.name if rel_dir == "." else rel_dir.replace("\\", "/")
            secoes_map[sec_nome] = arqs
        secoes = sorted(secoes_map.items(), key=lambda x: natural_sort_key(x[0]))
        return [(None, secoes)] if secoes else []

    plano: List[Tuple[Optional[str], List[Tuple[str, List[Path]]]]] = []

    soltos = [
        p
        for p in sorted(raiz.iterdir(), key=lambda x: natural_sort_key(x.name))
        if p.is_file() and not p.name.startswith(".")
    ]
    if soltos:
        plano.append((None, [(raiz.name or "Geral", soltos)]))

    subdirs = [
        p
        for p in sorted(raiz.iterdir(), key=lambda x: natural_sort_key(x.name))
        if p.is_dir() and not p.name.startswith(".")
    ]
    for top_dir in subdirs:
        secoes_top: List[Tuple[str, List[Path]]] = []
        for dirpath, dirnames, filenames in os.walk(top_dir):
            dirnames.sort(key=natural_sort_key)
            arqs = [
                Path(dirpath) / f
                for f in sorted(filenames, key=natural_sort_key)
                if not f.startswith(".")
            ]
            if not arqs:
                continue
            rel_sub = str(Path(dirpath).relative_to(top_dir))
            sec_nome = (
                top_dir.name
                if rel_sub == "."
                else rel_sub.replace("\\", " / ").replace("/", " / ")
            )
            secoes_top.append((sec_nome, arqs))
        if secoes_top:
            plano.append((top_dir.name, secoes_top))

    return plano


def _gerar_tag_por_indice(
    idx: int, style: str, prefix: str, mod_idx: int = 1, aula_idx: int = 1
) -> str:
    pref = (prefix or "AA").strip().upper()
    if style == "prefixo_num2":
        clean = re.sub(r"[^A-Z0-9_]", "", pref) or "F"
        return f"#{clean}{idx + 1:02d}"
    if style == "prefixo_num":
        clean = re.sub(r"[^A-Z0-9_]", "", pref) or "A"
        return f"#{clean}{idx + 1:03d}"
    if style == "modulo_aula":
        clean = re.sub(r"[^A-Z]", "", pref)[:3] or "M"
        return f"#{clean}{mod_idx:02d}A{aula_idx:02d}"
    clean = (re.sub(r"[^A-Z]", "", pref) or "AA")[-2:].rjust(2, "A")
    base = (ord(clean[0]) - 65) * 26 + (ord(clean[1]) - 65) + idx
    bloco, resto = divmod(base, 676)
    return f"#{chr(65 + resto // 26)}{chr(65 + resto % 26)}{bloco:03d}"


def _gerar_mapa_tags(
    plano_topicos, raiz: Path, tag_style: str, tag_prefix: str
) -> Dict[str, str]:
    mapa: Dict[str, str] = {}
    global_idx = 0
    mod_idx = 0
    for _, secoes in plano_topicos:
        for _, arqs in secoes:
            mod_idx += 1
            for aula_idx, arq in enumerate(arqs, start=1):
                rel = str(arq.relative_to(raiz))
                mapa[rel] = _gerar_tag_por_indice(
                    global_idx, tag_style, tag_prefix, mod_idx, aula_idx
                )
                global_idx += 1
    return mapa


# ======================== TÓPICOS E SCANNER REMOTO ========================


def _topico_id_da_mensagem(msg) -> Optional[int]:
    topic_obj = getattr(msg, "topic", None)
    if topic_obj is not None:
        tid_obj = getattr(topic_obj, "id", None)
        if tid_obj is not None:
            try:
                return int(tid_obj)
            except Exception:
                pass
    for attr in ("message_thread_id", "reply_to_top_message_id", "reply_to_message_id"):
        val = getattr(msg, attr, None)
        if val is not None:
            try:
                return int(val)
            except Exception:
                pass
    return None


async def listar_topicos_forum(user_client: Client, chat_obj) -> List[dict]:
    peer = await user_client.resolve_peer(chat_obj.id)
    kw = {"peer": peer} if FORUM_USES_PEER else {"channel": peer}
    topicos: List[dict] = []
    try:
        res = await asyncio.wait_for(
            user_client.invoke(
                GetForumTopics(
                    **kw,
                    offset_date=0,
                    offset_id=0,
                    offset_topic=0,
                    limit=100,
                )
            ),
            timeout=15.0,
        )
        for t in getattr(res, "topics", []):
            tid = getattr(t, "id", None)
            title = getattr(t, "title", None)
            if tid is not None and title:
                topicos.append({"id": int(tid), "title": str(title)})
    except Exception as e:
        logging.warning(f"Falha ao listar tópicos do fórum: {e}")

    topicos.sort(key=lambda x: (0 if x["id"] == 1 else 1, natural_sort_key(x["title"])))
    return topicos


async def _listar_topicos_seguro(user_client: Client, chat_obj) -> Tuple[bool, List[dict]]:
    eh_forum = bool(getattr(chat_obj, "is_forum", False))
    topicos = await listar_topicos_forum(user_client, chat_obj)
    if topicos:
        return True, topicos

    vistos: Dict[int, str] = {}
    lidas = 0
    try:
        async for msg in user_client.get_chat_history(chat_obj.id, limit=400):
            lidas += 1
            if lidas % 80 == 0:
                await asyncio.sleep(0)
            tid = _topico_id_da_mensagem(msg)
            if tid and tid > 1 and tid not in vistos:
                vistos[tid] = f"Tópico {tid}"
    except Exception:
        pass

    if vistos:
        lista_fb = [
            {"id": tid, "title": titulo} for tid, titulo in sorted(vistos.items())
        ]
        return True, lista_fb

    return eh_forum, []


def _gerar_random_id_topico(user_client: Client) -> int:
    if hasattr(user_client, "rnd_id") and callable(user_client.rnd_id):
        try:
            return int(user_client.rnd_id())
        except Exception:
            pass
    return int(secrets.randbits(63)) or 1


async def obter_ou_criar_topico(
    user_client: Client,
    chat_obj,
    dest_id: int,
    nome_topico: Optional[str],
    db: Optional[ProgressDB],
    cache_topicos: Dict[str, int],
    forcar_forum: bool = False,
) -> Optional[int]:
    if not getattr(chat_obj, "is_forum", False) and not forcar_forum:
        return None
    if not nome_topico:
        return 1

    chave = _texto_canonico(nome_topico)
    if chave in cache_topicos:
        return cache_topicos[chave]

    if db:
        salvo = db.obter_topico(dest_id, nome_topico)
        if salvo:
            cache_topicos[chave] = salvo
            return salvo

    existentes = await listar_topicos_forum(user_client, chat_obj)
    for t in existentes:
        tk = _texto_canonico(t["title"])
        cache_topicos[tk] = t["id"]
        if tk == chave:
            if db:
                db.salvar_topico(dest_id, nome_topico, t["id"])
            return t["id"]

    peer = await user_client.resolve_peer(chat_obj.id)
    kw = {"peer": peer} if CREATE_TOPIC_USES_PEER else {"channel": peer}
    if CREATE_TOPIC_NEEDS_RANDOM_ID:
        kw["random_id"] = _gerar_random_id_topico(user_client)
    res = await user_client.invoke(CreateForumTopic(**kw, title=nome_topico[:128]))

    novo_id = None
    for upd in getattr(res, "updates", []):
        msg = getattr(upd, "message", None)
        if msg and getattr(msg, "id", None):
            novo_id = int(msg.id)
            break
    if novo_id is None:
        for t in await listar_topicos_forum(user_client, chat_obj):
            if _texto_canonico(t["title"]) == chave:
                novo_id = t["id"]
                break

    if novo_id:
        cache_topicos[chave] = novo_id
        if db:
            db.salvar_topico(dest_id, nome_topico, novo_id)
        state.log(f"Tópico criado no Fórum: '{nome_topico}' (ID {novo_id})", "ok")
        return novo_id

    state.log(
        f"Aviso: não foi possível obter ID do tópico '{nome_topico}'; enviando no Geral.",
        "warn",
    )
    return 1


async def escanear_arquivos_no_destino(
    user_client: Client,
    dest_id: int,
    raiz: Path,
    modo: str,
    max_messages: Optional[int] = None,
    pair_materials: bool = True,
) -> dict:
    chat_obj = await user_client.get_chat(dest_id)
    eh_forum, topicos_lista = await _listar_topicos_seguro(user_client, chat_obj)

    plano = escanear_por_topicos(raiz, modo, pair_materials=pair_materials)
    arquivos_com_topico: List[Tuple[Optional[str], Path]] = [
        (nome_topico, arq)
        for nome_topico, secoes in plano
        for _, arqs in secoes
        for arq in arqs
    ]

    mapa_topicos: Dict[int, str] = {}
    titulos_tg: List[str] = []
    for t in topicos_lista:
        mapa_topicos[t["id"]] = _texto_canonico(t["title"])
        titulos_tg.append(f"{t['title']} (ID {t['id']})")

    validar_por_topico = eh_forum and modo == "subpastas" and bool(mapa_topicos)
    if eh_forum and titulos_tg:
        state.log(
            f"Tópicos detectados no Telegram ({len(titulos_tg)}): " + ", ".join(titulos_tg),
            "info",
        )
    elif eh_forum:
        state.log(
            "Nenhum tópico retornado pela API do Fórum; varrendo histórico completo do chat.",
            "warn",
        )

    nomes_remotos: Dict[Tuple[str, str], dict] = {}
    stems_canonicos: Dict[Tuple[str, str, str], dict] = {}
    tamanhos_remotos: Dict[Tuple[str, int, str], dict] = {}
    legendas_por_topico: Dict[Tuple[str, str], List[Tuple[str, dict]]] = {}
    midias_por_topico_id: Dict[int, int] = {}

    global_nomes: Dict[str, dict] = {}
    global_stems: Dict[Tuple[str, str], dict] = {}
    global_tamanhos: Dict[Tuple[int, str], dict] = {}
    global_legendas: Dict[str, List[Tuple[str, dict]]] = {}

    scanned_messages = 0
    midias_encontradas = 0

    state.upload_status["phase"] = "pré-scanner do destino"
    state.upload_status["current_file"] = (
        f"Verificando todos os tópicos: {getattr(chat_obj, 'title', dest_id)}"
    )
    state.emit("status", state.upload_status, force=True)

    def _resolver_chave_topico_msg(msg) -> Tuple[str, Optional[int]]:
        raw_tid = _topico_id_da_mensagem(msg)
        if not validar_por_topico:
            return "__all__", raw_tid
        if raw_tid in mapa_topicos:
            return mapa_topicos[raw_tid], raw_tid
        return "__general__", 1

    try:
        hist_kwargs = {"limit": max_messages} if max_messages is not None else {}
        async for msg in user_client.get_chat_history(chat_obj.id, **hist_kwargs):
            scanned_messages += 1
            if scanned_messages % 60 == 0:
                state.upload_status["current_file"] = (
                    f"Pré-scanner: {scanned_messages} msgs lidas ({midias_encontradas} mídias)..."
                )
                state.emit("status", state.upload_status)
                await asyncio.sleep(0.01)

            minfo = _extrair_info_midia_pyro(msg)
            if not minfo:
                continue

            midias_encontradas += 1
            topic_key, topic_id_msg = _resolver_chave_topico_msg(msg)
            if topic_id_msg is not None:
                midias_por_topico_id[topic_id_msg] = (
                    midias_por_topico_id.get(topic_id_msg, 0) + 1
                )
            f_size = minfo["size"]
            info_remota = {
                "msg_id": msg.id,
                "size": f_size,
                "topic_id": topic_id_msg,
            }

            raw_name = minfo["name"]
            cat = "video" if minfo["is_video"] else _categoria_ext(minfo["ext"])

            if raw_name:
                norm_full, _, canon_stem = _normalizar_nome_arquivo(raw_name)
                nomes_remotos.setdefault((topic_key, norm_full), info_remota)
                global_nomes.setdefault(norm_full, info_remota)
                if canon_stem:
                    stems_canonicos.setdefault((topic_key, canon_stem, cat), info_remota)
                    global_stems.setdefault((canon_stem, cat), info_remota)

            if f_size >= 4096:
                tamanhos_remotos.setdefault((topic_key, f_size, cat), info_remota)
                global_tamanhos.setdefault((f_size, cat), info_remota)

            legenda_txt = getattr(msg, "caption", None) or getattr(msg, "text", None) or ""
            legenda_canon = _texto_canonico(legenda_txt)
            if len(legenda_canon) >= 6:
                legendas_por_topico.setdefault((topic_key, cat), []).append(
                    (legenda_canon, info_remota)
                )
                global_legendas.setdefault(cat, []).append((legenda_canon, info_remota))
    except FloodWait as e:
        wait_s = int(getattr(e, "value", 5) or 5)
        state.log(
            f"FloodWait ({wait_s}s) no scanner do destino. Resultado parcial retornado.",
            "warn",
        )
    finally:
        state.upload_status["phase"] = "idle"
        state.upload_status["current_file"] = ""
        state.emit("status", state.upload_status, force=True)

    if state.ghost:
        await state.ghost.forcar_offline()

    if topicos_lista:
        resumo_raw = [
            f"{t['title']}: {midias_por_topico_id.get(t['id'], 0)} mídia(s)"
            for t in topicos_lista
        ]
        state.log("Resumo por tópico no grupo: " + " | ".join(resumo_raw), "info")

    chaves_tg_disponiveis = set(mapa_topicos.values())

    def _chave_topico_para_pasta(nome_topico: Optional[str]) -> Tuple[str, bool]:
        if not validar_por_topico:
            return "__all__", True
        if not nome_topico:
            return "__general__", True
        canon = _texto_canonico(nome_topico)
        if canon in chaves_tg_disponiveis:
            return canon, True
        for k_tg in chaves_tg_disponiveis:
            if canon and k_tg and (canon in k_tg or k_tg in canon):
                return k_tg, True
        return canon, False

    def _buscar_em_legendas(lista: List[Tuple[str, dict]], canon_stem: str) -> Optional[dict]:
        if len(canon_stem) < 8:
            return None
        for leg_canon, info in lista:
            if canon_stem in leg_canon:
                return info
        return None

    existentes: List[dict] = []
    existing_map: Dict[str, dict] = {}
    resumo_topicos: Dict[str, dict] = {}
    amostra_faltantes: Dict[str, List[str]] = {}

    for nome_topico, arq in arquivos_com_topico:
        rotulo_topico = nome_topico or (raiz.name or "Geral")
        st_top = resumo_topicos.setdefault(
            rotulo_topico, {"topic": rotulo_topico, "existing": 0, "total": 0}
        )
        st_top["total"] += 1

        rel_path = str(arq.relative_to(raiz))
        norm_full, _, canon_stem = _normalizar_nome_arquivo(arq.name)
        cat = _categoria_ext(arq.suffix)
        tam_local = arq.stat().st_size

        chave_topico, topico_casado = _chave_topico_para_pasta(nome_topico)

        match = (
            nomes_remotos.get((chave_topico, norm_full))
            or stems_canonicos.get((chave_topico, canon_stem, cat))
            or (tamanhos_remotos.get((chave_topico, tam_local, cat)) if tam_local >= 4096 else None)
            or _buscar_em_legendas(legendas_por_topico.get((chave_topico, cat), []), canon_stem)
        )

        if not match and (not topico_casado or len(canon_stem) >= 16 or tam_local >= 50 * 1024):
            match = (
                global_nomes.get(norm_full)
                or (global_stems.get((canon_stem, cat)) if len(canon_stem) >= 12 else None)
                or (global_tamanhos.get((tam_local, cat)) if tam_local >= 50 * 1024 else None)
                or (
                    _buscar_em_legendas(global_legendas.get(cat, []), canon_stem)
                    if len(canon_stem) >= 16
                    else None
                )
            )

        if match:
            st_top["existing"] += 1
            existing_map[rel_path] = match
            existentes.append(
                {
                    "rel_path": rel_path,
                    "name": arq.name,
                    "msg_id": match["msg_id"],
                    "topic_id": match.get("topic_id"),
                    "size": formatar_tamanho(tam_local),
                }
            )
        else:
            lista_falt = amostra_faltantes.setdefault(rotulo_topico, [])
            if len(lista_falt) < 4:
                lista_falt.append(arq.name)

    topics_summary = []
    for st_top in resumo_topicos.values():
        st_top["missing"] = st_top["total"] - st_top["existing"]
        topics_summary.append(st_top)
        falt_sample = amostra_faltantes.get(st_top["topic"], [])
        if st_top["missing"] > 0 and falt_sample:
            state.log(
                f" • {st_top['topic']}: {st_top['existing']}/{st_top['total']} no destino "
                f"(faltam {st_top['missing']} — ex: {', '.join(falt_sample[:2])})",
                "info",
            )
        else:
            state.log(
                f" • {st_top['topic']}: COMPLETO ({st_top['existing']}/{st_top['total']})",
                "ok",
            )

    return {
        "dest_name": getattr(chat_obj, "title", str(dest_id)),
        "scanned_messages": scanned_messages,
        "media_messages": midias_encontradas,
        "topics_detected": len(mapa_topicos),
        "topics_summary": topics_summary,
        "total_local": len(arquivos_com_topico),
        "existing_count": len(existentes),
        "new_count": len(arquivos_com_topico) - len(existentes),
        "existing_rel_paths": list(existing_map.keys()),
        "existing_map": existing_map,
        "existing_sample": existentes[:80],
    }


# ======================== CONEXÃO E PROMOÇÃO DE BOTS ========================


async def _conectar_bot_com_recuperacao(
    cfg: dict,
    idx: int,
    bot_info: dict,
    parallel_conns: int,
    cancel_event: asyncio.Event,
) -> Optional[Tuple[dict, Client]]:
    safe_name = re.sub(r"[^a-zA-Z0-9_-]", "_", bot_info["nome"])
    session_base = f"bot_{idx}_{safe_name}"
    session_path = SESSIONS_DIR / f"{session_base}.session"

    async def _tentar_iniciar(in_mem: bool = False) -> Tuple[dict, Client]:
        if cancel_event.is_set():
            raise asyncio.CancelledError()
        cli = _build_pyro_client(
            session_name=session_base,
            api_id=int(cfg["api_id"]),
            api_hash=str(cfg["api_hash"]),
            bot_token=bot_info["token"],
            parallel_conns=parallel_conns,
            in_memory=in_mem,
        )
        try:
            await asyncio.wait_for(cli.start(), timeout=20.0)
            me = await asyncio.wait_for(cli.get_me(), timeout=10.0)
            info_atualizada = dict(bot_info)
            if getattr(me, "username", None):
                info_atualizada["username"] = f"@{me.username}"
            return info_atualizada, cli
        except Exception:
            try:
                await asyncio.wait_for(cli.stop(), timeout=3.0)
            except Exception:
                pass
            raise

    try:
        return await _tentar_iniciar(in_mem=False)
    except asyncio.TimeoutError:
        state.log(
            f"Timeout (20s) ao conectar bot '{bot_info['nome']}'. Tentando em memória...",
            "warn",
        )
        try:
            return await _tentar_iniciar(in_mem=True)
        except Exception:
            return None
    except asyncio.CancelledError:
        raise
    except Exception as e:
        msg_err = str(e).lower()
        state.log(
            f"Bot '{bot_info['nome']}' teve falha na sessão ({e}). Limpando e refazendo login...",
            "warn",
        )
        for ext in ("", "-journal", "-wal", "-shm"):
            arq_lock = Path(f"{session_path}{ext}")
            if arq_lock.exists():
                try:
                    arq_lock.unlink()
                except Exception:
                    pass
        await asyncio.sleep(0.5)
        try:
            return await _tentar_iniciar(in_mem=False)
        except Exception:
            try:
                return await _tentar_iniciar(in_mem=True)
            except Exception as e2:
                if "locked" in msg_err or "database" in msg_err:
                    state.log(
                        f"Database ainda bloqueada para '{bot_info['nome']}': {e2}",
                        "error",
                    )
                else:
                    state.log(
                        f"Falha ao refazer login do bot '{bot_info['nome']}': {e2}",
                        "error",
                    )
                return None


async def conectar_bots_ativos(
    cfg: dict, cancel_event: asyncio.Event, parallel_conns: int = 2
) -> List[Tuple[dict, Client]]:
    ativos = [b for b in cfg.get("bots", []) if b.get("ativo", True)]
    conectados: List[Tuple[dict, Client]] = []
    for idx, bot_info in enumerate(ativos):
        if cancel_event.is_set():
            raise asyncio.CancelledError()
        state.log(f"Conectando bot '{bot_info['nome']}'...", "info")
        res = await _conectar_bot_com_recuperacao(
            cfg, idx, bot_info, parallel_conns, cancel_event
        )
        if res:
            info_ok, cli_ok = res
            bot_info["username"] = info_ok.get("username", bot_info.get("username", ""))
            conectados.append((bot_info, cli_ok))
            state.log(
                f"Bot conectado e pronto: {bot_info['nome']} ({bot_info.get('username', '')})",
                "ok",
            )
    salvar_config(cfg)
    return conectados


async def resolver_chat_para_bot(
    user_client: Client,
    user_chat,
    bot_info: dict,
    bot_client: Client,
    target_id: int,
    eh_forum: bool,
):
    async def tentar():
        await _garantir_me_pyro(bot_client)
        await asyncio.wait_for(bot_client.resolve_peer(target_id), timeout=8.0)
        return await asyncio.wait_for(bot_client.get_chat(target_id), timeout=8.0)

    try:
        return await tentar()
    except Exception:
        pass

    username = bot_info.get("username", "")
    try:
        ping_txt = f". {username}".strip()
        tkw = _thread_kwargs(user_client.send_message, 1 if eh_forum else None)
        ping_msg = await asyncio.wait_for(
            user_client.send_message(user_chat.id, ping_txt, **tkw),
            timeout=10.0,
        )
        await asyncio.sleep(1.2)
        try:
            await asyncio.wait_for(
                user_client.delete_messages(user_chat.id, [ping_msg.id]), timeout=8.0
            )
        except Exception:
            pass
        return await tentar()
    except Exception:
        return None


async def _promover_bots_no_destino(
    user_client: Client,
    chat_obj,
    bots_conectados: List[Tuple[dict, Client]],
    cancel_event: asyncio.Event,
):
    if getattr(chat_obj, "type", None) not in CHANNEL_LIKE_TYPES:
        return
    peer_channel = await user_client.resolve_peer(chat_obj.id)
    direitos = ChatAdminRights(
        post_messages=True,
        edit_messages=True,
        delete_messages=True,
        manage_topics=True,
        pin_messages=True,
    )
    for b_info, _ in bots_conectados:
        if cancel_event.is_set():
            raise asyncio.CancelledError()
        uname = b_info.get("username")
        if not uname:
            continue
        try:
            bot_user = await user_client.resolve_peer(uname)
            try:
                await user_client.invoke(
                    InviteToChannel(channel=peer_channel, users=[bot_user])
                )
            except Exception:
                pass
            await user_client.invoke(
                EditAdmin(
                    channel=peer_channel,
                    user_id=bot_user,
                    admin_rights=direitos,
                    rank="Uploader",
                )
            )
            state.log(f"Bot {uname} promovido a admin no destino.", "ok")
        except Exception as e:
            state.log(f"Aviso ao promover {uname}: {e}", "warn")


async def _toggle_forum_compativel(
    client_obj: Client, chat_id: int, enabled: bool = True, layout: str = "list"
):
    await client_obj.get_chat(chat_id)
    peer_channel = await client_obj.resolve_peer(chat_id)
    sig_params = inspect.signature(ToggleForum.__init__).parameters
    kwargs = {"channel": peer_channel, "enabled": bool(enabled)}
    if "tabs" in sig_params:
        kwargs["tabs"] = layout == "tabs"
    if "sidebar" in sig_params:
        kwargs["sidebar"] = False
    await client_obj.invoke(ToggleForum(**kwargs))


async def _criar_supergrupo_forum(
    user_client: Client, titulo: str, desc: str, layout: str
):
    res = await user_client.invoke(
        CreateChannel(title=titulo, about=desc, megagroup=True, broadcast=False)
    )
    new_id = _chat_id_from_raw(res.chats[0])
    await asyncio.sleep(1.2)
    chat_obj = await user_client.get_chat(new_id)
    if not getattr(chat_obj, "is_forum", False):
        await _toggle_forum_compativel(
            user_client, new_id, enabled=True, layout=layout
        )
        await asyncio.sleep(1.2)
        chat_obj = await user_client.get_chat(new_id)
    state.log(f"Fórum criado: '{chat_obj.title}'", "ok")
    state.emit("dialogs_refresh", {})
    return chat_obj


async def _resolver_ou_criar_destino(
    user_client: Client,
    params: dict,
    raiz: Path,
    bots_conectados: List[Tuple[dict, Client]],
    forum_layout: str,
    cancel_event: asyncio.Event,
):
    dest_mode = params.get("dest_mode", "existing")
    quer_topicos = bool(
        params.get("enable_topics")
        or params.get("convert_existing_forum")
        or params.get("use_topics")
        or (dest_mode == "create_forum")
    )

    if dest_mode == "existing":
        chat_obj = await user_client.get_chat(int(params["dest_id"]))
        if quer_topicos:
            ctype = getattr(chat_obj, "type", None)
            if ctype == enums.ChatType.GROUP:
                res = await user_client.invoke(MigrateChat(chat_id=abs(int(chat_obj.id))))
                new_id = _chat_id_from_raw(res.chats[0])
                chat_obj = await user_client.get_chat(new_id)
                ctype = getattr(chat_obj, "type", None)

            if ctype == enums.ChatType.CHANNEL:
                state.log(
                    f"'{chat_obj.title}' é um Canal (canais não suportam tópicos). "
                    "Criando um Supergrupo com Tópicos equivalente...",
                    "warn",
                )
                titulo = (getattr(chat_obj, "title", None) or raiz.name or "Acervo")[:128]
                desc = (getattr(chat_obj, "description", None) or "Acervo organizado")[:255]
                chat_obj = await _criar_supergrupo_forum(
                    user_client, titulo, desc, forum_layout
                )
            else:
                try:
                    await _toggle_forum_compativel(
                        user_client, chat_obj.id, enabled=True, layout=forum_layout
                    )
                    await asyncio.sleep(1.0)
                    chat_obj = await user_client.get_chat(chat_obj.id)
                    state.log(f"Tópicos ativados em '{chat_obj.title}'.", "ok")
                except Exception as e:
                    state.log(
                        f"Aviso ao ativar tópicos em '{getattr(chat_obj, 'title', chat_obj.id)}': {e}",
                        "warn",
                    )
    elif dest_mode == "create_forum" or quer_topicos:
        titulo = (params.get("new_title") or raiz.name or "Acervo").strip()[:128]
        desc = (params.get("new_desc") or "Acervo organizado automaticamente").strip()[:255]
        chat_obj = await _criar_supergrupo_forum(user_client, titulo, desc, forum_layout)
    else:
        titulo = (params.get("new_title") or raiz.name or "Acervo").strip()[:128]
        desc = (params.get("new_desc") or "Acervo organizado automaticamente").strip()[:255]
        res = await user_client.invoke(
            CreateChannel(title=titulo, about=desc, broadcast=True, megagroup=False)
        )
        new_id = _chat_id_from_raw(res.chats[0])
        chat_obj = await user_client.get_chat(new_id)
        state.log(f"Canal criado: '{chat_obj.title}'", "ok")
        state.emit("dialogs_refresh", {})

    if params.get("promote_bots", True) and bots_conectados:
        await _promover_bots_no_destino(user_client, chat_obj, bots_conectados, cancel_event)

    target_id = int(chat_obj.id)
    eh_forum = bool(getattr(chat_obj, "is_forum", False)) or (
        quer_topicos and getattr(chat_obj, "type", None) != enums.ChatType.CHANNEL
    )
    return chat_obj, target_id, eh_forum


async def _preparar_workers(
    user_client: Client,
    chat_obj,
    target_id: int,
    eh_forum: bool,
    bots_conectados: List[Tuple[dict, Client]],
    use_bots: bool,
    cancel_event: asyncio.Event,
) -> List[dict]:
    workers: List[dict] = []
    if use_bots and bots_conectados:
        for b_info, b_client in bots_conectados:
            if cancel_event.is_set():
                raise asyncio.CancelledError()
            b_chat = await resolver_chat_para_bot(
                user_client, chat_obj, b_info, b_client, target_id, eh_forum
            )
            if b_chat:
                workers.append(
                    {
                        "nome": f"Bot:{b_info['nome']}",
                        "client": b_client,
                        "chat_id": b_chat.id,
                        "is_bot": True,
                    }
                )
                state.log(f"Bot {b_info['nome']} pronto para envio no destino.", "ok")

    workers.append(
        {
            "nome": "ContaPrincipal",
            "client": user_client,
            "chat_id": chat_obj.id,
            "is_bot": False,
        }
    )
    return workers


# ======================== TAREFA DE UPLOAD ========================


_UPLOAD_SEMAPHORE: Optional[asyncio.Semaphore] = None


def _get_upload_semaphore() -> asyncio.Semaphore:
    global _UPLOAD_SEMAPHORE
    if _UPLOAD_SEMAPHORE is None:
        _UPLOAD_SEMAPHORE = asyncio.Semaphore(2)
    return _UPLOAD_SEMAPHORE


async def _executar_com_floodwait(
    coro_factory,
    cancel_event: asyncio.Event,
    rotulo: str = "envio",
    rate_limiter: Optional[OrganizeRateLimiter] = None,
):
    for tentativa in range(4):
        if cancel_event.is_set():
            raise asyncio.CancelledError()
        try:
            res = await coro_factory()
            if rate_limiter:
                rate_limiter.aliviar_pressao()
            return res
        except FloodWait as e:
            wait_s = int(getattr(e, "value", 5) or 5)
            if rate_limiter:
                rate_limiter.registrar_floodwait(wait_s)
            espera = wait_s + 2
            state.log(f"FloodWait ({wait_s}s) em {rotulo}. Aguardando {espera}s...", "warn")
            for _ in range(espera):
                if cancel_event.is_set():
                    raise asyncio.CancelledError()
                await asyncio.sleep(1.0)
        except (asyncio.CancelledError, TypeError):
            raise
        except Exception as e:
            if rate_limiter:
                rate_limiter.registrar_floodwait(6)
            if tentativa >= 3:
                raise
            state.log(f"Falha temporária em {rotulo} ({e}). Tentando novamente...", "warn")
            await asyncio.sleep(1.5)


async def _enviar_texto_longo(
    client: Client,
    chat_id: int,
    html_txt: str,
    cancel_event: asyncio.Event,
    rotulo: str,
    reply_to: Optional[int] = None,
    rate_limiter: Optional[OrganizeRateLimiter] = None,
):
    """Envia mensagem de texto (quebrando em partes de até 3900 chars) com fallback automático para texto simples."""
    conteudo = str(html_txt or "").strip()
    if not conteudo:
        return None
    tkw = _filtrar_kwargs_assinatura(
        client.send_message,
        _thread_kwargs(client.send_message, reply_to),
    )
    ultima = None
    for i in range(0, len(conteudo), 3900):
        pedaco = conteudo[i : i + 3900]
        try:
            ultima = await _executar_com_floodwait(
                lambda p=pedaco, kw=tkw: client.send_message(
                    chat_id, p, parse_mode=enums.ParseMode.HTML, **kw
                ),
                cancel_event,
                rotulo,
                rate_limiter=rate_limiter,
            )
        except asyncio.CancelledError:
            raise
        except Exception as e_html:
            plano = re.sub(r"<[^>]+>", "", pedaco).strip()
            if not plano:
                raise e_html
            ultima = await _executar_com_floodwait(
                lambda p=plano, kw=tkw: client.send_message(chat_id, p, **kw),
                cancel_event,
                f"{rotulo} (texto simples)",
                rate_limiter=rate_limiter,
            )
    return ultima


async def _enviar_figurinha_invisivel(
    client: Client,
    chat_id: int,
    preset: dict,
    reply_to: Optional[int],
    cancel_event: asyncio.Event,
):
    if not preset.get("usar_figurinha_invisivel"):
        return
    await _garantir_me_pyro(client)
    modo = preset.get("sticker_modo", "auto")
    tkw = _filtrar_kwargs_assinatura(
        client.send_sticker, _thread_kwargs(client.send_sticker, reply_to)
    )
    try:
        if modo == "arquivo" and preset.get("sticker_ref"):
            p = Path(preset["sticker_ref"]).expanduser()
            if p.is_file():
                await _executar_com_floodwait(
                    lambda: client.send_sticker(chat_id, str(p), **tkw),
                    cancel_event,
                    "figurinha",
                )
                return
        webp = await asyncio.to_thread(
            gerar_figurinha_invisivel, int(preset.get("sticker_altura", 120) or 120)
        )
        await _executar_com_floodwait(
            lambda: client.send_sticker(chat_id, str(webp), **tkw),
            cancel_event,
            "figurinha invisível",
        )
    except Exception as e:
        state.log(f"Aviso ao enviar figurinha invisível: {e}", "warn")


async def _enviar_com_client_especifico(
    client: Client,
    chat_id: int,
    arquivo: Path,
    eh_video: bool,
    caption_html: str,
    reply_to: Optional[int],
    thumb_path: Optional[Path],
    vinfo: dict,
    cb,
    cancel_event: asyncio.Event,
    cover_path: Optional[Path] = None,
):
    if not arquivo.exists() or not arquivo.is_file():
        raise FileNotFoundError(f"Arquivo não encontrado: {arquivo}")

    await _garantir_me_pyro(client)
    await asyncio.wait_for(client.resolve_peer(chat_id), timeout=10.0)

    has_thumb = _imagem_valida(thumb_path)
    has_cover = _imagem_valida(cover_path)

    async def _disparar(usar_thumb: bool, usar_stream: bool, usar_cover: bool = True):
        if eh_video:
            tkw = _thread_kwargs(client.send_video, reply_to)
            vid_kwargs = {
                "chat_id": chat_id,
                "caption": caption_html[:1024] if caption_html else None,
                "parse_mode": enums.ParseMode.HTML if caption_html else None,
                "duration": int(vinfo.get("duration") or 0),
                "width": int(vinfo.get("width") or 1280),
                "height": int(vinfo.get("height") or 720),
                "file_name": arquivo.name,
                "supports_streaming": True,
                "progress": cb,
                **tkw,
            }
            if usar_thumb and has_thumb:
                vid_kwargs["thumb"] = str(thumb_path)
            if usar_cover and has_cover:
                send_vid_params = inspect.signature(client.send_video).parameters
                if "video_cover" in send_vid_params:
                    vid_kwargs["video_cover"] = str(cover_path)
                elif "cover" in send_vid_params:
                    vid_kwargs["cover"] = str(cover_path)
            vid_kwargs = _filtrar_kwargs_assinatura(client.send_video, vid_kwargs)

            if usar_stream:
                with open(arquivo, "rb") as raw_fp:
                    with _NamedBinaryStream(raw_fp, arquivo.name) as stream_fp:
                        return await client.send_video(video=stream_fp, **vid_kwargs)
            return await client.send_video(video=str(arquivo), **vid_kwargs)

        tkw = _thread_kwargs(client.send_document, reply_to)
        doc_kwargs = {
            "chat_id": chat_id,
            "caption": caption_html[:1024] if caption_html else None,
            "parse_mode": enums.ParseMode.HTML if caption_html else None,
            "file_name": arquivo.name,
            "force_document": True,
            "progress": cb,
            **tkw,
        }
        if usar_thumb and has_thumb:
            doc_kwargs["thumb"] = str(thumb_path)
        doc_kwargs = _filtrar_kwargs_assinatura(client.send_document, doc_kwargs)

        if usar_stream:
            with open(arquivo, "rb") as raw_fp:
                with _NamedBinaryStream(raw_fp, arquivo.name) as stream_fp:
                    return await client.send_document(document=stream_fp, **doc_kwargs)
        return await client.send_document(document=str(arquivo), **doc_kwargs)

    async def _tentativa_segura():
        try:
            return await _disparar(
                usar_thumb=has_thumb,
                usar_stream=False,
                usar_cover=has_cover,
            )
        except AttributeError as ae:
            msg_err = str(ae)
            if any(k in msg_err for k in ("write", "writable", "is_premium")):
                await _garantir_me_pyro(client)
                return await _disparar(
                    usar_thumb=False,
                    usar_stream=True,
                    usar_cover=False,
                )
            if eh_video and has_cover:
                return await _disparar(
                    usar_thumb=has_thumb,
                    usar_stream=False,
                    usar_cover=False,
                )
            raise
        except Exception as exc:
            if eh_video and has_cover and not isinstance(exc, (FloodWait, asyncio.CancelledError)):
                err_low = str(exc).lower()
                if any(k in err_low for k in ("cover", "photo", "image", "thumb", "unexpected keyword")):
                    return await _disparar(
                        usar_thumb=has_thumb,
                        usar_stream=False,
                        usar_cover=False,
                    )
            raise

    async with _get_upload_semaphore():
        return await _executar_com_floodwait(
            _tentativa_segura,
            cancel_event,
            arquivo.name,
        )


async def _upload_unico_arquivo(
    worker: dict,
    fallback_client: Optional[Client],
    fallback_chat_id: Optional[int],
    arquivo: Path,
    caption_html: str,
    reply_to: Optional[int],
    thumb_cfg: dict,
    cancel_event: asyncio.Event,
):
    client: Client = worker["client"]
    chat_id: int = worker["chat_id"]
    ext = arquivo.suffix.lower()
    eh_video = ext in VIDEO_EXTS

    inicio = time.monotonic()
    ultimo_ts = inicio
    ultimo_bytes = 0

    async def cb(atual: int, total: int):
        nonlocal ultimo_ts, ultimo_bytes
        if cancel_event.is_set():
            raise asyncio.CancelledError()
        agora = time.monotonic()
        dt = agora - ultimo_ts
        if dt >= 0.35 or atual >= total:
            vel_mb = ((atual - ultimo_bytes) / max(dt, 0.001)) / (1024 * 1024)
            ultimo_ts = agora
            ultimo_bytes = atual
            state.upload_status["file_pct"] = round((atual / max(1, total)) * 100.0, 1)
            state.upload_status["speed_mb"] = max(0.0, vel_mb)
            state.emit("status", state.upload_status)

    thumb_path: Optional[Path] = None
    cover_path: Optional[Path] = None
    temp_thumb_criada: Optional[Path] = None
    temp_cover_criada: Optional[Path] = None
    vinfo = {"duration": 0, "width": 0, "height": 0}

    if eh_video:
        vinfo = await asyncio.to_thread(inspecionar_video, arquivo)
        tmode = thumb_cfg.get("mode", "video_auto")
        if tmode in ("imagem", "video_fixo"):
            thumb_path = thumb_cfg.get("fixed_path")
            cover_path = thumb_cfg.get("fixed_cover_path")
        elif tmode == "video_auto":
            sec = min(int(thumb_cfg.get("second", 5)), max(0, vinfo["duration"] - 1))
            tok = secrets.token_hex(4)
            temp_cover_criada = TEMP_DIR / f"cv_{tok}.jpg"
            temp_thumb_criada = TEMP_DIR / f"th_{tok}.jpg"
            cover_path, thumb_path = await asyncio.to_thread(
                extrair_frame_video_hd,
                arquivo,
                sec,
                temp_cover_criada,
                temp_thumb_criada,
            )

    try:
        try:
            return await _enviar_com_client_especifico(
                client,
                chat_id,
                arquivo,
                eh_video,
                caption_html,
                reply_to,
                thumb_path,
                vinfo,
                cb,
                cancel_event,
                cover_path=cover_path,
            )
        except asyncio.CancelledError:
            raise
        except Exception as e:
            if (
                fallback_client is not None
                and fallback_chat_id is not None
                and client is not fallback_client
            ):
                state.log(
                    f"Falha no worker {worker['nome']} ({e}). Tentando conta principal...",
                    "warn",
                )
                return await _enviar_com_client_especifico(
                    fallback_client,
                    fallback_chat_id,
                    arquivo,
                    eh_video,
                    caption_html,
                    reply_to,
                    thumb_path,
                    vinfo,
                    cb,
                    cancel_event,
                    cover_path=cover_path,
                )
            raise
    finally:
        for tmp_img in (temp_thumb_criada, temp_cover_criada):
            if tmp_img and tmp_img.is_file():
                try:
                    tmp_img.unlink()
                except Exception:
                    pass


async def executar_tarefa_upload(params: dict, run_id: int):
    cancel_event = state.cancel_event
    limpar_temporarios()

    state.cfg = carregar_config()
    cfg_snapshot = json.loads(json.dumps(state.cfg))

    bots_conectados: List[Tuple[dict, Client]] = []
    db: Optional[ProgressDB] = None

    try:
        profile = SPEED_PROFILES.get(
            params.get("speed_profile", "equilibrado"), SPEED_PROFILES["equilibrado"]
        )
        parallel_conns = max(
            1, min(4, int(params.get("parallel_conns", profile["connections"])))
        )

        user_client = await state.garantir_user_client(parallel_conns=parallel_conns)
        limits = await state.atualizar_diagnostico_conta()
        assert limits is not None

        use_progress_db = bool(params.get("use_progress_db", True))
        reuse_mode = (params.get("reuse_mode") or "").strip().lower()
        remote_existing_map: Dict[str, dict] = params.get("remote_existing_map") or {}
        force_reupload = bool(params.get("force_reupload", False)) or (
            reuse_mode == "reupload"
        )

        if force_reupload:
            skip_rel_paths = set()
            remote_existing_map = {}
        else:
            skip_rel_paths = set(params.get("skip_rel_paths") or []) | set(
                remote_existing_map.keys()
            )

        enable_tables = bool(params.get("enable_tables", True))
        enable_topics = bool(
            params.get(
                "enable_topics",
                params.get("convert_existing_forum", state.cfg.get("enable_topics", True)),
            )
        )
        tag_style = params.get("tag_style", "letras000")
        tag_prefix = (params.get("tag_prefix") or "AA").strip()
        pin_general_table = bool(params.get("pin_general_table", True))
        tag_blockquote = bool(params.get("tag_blockquote", True))

        state.cfg.update(
            {
                "use_progress_db": use_progress_db,
                "enable_tables": enable_tables,
                "enable_topics": enable_topics,
                "tag_style": tag_style,
                "tag_prefix": tag_prefix,
                "pin_general_table": pin_general_table,
                "tag_blockquote": tag_blockquote,
            }
        )
        salvar_config(state.cfg)

        raiz = Path(params["root_path"].strip('"')).resolve()
        modo = params.get("org_mode", "subpastas")
        pair_materials = bool(params.get("pair_materials", True))
        plano_topicos = escanear_por_topicos(raiz, modo, pair_materials=pair_materials)
        total_arquivos = sum(
            len(arqs) for _, secoes in plano_topicos for _, arqs in secoes
        )

        state.upload_status = {
            "running": True,
            "current_file": "Preparando destino e fila...",
            "phase": "preparando",
            "file_pct": 0.0,
            "speed_mb": 0.0,
            "done": 0,
            "skipped": 0,
            "failed": 0,
            "total": total_arquivos,
        }
        state.emit("status", state.upload_status, force=True)

        if total_arquivos == 0:
            state.log("Nenhum arquivo encontrado na raiz informada.", "warn")
            return

        mapa_tags = _gerar_mapa_tags(plano_topicos, raiz, tag_style, tag_prefix)

        selected_topics = params.get("selected_topics")
        if selected_topics is not None:
            permitidos = {str(t) for t in selected_topics}
            plano_topicos = [
                (t, sec)
                for t, sec in plano_topicos
                if (t or (raiz.name or "Geral")) in permitidos
            ]
            total_arquivos = sum(
                len(arqs) for _, secoes in plano_topicos for _, arqs in secoes
            )
            state.upload_status["total"] = total_arquivos
            state.emit("status", state.upload_status, force=True)
            if total_arquivos == 0:
                state.log("Nenhum tópico marcado para envio.", "warn")
                return

        preset_id = params.get("preset_id") or cfg_snapshot.get("active_preset_id")
        preset = next(
            (p for p in cfg_snapshot["presets"] if p["id"] == preset_id),
            cfg_snapshot["presets"][0],
        )
        antiban = AntiBanManager(profile, state.log, cancel_event)
        forum_layout = params.get("forum_layout", "list")

        if params.get("use_bots", True):
            bots_conectados = await conectar_bots_ativos(
                state.cfg, cancel_event, parallel_conns=parallel_conns
            )
        if use_progress_db:
            db = ProgressDB(DB_FILE)

        thumb_cfg = await _preparar_thumb_fixa(params)
        chat_obj, target_id, eh_forum = await _resolver_ou_criar_destino(
            user_client, params, raiz, bots_conectados, forum_layout, cancel_event
        )
        if state.ghost:
            await state.ghost.forcar_offline()

        workers = await _preparar_workers(
            user_client,
            chat_obj,
            target_id,
            eh_forum,
            bots_conectados,
            params.get("use_bots", True),
            cancel_event,
        )
        pool_workers = PyrogramWorkerPool(workers)

        if importlib.util.find_spec("tgcrypto") is None:
            state.log(
                "⚠️ AVISO: 'tgcrypto' não está instalado! Sem ele, o Pyrogram usa criptografia lenta em Python puro (pyaes), travando a interface e deixando uploads muito lentos. Instale com: pip install -U tgcrypto",
                "warn",
            )
        state.log(
            f"Iniciando envio (Pyrogram): {total_arquivos} arquivo(s) | {len(plano_topicos)} tópico(s) | "
            f"DB: {'ATIVADO' if use_progress_db else 'DESATIVADO'} | "
            f"Pulando {len(skip_rel_paths)} remoto(s)",
            "info",
        )

        cache_topicos: Dict[str, int] = {}
        tabela_geral_entradas: List[dict] = []
        seq_global = 0
        limite_bot_bytes = 1950 * 1024 * 1024
        max_conta_bytes = limits["max_file_bytes"]

        for nome_topico, secoes in plano_topicos:
            if cancel_event.is_set():
                raise asyncio.CancelledError()

            nome_topico_alvo = nome_topico or (raiz.name or "Geral")
            reply_topico = (
                await obter_ou_criar_topico(
                    user_client,
                    chat_obj,
                    target_id,
                    nome_topico_alvo,
                    db,
                    cache_topicos,
                    forcar_forum=True,
                )
                if eh_forum
                else None
            )

            for sec_idx, (sec_nome, arqs) in enumerate(secoes, start=1):
                if cancel_event.is_set():
                    raise asyncio.CancelledError()

                pendentes: List[Tuple[int, Path, str, str]] = []
                lote_db_pulados: List[tuple] = []

                for i_arq, arq in enumerate(arqs, start=1):
                    seq_global += 1
                    rel = str(arq.relative_to(raiz))
                    tag_aula = mapa_tags.get(rel, f"#A{seq_global:03d}")

                    ja_no_db = (
                        db.ja_enviado(target_id, rel)
                        if (db and not force_reupload)
                        else None
                    )
                    if ja_no_db:
                        state.upload_status["skipped"] += 1
                        continue

                    if rel in skip_rel_paths:
                        info_rem = remote_existing_map.get(rel) or {}
                        state.upload_status["skipped"] += 1
                        if db and info_rem.get("msg_id"):
                            lote_db_pulados.append(
                                (
                                    int(target_id),
                                    rel,
                                    arq.stat().st_size,
                                    int(info_rem["msg_id"]),
                                    info_rem.get("topic_id") or reply_topico,
                                    nome_topico or sec_nome,
                                    sec_nome,
                                    tag_aula,
                                    seq_global,
                                    time.time(),
                                )
                            )
                        continue

                    pendentes.append((i_arq, arq, rel, tag_aula))

                if db and lote_db_pulados:
                    db.registrar_lote(lote_db_pulados)

                if not pendentes:
                    state.emit("status", state.upload_status)
                    continue

                if preset.get("usar_figurinha_invisivel") and preset.get(
                    "figurinha_posicao"
                ) in ("antes", "ambos"):
                    await _enviar_figurinha_invisivel(
                        user_client, chat_obj.id, preset, reply_topico, cancel_event
                    )

                mini_msg_id = None
                if enable_tables:
                    linhas_lista = [
                        f"{tg} - {_html.escape(a.stem)}" for _, a, _, tg in pendentes
                    ]
                    titulo_mod = (
                        f"{nome_topico} • {sec_nome}"
                        if nome_topico and nome_topico != sec_nome
                        else sec_nome
                    )
                    tkw_msg = _filtrar_kwargs_assinatura(
                        user_client.send_message,
                        _thread_kwargs(user_client.send_message, reply_topico),
                    )
                    blocos_mini: List[str] = []
                    bloco_atual: List[str] = []
                    tam_atual = 0
                    for ln in linhas_lista:
                        if bloco_atual and (tam_atual + len(ln) + 1) > 3600:
                            blocos_mini.append("\n".join(bloco_atual))
                            bloco_atual = [ln]
                            tam_atual = len(ln)
                        else:
                            bloco_atual.append(ln)
                            tam_atual += len(ln) + 1
                    if bloco_atual:
                        blocos_mini.append("\n".join(bloco_atual))

                    for b_idx, bloco_txt in enumerate(blocos_mini, start=1):
                        suf_parte = f" ({b_idx}/{len(blocos_mini)})" if len(blocos_mini) > 1 else ""
                        mini_html = (
                            f"➥ <b>{_html.escape(titulo_mod)}{suf_parte}</b>\n\n"
                            f"<blockquote>{bloco_txt}</blockquote>"
                        )
                        mini_msg = await _executar_com_floodwait(
                            lambda h=mini_html: user_client.send_message(
                                chat_obj.id,
                                h,
                                parse_mode=enums.ParseMode.HTML,
                                **tkw_msg,
                            ),
                            cancel_event,
                            f"Mini Tabela {sec_nome}{suf_parte}",
                        )
                        if mini_msg_id is None:
                            mini_msg_id = mini_msg.id
                    state.log(
                        f"Mini Tabela enviada: {titulo_mod} ({pendentes[0][3]} → {pendentes[-1][3]})",
                        "info",
                    )
                    tabela_geral_entradas.append(
                        {
                            "titulo": titulo_mod,
                            "msg_id": mini_msg_id,
                            "qtd": len(pendentes),
                            "tag_ini": pendentes[0][3],
                            "tag_fim": pendentes[-1][3],
                        }
                    )
                elif preset.get("enviar_nome_subpasta_antes"):
                    cab_html = _render_template_html(
                        preset.get("pasta_template", "{icon} **{pasta}**"),
                        {
                            "icon": preset.get("pasta_icon", "📂"),
                            "pasta": _html.escape(sec_nome),
                            "subpasta": _html.escape(sec_nome),
                            "indice": sec_idx,
                            "total_pastas": len(secoes),
                            "total_arquivos": len(arqs),
                        },
                        preset.get("pasta_block_format", "none"),
                    )
                    tkw_msg = _filtrar_kwargs_assinatura(
                        user_client.send_message,
                        _thread_kwargs(user_client.send_message, reply_topico),
                    )
                    await _executar_com_floodwait(
                        lambda: user_client.send_message(
                            chat_obj.id,
                            cab_html[:4000],
                            parse_mode=enums.ParseMode.HTML,
                            **tkw_msg,
                        ),
                        cancel_event,
                        f"cabeçalho {sec_nome}",
                    )

                for idx_local, arq, rel, tag_aula in pendentes:
                    if cancel_event.is_set():
                        raise asyncio.CancelledError()

                    tam = arq.stat().st_size
                    if tam > max_conta_bytes:
                        state.upload_status["failed"] += 1
                        state.log(
                            f"Ignorado (> limite da conta): {arq.name} ({formatar_tamanho(tam)})",
                            "warn",
                        )
                        continue

                    worker = pool_workers.escolher_worker(tam, limite_bot_bytes)

                    ext = arq.suffix.lower()
                    cat = _categoria_ext(ext)
                    dur_txt = ""
                    res_txt = ""
                    if cat == "video":
                        vmeta = await asyncio.to_thread(inspecionar_video, arq)
                        dur_txt = formatar_duracao(vmeta["duration"])
                        res_txt = f"{vmeta['height']}p" if vmeta["height"] else ""
                        tpl = preset.get("video_template", "{icon} **{nome}**")
                        icon = preset.get("video_icon", "🎬")
                        bfmt = preset.get("video_block_format", "none")
                    elif cat == "pdf":
                        tpl = preset.get("pdf_template", "{icon} **{nome}**")
                        icon = preset.get("pdf_icon", "📄")
                        bfmt = preset.get("pdf_block_format", "none")
                    else:
                        tpl = preset.get("outros_template", "{icon} **{nome}**")
                        icon = preset.get("outros_icon", "📎")
                        bfmt = preset.get("outros_block_format", "none")

                    corpo_html = _render_template_html(
                        tpl,
                        {
                            "tag": tag_aula,
                            "icon": icon,
                            "nome": _html.escape(arq.stem),
                            "arquivo": _html.escape(arq.name),
                            "pasta": _html.escape(sec_nome),
                            "subpasta": _html.escape(sec_nome),
                            "topico": _html.escape(nome_topico_alvo),
                            "indice": idx_local,
                            "total": len(arqs),
                            "tamanho": formatar_tamanho(tam),
                            "duracao": dur_txt,
                            "resolucao": res_txt,
                        },
                        bfmt,
                    )

                    if enable_tables and "{tag}" not in tpl:
                        if tag_blockquote:
                            caption_html = (
                                f"<blockquote>{tag_aula}</blockquote>\n"
                                f"<blockquote>{corpo_html}</blockquote>"
                            )
                        else:
                            caption_html = f"{tag_aula}\n{corpo_html}"
                    else:
                        caption_html = corpo_html

                    state.upload_status["phase"] = f"enviando ({worker['nome']})"
                    state.upload_status["current_file"] = f"{tag_aula} • {rel}"
                    state.upload_status["file_pct"] = 0.0
                    state.emit("status", state.upload_status, force=True)

                    try:
                        msg_env = await _upload_unico_arquivo(
                            worker,
                            user_client,
                            chat_obj.id,
                            arq,
                            caption_html,
                            reply_topico,
                            thumb_cfg,
                            cancel_event,
                        )
                        state.upload_status["done"] += 1
                        state.upload_status["file_pct"] = 100.0
                        state.emit("status", state.upload_status)

                        if db and msg_env:
                            db.registrar_upload(
                                target_id,
                                rel,
                                tam,
                                msg_env.id,
                                reply_topico,
                                nome_topico_alvo,
                                sec_nome,
                                tag_aula,
                                seq_global,
                            )
                        state.log(
                            f"[{worker['nome']}] Enviado: {arq.name} ({formatar_tamanho(tam)})",
                            "ok",
                        )
                    except asyncio.CancelledError:
                        raise
                    except Exception as e:
                        state.upload_status["failed"] += 1
                        logging.exception(f"Falha ao enviar {rel}")
                        state.log(f"Erro em {arq.name}: {e}", "error")

                    if state.ghost:
                        await state.ghost.forcar_offline()
                    await antiban.aguardar()

                if preset.get("usar_figurinha_invisivel") and preset.get(
                    "figurinha_posicao"
                ) in ("depois", "ambos"):
                    await _enviar_figurinha_invisivel(
                        user_client, chat_obj.id, preset, reply_topico, cancel_event
                    )
                gc.collect()

        if enable_tables and tabela_geral_entradas and not cancel_event.is_set():
            linhas = []
            for idx_g, ent_g in enumerate(tabela_geral_entradas, start=1):
                link = _link_mensagem(chat_obj, ent_g["msg_id"])
                linhas.append(
                    f'<b>{idx_g:02d}.</b> <a href="{link}">{_html.escape(ent_g["titulo"])}</a> — '
                    f'<code>{ent_g["qtd"]} arq.</code> ({ent_g["tag_ini"]} → {ent_g["tag_fim"]})'
                )
            texto_geral = (
                "📚 <b>TABELA GERAL — ÍNDICE COMPLETO</b>\n\n<blockquote>"
                + "\n".join(linhas)
                + "</blockquote>"
            )
            tkw_g = _filtrar_kwargs_assinatura(
                user_client.send_message,
                _thread_kwargs(user_client.send_message, 1 if eh_forum else None),
            )
            msg_geral = await _executar_com_floodwait(
                lambda: user_client.send_message(
                    chat_obj.id,
                    texto_geral[:4000],
                    parse_mode=enums.ParseMode.HTML,
                    **tkw_g,
                ),
                cancel_event,
                "Tabela Geral",
            )
            if pin_general_table and msg_geral:
                try:
                    await user_client.pin_chat_message(
                        chat_obj.id, msg_geral.id, disable_notification=True
                    )
                except Exception:
                    pass

        state.log(
            f"Upload finalizado! Enviados: {state.upload_status['done']} | "
            f"Pulados: {state.upload_status['skipped']} | Falhas: {state.upload_status['failed']}",
            "ok",
        )
    except asyncio.CancelledError:
        state.log("Upload cancelado com segurança. Pronto para novas configurações.", "warn")
    except Exception as e:
        logging.exception("Erro em executar_tarefa_upload")
        state.log(f"Erro no upload: {e}", "error")
    finally:
        if db:
            db.close()
        for _, b_client in bots_conectados:
            try:
                await asyncio.wait_for(b_client.stop(), timeout=2.0)
            except Exception:
                pass
        if state.ghost:
            try:
                await state.ghost.forcar_offline()
            except Exception:
                pass
        limpar_temporarios()
        gc.collect()
        if run_id == state.active_run_id:
            state.upload_status["running"] = False
            state.upload_status["speed_mb"] = 0.0
            state.upload_status["phase"] = (
                "cancelado" if cancel_event.is_set() else "concluido"
            )
            state.emit("status", state.upload_status, force=True)
            state.upload_task = None


# ======================== ABA ORGANIZAR (INDEPENDENTE DO DB) ========================


def _chave_ordem_item_organizacao(item: dict):
    rel = (item.get("rel_path") or item.get("name") or "").replace("\\", "/")
    partes = [p for p in rel.split("/") if p]
    if not partes:
        return [natural_sort_key(item.get("name") or "")]
    return [natural_sort_key(p) for p in partes]


def _rotulo_item_mensagem(msg, fallback_title: str) -> str:
    minfo = _extrair_info_midia_pyro(msg) or {}
    if minfo.get("name"):
        return Path(minfo["name"]).stem
    legenda_txt = getattr(msg, "caption", None) or getattr(msg, "text", None) or ""
    for ln in legenda_txt.splitlines():
        limpo = ln.strip()
        if limpo and not re.fullmatch(r"#[A-Za-z0-9_]+", limpo):
            return limpo[:80]
    return f"{fallback_title} #{msg.id}"


async def coletar_modulos_origem(
    user_client: Client,
    source_id: int,
    topic_id: Optional[int] = None,
    only_pdf_mp4: bool = True,
    include_text_messages: bool = False,
) -> Tuple[object, List[dict], int]:
    """
    Lê mensagens diretamente do Telegram (sem depender de ter sido upado pelo script)
    para montar os módulos/itens do chat ou de um único tópico selecionado,
    preservando a ordem cronológica original (vídeos + PDFs + mensagens de texto juntos),
    mantendo baixo uso de RAM e registrando diagnóstico completo no monitor.
    """
    source_chat = await user_client.get_chat(source_id)
    eh_forum, topicos_lista = await _listar_topicos_seguro(user_client, source_chat)
    topic_titles: Dict[int, str] = {t["id"]: t["title"] for t in topicos_lista}

    modulos_mapa: Dict[str, dict] = {}
    seen_msg_ids: set = set()
    ignorados = 0
    total_videos = 0
    total_pdfs = 0
    total_texts = 0
    tipos_ignorados: Dict[str, int] = {}
    lidas = 0

    def _registrar_msg(msg, m_key: str, m_title: str):
        nonlocal ignorados, total_videos, total_pdfs, total_texts
        mid = getattr(msg, "id", None)
        if mid is None or mid in seen_msg_ids:
            return
        seen_msg_ids.add(mid)

        minfo = _extrair_info_midia_pyro(msg)
        if not minfo:
            # Mensagem de texto puro (sem mídia)
            if include_text_messages:
                if getattr(msg, "service", None):
                    return
                txt_puro = str(getattr(msg, "text", None) or "").strip()
                if not txt_puro:
                    return
                total_texts += 1
                primeira_linha = next((ln.strip() for ln in txt_puro.splitlines() if ln.strip()), f"Mensagem #{mid}")
                modulos_mapa.setdefault(m_key, {"key": m_key, "title": m_title, "items": []})[
                    "items"
                ].append(
                    {
                        "msg_id": int(mid),
                        "name": primeira_linha[:80],
                        "file_name": "",
                        "rel_path": primeira_linha[:80],
                        "tag": "",
                        "is_video": False,
                        "is_pdf": False,
                        "is_text": True,
                        "kind": "text",
                        "caption_orig": txt_puro[:2000],
                    }
                )
            return
        if only_pdf_mp4 and not (minfo["is_video"] or minfo["is_pdf"]):
            ignorados += 1
            chave_ign = f"{minfo['kind']}({minfo['ext'] or minfo['mime'] or 'sem_ext'})"
            tipos_ignorados[chave_ign] = tipos_ignorados.get(chave_ign, 0) + 1
            return

        if minfo["is_video"]:
            total_videos += 1
        elif minfo["is_pdf"]:
            total_pdfs += 1

        nome_arq = _rotulo_item_mensagem(msg, m_title)
        cap_orig = str(getattr(msg, "caption", None) or "").strip()
        modulos_mapa.setdefault(m_key, {"key": m_key, "title": m_title, "items": []})[
            "items"
        ].append(
            {
                "msg_id": int(mid),
                "name": nome_arq,
                "file_name": str(minfo.get("name") or ""),
                "rel_path": nome_arq,
                "tag": "",
                "is_video": bool(minfo["is_video"]),
                "is_pdf": bool(minfo["is_pdf"]),
                "is_text": False,
                "kind": minfo["kind"],
                "caption_orig": cap_orig[:2000],
            }
        )

    if topic_id is not None:
        tid_alvo = int(topic_id)
        titulo_topico = topic_titles.get(tid_alvo, f"Tópico {tid_alvo}")
        m_key = f"topic_{tid_alvo}"
        achou_via_replies = False

        if tid_alvo != 1 and hasattr(user_client, "get_discussion_replies"):
            try:
                async for msg in user_client.get_discussion_replies(
                    source_chat.id, tid_alvo
                ):
                    lidas += 1
                    if lidas % 80 == 0:
                        await asyncio.sleep(0.01)
                    _registrar_msg(msg, m_key, titulo_topico)
                    achou_via_replies = True
            except Exception as e_rep:
                state.log(
                    f"Aviso ao ler replies do tópico {tid_alvo} ({e_rep}); varrendo histórico completo...",
                    "warn",
                )
                achou_via_replies = False

        # Também varre o histórico se replies falhou, veio vazio ou veio sem vídeos (deduplicado por seen_msg_ids)
        if (
            not achou_via_replies
            or not modulos_mapa.get(m_key, {}).get("items")
            or total_videos == 0
        ):
            async for msg in user_client.get_chat_history(source_chat.id):
                lidas += 1
                if lidas % 80 == 0:
                    await asyncio.sleep(0.01)
                top_ref = _topico_id_da_mensagem(msg)
                if tid_alvo == 1:
                    if top_ref is not None and top_ref != 1 and top_ref in topic_titles:
                        continue
                elif top_ref != tid_alvo:
                    continue
                _registrar_msg(msg, m_key, titulo_topico)
    else:
        async for msg in user_client.get_chat_history(source_chat.id):
            lidas += 1
            if lidas % 80 == 0:
                await asyncio.sleep(0.01)
            top_ref = _topico_id_da_mensagem(msg)
            if eh_forum and top_ref and top_ref in topic_titles:
                m_key = f"topic_{top_ref}"
                m_title = topic_titles[top_ref]
            elif eh_forum:
                m_key = "topic_1"
                m_title = topic_titles.get(1, "Geral")
            else:
                m_key = getattr(source_chat, "title", "Acervo")
                m_title = m_key
            _registrar_msg(msg, m_key, m_title)

    if state.ghost:
        await state.ghost.forcar_offline()

    chaves_ordenadas = sorted(
        modulos_mapa.keys(),
        key=lambda k: natural_sort_key(modulos_mapa[k]["title"]),
    )

    modulos_lista: List[dict] = []
    amostra_ordem: List[str] = []
    for k in chaves_ordenadas:
        m = modulos_mapa[k]
        # Mantém a ordem cronológica real do Telegram (msg_id crescente) para não separar vídeos dos PDFs
        itens_ordenados = sorted(m["items"], key=lambda it: int(it["msg_id"]))
        for it in itens_ordenados:
            if len(amostra_ordem) < 6:
                rot = "VÍDEO" if it.get("is_video") else ("MSG" if it.get("is_text") else "PDF")
                amostra_ordem.append(f"[{rot}] {it['name'][:28]}")
        modulos_lista.append(
            {
                "key": m["key"],
                "title": m["title"],
                "count": len(itens_ordenados),
                "sampleLessons": [it["name"] for it in itens_ordenados[:4]],
                "items": itens_ordenados,
            }
        )

    resumo_ign = ""
    if tipos_ignorados:
        detalhes = ", ".join(
            f"{k}: {v}"
            for k, v in sorted(tipos_ignorados.items(), key=lambda x: -x[1])[:6]
        )
        resumo_ign = f" | Ignorados ({ignorados}): {detalhes}"

    state.log(
        f"Diagnóstico da origem ({lidas} msgs lidas): {total_videos} vídeo(s), {total_pdfs} PDF(s)"
        f"{f' e {total_texts} mensagem(ns)' if include_text_messages else ''} "
        f"em {len(modulos_lista)} módulo(s){resumo_ign}",
        "info" if (total_videos > 0 or total_texts > 0) else "warn",
    )
    if amostra_ordem:
        state.log("Primeiros itens na fila (ordem original): " + " → ".join(amostra_ordem), "info")

    gc.collect()
    return source_chat, modulos_lista, ignorados


async def _preparar_workers_organizar(
    user_client: Client,
    source_chat,
    dest_chat,
    use_bots: bool,
    cancel_event: asyncio.Event,
) -> Tuple[List[dict], List[Tuple[dict, Client]]]:
    workers = [
        {
            "nome": "ContaPrincipal",
            "client": user_client,
            "src_id": source_chat.id,
            "dest_id": dest_chat.id,
        }
    ]
    bots_conectados: List[Tuple[dict, Client]] = []
    if not use_bots:
        return workers, bots_conectados

    bots_conectados = await conectar_bots_ativos(state.cfg, cancel_event)
    if not bots_conectados:
        return workers, bots_conectados

    eh_forum_src = bool(getattr(source_chat, "is_forum", False))
    eh_forum_dest = bool(getattr(dest_chat, "is_forum", False))
    peer_dest = await user_client.resolve_peer(dest_chat.id)
    peer_src = await user_client.resolve_peer(source_chat.id)

    direitos_bot = ChatAdminRights(
        post_messages=True,
        edit_messages=True,
        delete_messages=True,
        invite_users=False,
    )

    for b_info, b_client in bots_conectados:
        if cancel_event.is_set():
            raise asyncio.CancelledError()
        uname = b_info.get("username")
        if not uname:
            continue
        try:
            bot_user = await user_client.resolve_peer(uname)
            try:
                await user_client.invoke(
                    EditAdmin(
                        channel=peer_dest,
                        user_id=bot_user,
                        admin_rights=direitos_bot,
                        rank="Organizador",
                    )
                )
            except Exception:
                pass
            try:
                await user_client.invoke(
                    EditAdmin(
                        channel=peer_src,
                        user_id=bot_user,
                        admin_rights=direitos_bot,
                        rank="Leitor",
                    )
                )
            except Exception:
                pass

            b_dest = await resolver_chat_para_bot(
                user_client, dest_chat, b_info, b_client, dest_chat.id, eh_forum_dest
            )
            b_src = await resolver_chat_para_bot(
                user_client, source_chat, b_info, b_client, source_chat.id, eh_forum_src
            )
            if b_dest and b_src:
                workers.append(
                    {
                        "nome": b_info["nome"],
                        "client": b_client,
                        "src_id": b_src.id,
                        "dest_id": b_dest.id,
                    }
                )
                state.log(f"Bot '{b_info['nome']}' pronto na rotação do Organizar.", "ok")
        except Exception as e:
            state.log(f"Bot '{b_info['nome']}' ignorado no Organizar: {e}", "warn")

    return workers, bots_conectados


ELEMENTOS_REMOVER_LEGENDA = [
    "Versão para impressão",
    "(QA)",
    "(QB)",
    "(PDF)",
    "PDF",
]


def _limpar_nome_topico(nome: str) -> str:
    txt = str(nome or "").strip()
    if "/" in txt:
        partes = [p.strip() for p in txt.split("/") if p.strip()]
        txt = partes[-1] if partes else txt

    txt = re.sub(
        r"\.(pdf|mp4|mkv|mov|avi|webm|m4v|ts|flv|wmv|mpeg|mpg|3gp|m2ts|ogv)$",
        "",
        txt,
        flags=re.IGNORECASE,
    )
    txt = re.sub(
        r"\b(pdf|vers[aã]o\s+para\s+impress[aã]o)\b", "", txt, flags=re.IGNORECASE
    )
    txt = re.sub(r"\((?:qa|qb|pdf)\)", "", txt, flags=re.IGNORECASE)
    txt = txt.replace("_", " ")
    txt = re.sub(r"^\d+\s*[—\-–]\s*\d+\.?\s*", "", txt)
    txt = re.sub(r"^\d+[\.\-\s_]+", "", txt)
    txt = re.sub(r"\s{2,}", " ", txt).strip(" -—–.")
    return txt or "Tópico"


def _limpar_legenda_midia(
    legenda: str,
    eh_video: bool = False,
    strip_hashtags: bool = True,
    strip_meta: bool = True,
) -> str:
    if not legenda:
        return ""

    linhas_limpas = []
    for linha in legenda.splitlines():
        ln = linha.strip()
        if not ln:
            continue
        if strip_hashtags and re.fullmatch(r"[\s•\-–—|]*#[A-Za-z0-9_]+[\s•\-–—|]*", ln):
            continue
        if strip_meta:
            if ln.startswith(("📂", "📁", "💾", "📦", "📏", "⏳", "⏱", "📐", "🎞")) or " / " in ln:
                continue
            if re.fullmatch(
                r"(?:tamanho|size|dura[cç][aã]o|duration|resolu[cç][aã]o|qualidade)\s*:?.*",
                ln,
                flags=re.IGNORECASE,
            ):
                continue
            if re.fullmatch(
                r"[\d.,]+\s*(?:kb|mb|gb|tb|bytes|p|fps|kbps|mbps)(?:\s*[•|\-–—/]\s*[\d:.,]+\s*(?:kb|mb|gb|p|min|seg|h)?)*",
                ln,
                flags=re.IGNORECASE,
            ):
                continue
            if re.fullmatch(r"\d{1,2}:\d{2}(?::\d{2})?", ln):
                continue

        if strip_hashtags:
            ln = re.sub(r"(?:^|\s)#[A-Za-z0-9_]+(?=\s|$|[•\-–—:,;])", " ", ln)

        if strip_meta:
            ln = re.sub(
                r"(?:[•|\-–—]\s*)?(?:💾|📦|📏|⏱|⏳|📐)?\s*(?:tamanho|dura[cç][aã]o|resolu[cç][aã]o)?\s*:?\s*"
                r"(?:\d+(?:[.,]\d+)?\s*(?:kb|mb|gb|tb)|\d{1,2}:\d{2}(?::\d{2})?|\b(?:2160|1440|1080|720|480|360)p\b)",
                " ",
                ln,
                flags=re.IGNORECASE,
            )

        for termo in ELEMENTOS_REMOVER_LEGENDA:
            ln = re.sub(re.escape(termo), "", ln, flags=re.IGNORECASE)

        ln = ln.replace("_", " ")
        ln = re.sub(r"\s{2,}", " ", ln).strip(" -—–•|:")
        if ln:
            linhas_limpas.append(ln)

    return "\n".join(linhas_limpas)


def _preparar_capa_video_org(video_cover_cfg: dict) -> Optional[Path]:
    if not isinstance(video_cover_cfg, dict) or not video_cover_cfg.get("enabled"):
        return None
    raw_path = str(video_cover_cfg.get("path") or "").strip().strip('"')
    if not raw_path:
        return None
    origem = Path(raw_path).expanduser()
    if not origem.is_file():
        raise FileNotFoundError(f"Imagem de capa para vídeos não encontrada: {origem}")
    dest_hd = TEMP_DIR / "org_video_cover_hd.jpg"
    capa_ok = preparar_imagem_capa_hd(origem, dest_hd)
    if not capa_ok:
        raise ValueError("Não foi possível processar a imagem de capa em alta qualidade. Use JPG, PNG ou WEBP válido.")
    return capa_ok


def _preparar_capa_pdf_org(pdf_cover_cfg: dict) -> Optional[Path]:
    if not isinstance(pdf_cover_cfg, dict) or not pdf_cover_cfg.get("enabled"):
        return None
    raw_path = str(pdf_cover_cfg.get("path") or "").strip().strip('"')
    if not raw_path:
        return None
    origem = Path(raw_path).expanduser()
    if not origem.is_file():
        raise FileNotFoundError(f"Imagem de capa quadrada para PDFs não encontrada: {origem}")
    dest_sq = TEMP_DIR / "org_pdf_cover_square.jpg"
    capa_ok = preparar_imagem_capa_pdf_quadrada(origem, dest_sq)
    if not capa_ok:
        raise ValueError("Não foi possível processar a capa quadrada de PDF. Use JPG, PNG ou WEBP válido.")
    return capa_ok


async def _org_enviar_pdf_com_capa_quadrada(
    user_client: Client,
    dest_id: int,
    orig_msg,
    legenda_curta: str,
    reply_to: Optional[int],
    cancel_event: asyncio.Event,
    rotulo: str,
    rate_limiter: Optional[OrganizeRateLimiter],
    pdf_cover_state: dict,
):
    """
    Aplica capa quadrada (320x320, Q98 4:4:4) em PDFs no Organizar.
    Como o protocolo MTProto do Telegram não permite alterar 'thumb' de documentos
    via file_id (InputMediaDocument não possui campo thumb), faz streaming rápido
    direto na RAM (BytesIO, sem tocar no disco para PDFs <= 50 MB) e envia com thumb.
    """
    cover_sq: Optional[Path] = pdf_cover_state.get("path")
    if not _imagem_valida(cover_sq):
        return None

    doc_obj = getattr(orig_msg, "document", None)
    if doc_obj is None:
        return None

    file_name = str(getattr(doc_obj, "file_name", None) or f"documento_{getattr(orig_msg, 'id', 0)}.pdf")
    file_size = int(getattr(doc_obj, "file_size", 0) or 0)
    usar_ram = file_size <= (50 * 1024 * 1024)
    tmp_disk_path: Optional[Path] = None
    mem_stream = None

    try:
        if usar_ram:
            mem_stream = await _executar_com_floodwait(
                lambda: user_client.download_media(orig_msg, in_memory=True),
                cancel_event,
                f"buffer RAM {file_name}",
                rate_limiter=rate_limiter,
            )
            if mem_stream is None:
                return None
            if hasattr(mem_stream, "seek"):
                mem_stream.seek(0)
            mem_stream.name = file_name
            doc_input = mem_stream
        else:
            tmp_disk_path = TEMP_DIR / f"org_pdf_{secrets.token_hex(4)}_{Path(file_name).name}"
            dl = await _executar_com_floodwait(
                lambda p=str(tmp_disk_path): user_client.download_media(orig_msg, file_name=p),
                cancel_event,
                f"cache temp {file_name}",
                rate_limiter=rate_limiter,
            )
            if not dl or not Path(dl).is_file():
                return None
            tmp_disk_path = Path(dl)
            doc_input = str(tmp_disk_path)

        tkw_d = _thread_kwargs(user_client.send_document, reply_to)
        doc_kw = _filtrar_kwargs_assinatura(
            user_client.send_document,
            {
                "chat_id": dest_id,
                "document": doc_input,
                "thumb": str(cover_sq),
                "file_name": file_name,
                "caption": legenda_curta if legenda_curta else "",
                "parse_mode": enums.ParseMode.HTML if legenda_curta else None,
                "force_document": True,
                **tkw_d,
            },
        )
        return await _executar_com_floodwait(
            lambda kw=doc_kw: user_client.send_document(**kw),
            cancel_event,
            f"{rotulo} (capa quadrada PDF)",
            rate_limiter=rate_limiter,
        )
    except asyncio.CancelledError:
        raise
    except Exception as e_pdf_cov:
        state.log(
            f"Aviso ao aplicar capa quadrada no PDF '{file_name}': {e_pdf_cov}. Usando cópia padrão...",
            "warn",
        )
        return None
    finally:
        if mem_stream is not None and hasattr(mem_stream, "close"):
            try:
                mem_stream.close()
            except Exception:
                pass
        if tmp_disk_path and tmp_disk_path.is_file():
            try:
                tmp_disk_path.unlink()
            except Exception:
                pass


def _extrair_cover_file_id_msg(sent_msg) -> Optional[str]:
    v_sent = getattr(sent_msg, "video", None)
    if v_sent is None:
        return None
    for attr in ("cover", "video_cover"):
        c_obj = getattr(v_sent, attr, None)
        if c_obj is None:
            continue
        fid = getattr(c_obj, "file_id", None)
        if fid:
            return str(fid)
        if isinstance(c_obj, (list, tuple)) and c_obj:
            fid_last = getattr(c_obj[-1], "file_id", None)
            if fid_last:
                return str(fid_last)
    return None


async def _org_enviar_video_com_capa_sem_download(
    user_client: Client,
    dest_id: int,
    orig_msg,
    file_id: str,
    legenda_curta: str,
    reply_to: Optional[int],
    cancel_event: asyncio.Event,
    rotulo: str,
    rate_limiter: Optional[OrganizeRateLimiter],
    video_cover_state: dict,
):
    """
    Troca a capa do vídeo em Full HD SEM baixar o vídeo:
    reenvia o vídeo por referência (file_id) aplicando cover/video_cover.
    Reutiliza o file_id da capa após o primeiro envio para máxima velocidade.
    """
    cover_path: Optional[Path] = video_cover_state.get("path")
    if not _imagem_valida(cover_path):
        return None

    sig_params = inspect.signature(user_client.send_video).parameters
    cover_param = (
        "cover"
        if "cover" in sig_params
        else ("video_cover" if "video_cover" in sig_params else None)
    )

    if cover_param is None:
        if not video_cover_state.get("warned_unsupported"):
            video_cover_state["warned_unsupported"] = True
            state.log(
                "Sua biblioteca Pyrogram atual não possui o parâmetro 'cover' em send_video "
                "para trocar capa sem download. Atualize com 'pip install -U kurigram' "
                "para ativar a troca instantânea de capa em Full HD. Enviando sem alterar a capa.",
                "warn",
            )
        return None

    vid_obj = getattr(orig_msg, "video", None)
    tkw_v = _thread_kwargs(user_client.send_video, reply_to)
    texto_puro = re.sub(r"<[^>]+>", "", legenda_curta).strip()[:1024]

    async def _disparar_cover(cover_arg: str, usar_html: bool):
        base_kw = {
            "chat_id": dest_id,
            "video": file_id,
            cover_param: cover_arg,
            "caption": (legenda_curta or None) if usar_html else (texto_puro or None),
            "parse_mode": (enums.ParseMode.HTML if legenda_curta else None) if usar_html else None,
            "duration": int(getattr(vid_obj, "duration", 0) or 0),
            "width": int(getattr(vid_obj, "width", 0) or 0),
            "height": int(getattr(vid_obj, "height", 0) or 0),
            "supports_streaming": True,
            **tkw_v,
        }
        vid_kw = _filtrar_kwargs_assinatura(user_client.send_video, base_kw)
        return await _executar_com_floodwait(
            lambda kw=vid_kw: user_client.send_video(**kw),
            cancel_event,
            f"{rotulo} (capa HD sem download)",
            rate_limiter=rate_limiter,
        )

    cached_fid = video_cover_state.get("file_id")
    tentativas_cover = [cached_fid, str(cover_path)] if cached_fid else [str(cover_path)]

    for idx_t, cover_arg in enumerate(tentativas_cover):
        try:
            sent_msg = await _disparar_cover(cover_arg, usar_html=True)
            novo_fid = _extrair_cover_file_id_msg(sent_msg)
            if novo_fid:
                video_cover_state["file_id"] = novo_fid
            return sent_msg
        except asyncio.CancelledError:
            raise
        except Exception as e_cov:
            if idx_t == 0 and cached_fid:
                video_cover_state["file_id"] = None
                continue
            if texto_puro and legenda_curta != texto_puro:
                try:
                    sent_msg = await _disparar_cover(str(cover_path), usar_html=False)
                    novo_fid = _extrair_cover_file_id_msg(sent_msg)
                    if novo_fid:
                        video_cover_state["file_id"] = novo_fid
                    return sent_msg
                except asyncio.CancelledError:
                    raise
                except Exception:
                    pass
            state.log(
                f"Aviso ao aplicar nova capa HD sem download em '{rotulo}': {e_cov}. "
                "Usando envio padrão sem baixar o vídeo...",
                "warn",
            )
            return None

    return None


async def _org_enviar_midia_limpa(
    user_client: Client,
    source_id: int,
    dest_id: int,
    orig_msg,
    nova_legenda_html: str,
    cancel_event: asyncio.Event,
    rotulo: str,
    reply_to: Optional[int] = None,
    rate_limiter: Optional[OrganizeRateLimiter] = None,
    video_cover_state: Optional[dict] = None,
    pdf_cover_state: Optional[dict] = None,
):
    """
    Envio resiliente para vídeos e PDFs no Organizar:
    0a) Se troca de capa HD estiver ativa e item for vídeo: send_video por file_id + video_cover/cover (ZERO download!)
    0b) Se capa quadrada de PDF estiver ativa e item for PDF: streaming em RAM (BytesIO) + thumb 320x320 Q98 4:4:4
    1) copy_message com legenda limpa HTML
    2) Reenvio direto por file_id (send_video / send_animation / send_video_note / send_document)
    3) copy_message sem sobrescrever legenda
    4) forward_messages com parâmetros filtrados pela assinatura real do Pyrogram (sem drop_author inválido)
    """
    legenda_curta = (nova_legenda_html or "")[:1024]
    minfo = _extrair_info_midia_pyro(orig_msg) or {}
    file_id = minfo.get("file_id")
    kind = (minfo.get("kind") or "").lower()

    # Camada 0a: Troca instantânea de capa em Full HD SEM baixar o vídeo
    if (
        video_cover_state
        and video_cover_state.get("path")
        and file_id
        and (kind == "video" or bool(minfo.get("is_video")))
    ):
        sent_com_capa = await _org_enviar_video_com_capa_sem_download(
            user_client,
            dest_id,
            orig_msg,
            file_id,
            legenda_curta,
            reply_to,
            cancel_event,
            rotulo,
            rate_limiter,
            video_cover_state,
        )
        if sent_com_capa is not None:
            return sent_com_capa

    # Camada 0b: Capa quadrada (1:1, 320x320 Q98 4:4:4) em PDFs via streaming rápido em RAM
    if (
        pdf_cover_state
        and pdf_cover_state.get("path")
        and not bool(minfo.get("is_video"))
        and (bool(minfo.get("is_pdf")) or kind == "document")
    ):
        sent_pdf_capa = await _org_enviar_pdf_com_capa_quadrada(
            user_client,
            dest_id,
            orig_msg,
            legenda_curta,
            reply_to,
            cancel_event,
            rotulo,
            rate_limiter,
            pdf_cover_state,
        )
        if sent_pdf_capa is not None:
            return sent_pdf_capa

    # Camada 1: copy_message com legenda limpa
    try:
        tkw_copy = _thread_kwargs(user_client.copy_message, reply_to)
        copy_kw = _filtrar_kwargs_assinatura(
            user_client.copy_message,
            {
                "chat_id": dest_id,
                "from_chat_id": source_id,
                "message_id": orig_msg.id,
                "caption": legenda_curta if legenda_curta else "",
                "parse_mode": enums.ParseMode.HTML if legenda_curta else None,
                **tkw_copy,
            },
        )
        return await _executar_com_floodwait(
            lambda kw=copy_kw: user_client.copy_message(**kw),
            cancel_event,
            rotulo,
            rate_limiter=rate_limiter,
        )
    except asyncio.CancelledError:
        raise
    except Exception as e_copy:
        state.log(
            f"Aviso na camada 1 (copy) em '{rotulo}': {e_copy}. Tentando envio direto por file_id...",
            "warn",
        )

    # Camada 2: Envio direto por file_id (instantâneo, sem baixar/reupar)
    if file_id:
        texto_puro = re.sub(r"<[^>]+>", "", legenda_curta).strip()[:1024]
        try:
            if kind == "video":
                vid_obj = getattr(orig_msg, "video", None)
                tkw_v = _thread_kwargs(user_client.send_video, reply_to)
                vid_kw = _filtrar_kwargs_assinatura(
                    user_client.send_video,
                    {
                        "chat_id": dest_id,
                        "video": file_id,
                        "caption": legenda_curta or None,
                        "parse_mode": enums.ParseMode.HTML if legenda_curta else None,
                        "duration": int(getattr(vid_obj, "duration", 0) or 0),
                        "width": int(getattr(vid_obj, "width", 0) or 0),
                        "height": int(getattr(vid_obj, "height", 0) or 0),
                        "supports_streaming": True,
                        **tkw_v,
                    },
                )
                return await _executar_com_floodwait(
                    lambda kw=vid_kw: user_client.send_video(**kw),
                    cancel_event,
                    f"{rotulo} (file_id vídeo)",
                    rate_limiter=rate_limiter,
                )
            if kind == "animation":
                tkw_a = _thread_kwargs(user_client.send_animation, reply_to)
                anim_kw = _filtrar_kwargs_assinatura(
                    user_client.send_animation,
                    {
                        "chat_id": dest_id,
                        "animation": file_id,
                        "caption": legenda_curta or None,
                        "parse_mode": enums.ParseMode.HTML if legenda_curta else None,
                        **tkw_a,
                    },
                )
                return await _executar_com_floodwait(
                    lambda kw=anim_kw: user_client.send_animation(**kw),
                    cancel_event,
                    f"{rotulo} (file_id animação)",
                    rate_limiter=rate_limiter,
                )
            if kind == "video_note":
                tkw_vn = _thread_kwargs(user_client.send_video_note, reply_to)
                vn_kw = _filtrar_kwargs_assinatura(
                    user_client.send_video_note,
                    {
                        "chat_id": dest_id,
                        "video_note": file_id,
                        **tkw_vn,
                    },
                )
                return await _executar_com_floodwait(
                    lambda kw=vn_kw: user_client.send_video_note(**kw),
                    cancel_event,
                    f"{rotulo} (file_id video_note)",
                    rate_limiter=rate_limiter,
                )
            tkw_d = _thread_kwargs(user_client.send_document, reply_to)
            doc_kw = _filtrar_kwargs_assinatura(
                user_client.send_document,
                {
                    "chat_id": dest_id,
                    "document": file_id,
                    "caption": legenda_curta or None,
                    "parse_mode": enums.ParseMode.HTML if legenda_curta else None,
                    **tkw_d,
                },
            )
            return await _executar_com_floodwait(
                lambda kw=doc_kw: user_client.send_document(**kw),
                cancel_event,
                f"{rotulo} (file_id documento)",
                rate_limiter=rate_limiter,
            )
        except asyncio.CancelledError:
            raise
        except Exception as e_fid:
            state.log(
                f"Aviso na camada 2 (file_id) em '{rotulo}': {e_fid}. Tentando cópia simples...",
                "warn",
            )
            # Sub-tentativa em texto simples caso o erro tenha sido na legenda HTML
            if texto_puro and kind in ("video", "animation", "document"):
                try:
                    fn_map = {
                        "video": (user_client.send_video, "video"),
                        "animation": (user_client.send_animation, "animation"),
                        "document": (user_client.send_document, "document"),
                    }
                    send_fn, media_arg = fn_map[kind]
                    tkw_p = _thread_kwargs(send_fn, reply_to)
                    plain_kw = _filtrar_kwargs_assinatura(
                        send_fn,
                        {
                            "chat_id": dest_id,
                            media_arg: file_id,
                            "caption": texto_puro,
                            **tkw_p,
                        },
                    )
                    return await _executar_com_floodwait(
                        lambda fn=send_fn, kw=plain_kw: fn(**kw),
                        cancel_event,
                        f"{rotulo} (file_id texto simples)",
                        rate_limiter=rate_limiter,
                    )
                except asyncio.CancelledError:
                    raise
                except Exception:
                    pass

    # Camada 3: copy_message sem sobrescrever legenda
    try:
        tkw_copy_raw = _thread_kwargs(user_client.copy_message, reply_to)
        copy_raw_kw = _filtrar_kwargs_assinatura(
            user_client.copy_message,
            {
                "chat_id": dest_id,
                "from_chat_id": source_id,
                "message_id": orig_msg.id,
                **tkw_copy_raw,
            },
        )
        return await _executar_com_floodwait(
            lambda kw=copy_raw_kw: user_client.copy_message(**kw),
            cancel_event,
            f"{rotulo} (cópia sem legenda)",
            rate_limiter=rate_limiter,
        )
    except asyncio.CancelledError:
        raise
    except Exception as e_copy_raw:
        state.log(
            f"Aviso na camada 3 (copy simples) em '{rotulo}': {e_copy_raw}. Encaminhando...",
            "warn",
        )

    # Camada 4: forward_messages adaptado à assinatura real do Pyrogram
    tkw_fwd = _thread_kwargs(user_client.forward_messages, reply_to)
    fwd_kw = _filtrar_kwargs_assinatura(
        user_client.forward_messages,
        {
            "chat_id": dest_id,
            "from_chat_id": source_id,
            "message_ids": orig_msg.id,
            "hide_sender_name": True,
            "drop_author": True,
            **tkw_fwd,
        },
    )
    return await _executar_com_floodwait(
        lambda kw=fwd_kw: user_client.forward_messages(**kw),
        cancel_event,
        f"{rotulo} (encaminhar)",
        rate_limiter=rate_limiter,
    )


async def executar_tarefa_organizar(params: dict, run_id: int):
    cancel_event = state.cancel_event
    state.cfg = carregar_config()
    org_bots: List[Tuple[dict, Client]] = []

    async def _enviar_capa_no_destino(
        client_obj: Client,
        destino_id: int,
        media_type: str,
        media_path: str,
        caption_html: str,
        rotulo: str,
        reply_to: Optional[int] = None,
        rate_limiter: Optional[OrganizeRateLimiter] = None,
    ):
        caminho = Path(media_path.strip('"')).expanduser() if media_path else None
        tem_midia = media_type != "none" and caminho and caminho.is_file()

        if not tem_midia:
            if caption_html.strip():
                tkw_m = _filtrar_kwargs_assinatura(
                    client_obj.send_message,
                    _thread_kwargs(client_obj.send_message, reply_to),
                )
                for i in range(0, len(caption_html), 3900):
                    pedaco = caption_html[i : i + 3900]
                    await _executar_com_floodwait(
                        lambda p=pedaco: client_obj.send_message(
                            destino_id, p, parse_mode=enums.ParseMode.HTML, **tkw_m
                        ),
                        cancel_event,
                        rotulo,
                        rate_limiter=rate_limiter,
                    )
            return

        send_fn = client_obj.send_video if media_type == "video" else client_obj.send_photo
        tkw_f = _filtrar_kwargs_assinatura(send_fn, _thread_kwargs(send_fn, reply_to))

        if len(caption_html) <= 1024:
            if media_type == "video":
                vid_kw = _filtrar_kwargs_assinatura(
                    client_obj.send_video,
                    {
                        "chat_id": destino_id,
                        "video": str(caminho),
                        "caption": caption_html or None,
                        "parse_mode": enums.ParseMode.HTML if caption_html else None,
                        "supports_streaming": True,
                        **tkw_f,
                    },
                )
                await _executar_com_floodwait(
                    lambda kw=vid_kw: client_obj.send_video(**kw),
                    cancel_event,
                    rotulo,
                    rate_limiter=rate_limiter,
                )
            else:
                pho_kw = _filtrar_kwargs_assinatura(
                    client_obj.send_photo,
                    {
                        "chat_id": destino_id,
                        "photo": str(caminho),
                        "caption": caption_html or None,
                        "parse_mode": enums.ParseMode.HTML if caption_html else None,
                        **tkw_f,
                    },
                )
                await _executar_com_floodwait(
                    lambda kw=pho_kw: client_obj.send_photo(**kw),
                    cancel_event,
                    rotulo,
                    rate_limiter=rate_limiter,
                )
        else:
            if media_type == "video":
                vid_kw = _filtrar_kwargs_assinatura(
                    client_obj.send_video,
                    {
                        "chat_id": destino_id,
                        "video": str(caminho),
                        "supports_streaming": True,
                        **tkw_f,
                    },
                )
                await _executar_com_floodwait(
                    lambda kw=vid_kw: client_obj.send_video(**kw),
                    cancel_event,
                    f"{rotulo} (mídia)",
                    rate_limiter=rate_limiter,
                )
            else:
                pho_kw = _filtrar_kwargs_assinatura(
                    client_obj.send_photo,
                    {
                        "chat_id": destino_id,
                        "photo": str(caminho),
                        **tkw_f,
                    },
                )
                await _executar_com_floodwait(
                    lambda kw=pho_kw: client_obj.send_photo(**kw),
                    cancel_event,
                    f"{rotulo} (mídia)",
                    rate_limiter=rate_limiter,
                )
            tkw_m = _filtrar_kwargs_assinatura(
                client_obj.send_message,
                _thread_kwargs(client_obj.send_message, reply_to),
            )
            for i in range(0, len(caption_html), 3900):
                pedaco = caption_html[i : i + 3900]
                await _executar_com_floodwait(
                    lambda p=pedaco: client_obj.send_message(
                        destino_id, p, parse_mode=enums.ParseMode.HTML, **tkw_m
                    ),
                    cancel_event,
                    f"{rotulo} (texto)",
                    rate_limiter=rate_limiter,
                )

    try:
        user_client = await state.garantir_user_client()

        source_id = int(params["source_id"])
        topic_raw = params.get("topic_id")
        scope_mode = params.get("scope_mode") or ("topic" if topic_raw else "all")
        topic_id = int(topic_raw) if (scope_mode == "topic" and topic_raw) else None
        dest_kind = params.get("dest_kind", "forum")
        eh_forum_dest = dest_kind == "forum"

        preset_id = params.get("preset_id") or state.cfg.get("active_preset_id")
        presets_lista = state.cfg.get("presets") or DEFAULT_PRESETS
        preset_org = next(
            (p for p in presets_lista if p.get("id") == preset_id),
            presets_lista[0],
        )

        speed_cfg = params.get("speed") or {}
        org_batch_size = max(
            5, min(100, int(speed_cfg.get("batch_size") or ORG_DEFAULT_BATCH_SIZE))
        )
        org_send_delay = max(
            0.08,
            min(
                5.0,
                float(
                    speed_cfg.get("send_delay")
                    if speed_cfg.get("send_delay") is not None
                    else ORG_DEFAULT_SEND_DELAY
                ),
            ),
        )
        org_batch_pause = max(
            0.5,
            min(
                30.0,
                float(
                    speed_cfg.get("batch_pause")
                    if speed_cfg.get("batch_pause") is not None
                    else ORG_DEFAULT_BATCH_PAUSE
                ),
            ),
        )
        org_use_bots = bool(speed_cfg.get("use_bots", True))
        max_novas = speed_cfg.get("max_new_messages", LIMITE_NOVAS_MENSAGENS_ORG)
        if max_novas is not None:
            max_novas = max(1, int(max_novas))

        limiter = OrganizeRateLimiter(
            batch_size=org_batch_size,
            base_delay=org_send_delay,
            batch_pause=org_batch_pause,
            log_fn=state.log,
            cancel_event=cancel_event,
        )

        state.upload_status = {
            "running": True,
            "current_file": "Coletando aulas e arquivos da origem...",
            "phase": "organizando",
            "file_pct": 0.0,
            "speed_mb": 0.0,
            "done": 0,
            "skipped": 0,
            "failed": 0,
            "total": 0,
        }
        state.emit("status", state.upload_status, force=True)

        include_text_messages = bool(params.get("include_text_messages", False))
        caption_mode = str(params.get("caption_mode") or "caption").strip().lower()
        include_filename = bool(params.get("include_filename", False))
        custom_template = str(params.get("custom_template") or "").strip()
        custom_footer = str(params.get("custom_footer") or "").strip()
        custom_block_format = str(params.get("custom_block_format") or "none").strip()
        intro_message = str(params.get("intro_message") or "").strip()
        custom_items_raw = params.get("custom_items") or {}
        custom_items: Dict[str, dict] = (
            {str(k): v for k, v in custom_items_raw.items() if isinstance(v, dict)}
            if isinstance(custom_items_raw, dict)
            else {}
        )

        source_chat, modulos, ignorados = await coletar_modulos_origem(
            user_client,
            source_id,
            topic_id=topic_id,
            only_pdf_mp4=True,
            include_text_messages=include_text_messages,
        )
        if not modulos:
            state.log("Nenhuma aula/arquivo/mensagem encontrado na origem.", "warn")
            return

        if custom_items:
            for m in modulos:
                m["items"] = [
                    it
                    for it in m["items"]
                    if custom_items.get(str(it["msg_id"]), {}).get("enabled", True) is not False
                ]
                m["count"] = len(m["items"])
            modulos = [m for m in modulos if m["items"]]
            if not modulos:
                state.log("Todos os itens foram desmarcados no editor pré-envio.", "warn")
                return

        if params.get("order_mode") == "custom":
            ordem_keys = params.get("ordered_module_keys") or []
            mapa_mod = {m["key"]: m for m in modulos}
            modulos_ordenados = [mapa_mod[k] for k in ordem_keys if k in mapa_mod]
            restantes = [m for m in modulos if m["key"] not in set(ordem_keys)]
            modulos_ordenados.extend(restantes)
        else:
            modulos_ordenados = modulos

        if bool(params.get("pair_materials", False)):
            total_pareados_org = 0
            for m in modulos_ordenados:
                itens_reord, qtd_p = _reorganizar_itens_modulo_com_materiais(
                    m["items"], m["title"]
                )
                m["items"] = itens_reord
                m["count"] = len(itens_reord)
                total_pareados_org += qtd_p
            state.log(
                f"Pareamento de materiais ativo no Organizar: {total_pareados_org} PDF(s)/material(is) posicionados antes das respectivas aulas.",
                "ok",
            )

        total_itens = sum(len(m["items"]) for m in modulos_ordenados)
        if max_novas is not None:
            total_itens = min(total_itens, max_novas)

        state.upload_status["total"] = total_itens
        state.emit("status", state.upload_status, force=True)

        nome_base_org = (params.get("new_channel_name") or "").strip()
        if not nome_base_org:
            if scope_mode == "topic" and modulos_ordenados:
                nome_base_org = _limpar_nome_topico(modulos_ordenados[0]["title"])
            else:
                nome_base_org = f"{getattr(source_chat, 'title', 'Canal')} organizado"

        tipo_rotulo = "Grupo com Tópicos" if eh_forum_dest else "Canal"
        escopo_rotulo = (
            f"tópico único (ID {topic_id})"
            if scope_mode == "topic" and topic_id
            else "origem completa"
        )
        state.log(
            f"Organizando {escopo_rotulo} em {tipo_rotulo} '{nome_base_org}' | "
            f"{len(modulos_ordenados)} módulo(s) | {total_itens} aula(s)/item(ns)",
            "info",
        )

        if eh_forum_dest:
            dest_chat = await _criar_supergrupo_forum(
                user_client,
                nome_base_org[:128],
                "Acervo organizado por tópicos",
                params.get("forum_layout", "list"),
            )
            dest_id = int(dest_chat.id)
        else:
            res_create = await _executar_com_floodwait(
                lambda: user_client.invoke(
                    CreateChannel(
                        title=nome_base_org[:128],
                        about="Acervo organizado automaticamente",
                        broadcast=True,
                        megagroup=False,
                    )
                ),
                cancel_event,
                "criação do canal",
                rate_limiter=limiter,
            )
            dest_id = _chat_id_from_raw(res_create.chats[0])
            dest_chat = await user_client.get_chat(dest_id)
            state.log(f"Novo canal criado: '{dest_chat.title}'", "ok")

        cache_topicos_org: Dict[str, int] = {}
        state.emit("dialogs_refresh", {})

        workers, org_bots = await _preparar_workers_organizar(
            user_client, source_chat, dest_chat, org_use_bots, cancel_event
        )
        worker_idx = 0

        def proximo_worker():
            nonlocal worker_idx
            w = workers[worker_idx % len(workers)]
            worker_idx += 1
            return w

        root_pref = (
            re.sub(r"[^A-Z0-9_]", "", (params.get("root_tag_prefix") or "MOD").upper())
            or "MOD"
        )
        cover_cfg = params.get("cover") or {}
        end_cfg = params.get("end_cover") or {}
        org_style = params.get("org_style") if isinstance(params.get("org_style"), dict) else {}
        strip_hashtags = bool(org_style.get("strip_hashtags", True))
        strip_meta = bool(org_style.get("strip_meta", True))
        send_summary = bool(org_style.get("send_summary", True))
        summary_include_tags = bool(org_style.get("summary_include_tags", True))
        summary_group_by_front = bool(org_style.get("summary_group_by_front", True))
        send_lesson_tag = bool(org_style.get("send_lesson_tag", True))

        vid_icon = str(org_style.get("video_icon") if "video_icon" in org_style else "▶️")
        pdf_icon = str(org_style.get("pdf_icon") if "pdf_icon" in org_style else "📄")
        sum_item_icon = str(org_style.get("summary_item_icon") if "summary_item_icon" in org_style else "☣️")
        sum_sec_icon = str(org_style.get("summary_section_icon") if "summary_section_icon" in org_style else "‼️")
        sep_char = str(org_style.get("separator") if "separator" in org_style else "•")

        vid_cap_mode = str(org_style.get("video_caption_mode") or "keep_clean").strip().lower()
        vid_cap_tpl = str(org_style.get("video_caption_template") or "").strip()
        vid_cap_bfmt = str(org_style.get("video_caption_block_format") or "none").strip()

        pdf_cap_mode = str(org_style.get("pdf_caption_mode") or "keep_clean").strip().lower()
        pdf_cap_tpl = str(org_style.get("pdf_caption_template") or "").strip()
        pdf_cap_bfmt = str(org_style.get("pdf_caption_block_format") or "none").strip()

        tip_enabled = bool(org_style.get("tip_enabled", False))
        tip_title = str(org_style.get("tip_title") or "▸ Dica:").strip()
        tip_text = str(org_style.get("tip_text") or "").strip()
        tip_bfmt = str(org_style.get("tip_block_format") or "blockquote").strip()

        video_cover_cfg = params.get("video_cover") or {}
        video_cover_state: Optional[dict] = None
        if isinstance(video_cover_cfg, dict) and video_cover_cfg.get("enabled"):
            capa_hd_path = await asyncio.to_thread(_preparar_capa_video_org, video_cover_cfg)
            if capa_hd_path:
                video_cover_state = {
                    "path": capa_hd_path,
                    "file_id": None,
                    "warned_unsupported": False,
                }
                tam_kb = round(capa_hd_path.stat().st_size / 1024.0, 1)
                state.log(
                    f"Troca de capa HD ativa nos vídeos (sem download): {capa_hd_path.name} ({tam_kb} KB, 4:4:4 Full HD).",
                    "ok",
                )
        pdf_cover_cfg = params.get("pdf_cover") or {}
        pdf_cover_state: Optional[dict] = None
        if isinstance(pdf_cover_cfg, dict) and pdf_cover_cfg.get("enabled"):
            capa_pdf_path = await asyncio.to_thread(_preparar_capa_pdf_org, pdf_cover_cfg)
            if capa_pdf_path:
                pdf_cover_state = {"path": capa_pdf_path}
                tam_pdf_kb = round(capa_pdf_path.stat().st_size / 1024.0, 1)
                state.log(
                    f"Capa quadrada 1:1 (320×320) ativa nos PDFs (streaming em RAM): {capa_pdf_path.name} ({tam_pdf_kb} KB, Q98 4:4:4).",
                    "ok",
                )
        tag_style = str(org_style.get("lesson_tag_style") or state.cfg.get("tag_style", "letras000"))
        tag_prefix = str(org_style.get("lesson_tag_prefix") or state.cfg.get("tag_prefix", "AA")).strip() or "AA"
        subpanel_cfg = params.get("subpanel") or {}
        lesson_cfg = params.get("lesson_tag") or {}
        subpanel_tpl = (subpanel_cfg.get("template") or "").strip() if send_summary else ""
        lesson_tpl = (lesson_cfg.get("template") or "").strip() if send_lesson_tag else ""

        if not eh_forum_dest:
            linhas_principais = "\n".join(
                f"#{root_pref}{i:02d} — {_html.escape(_limpar_nome_topico(m['title']))}"
                for i, m in enumerate(modulos_ordenados, start=1)
            )
            capa_html = _montar_capa_html(
                cover_cfg,
                linhas_principais,
                cover_cfg.get("main_hash_format", "blockquote"),
            )
            await _enviar_capa_no_destino(
                user_client,
                dest_id,
                cover_cfg.get("type", "none"),
                cover_cfg.get("path", ""),
                capa_html,
                "capa inicial",
                reply_to=None,
                rate_limiter=limiter,
            )
            await limiter.passo()

        if intro_message and not eh_forum_dest:
            intro_render = _render_placeholders_texto(
                intro_message,
                {
                    "pasta": nome_base_org,
                    "topico": nome_base_org,
                    "raiz": getattr(source_chat, "title", nome_base_org),
                    "total": total_itens,
                },
            )
            intro_html = _texto_personalizado_para_html(intro_render, custom_block_format)
            if intro_html:
                await _enviar_texto_longo(
                    user_client,
                    dest_id,
                    intro_html,
                    cancel_event,
                    "mensagem inicial",
                    reply_to=None,
                    rate_limiter=limiter,
                )
                await limiter.passo()

        ids_encaminhados: set = set()
        global_tag_idx = 0
        novas_enviadas = 0
        atingiu_limite = False

        for idx_m, mod in enumerate(modulos_ordenados, start=1):
            if cancel_event.is_set() or atingiu_limite:
                break

            tag_principal = f"#{root_pref}{idx_m:02d}"
            tem_videos_no_mod = any(
                bool(it.get("is_video"))
                for it in mod["items"]
                if it["msg_id"] not in ids_encaminhados
            )
            itens_novos = []
            aula_seq_mod = 0
            mapa_aula_por_vid_id: Dict[int, dict] = {}
            aulas_sumario: List[Tuple[str, str]] = []

            for it in mod["items"]:
                if it["msg_id"] in ids_encaminhados:
                    state.upload_status["skipped"] += 1
                    continue
                if max_novas is not None and (novas_enviadas + len(itens_novos)) >= max_novas:
                    atingiu_limite = True
                    break

                eh_aula_principal = (
                    bool(it.get("is_video"))
                    if tem_videos_no_mod
                    else (not bool(it.get("is_text")))
                )
                if eh_aula_principal:
                    aula_seq_mod += 1
                    tag_item = (
                        _gerar_tag_por_indice(
                            global_tag_idx, tag_style, tag_prefix, idx_m, aula_seq_mod
                        )
                        if (org_style.get("lesson_tag_prefix") or org_style.get("lesson_tag_style"))
                        else (
                            it.get("tag")
                            or _gerar_tag_por_indice(
                                global_tag_idx, tag_style, tag_prefix, idx_m, aula_seq_mod
                            )
                        )
                    )
                    global_tag_idx += 1
                    nome_aula_bruto = Path(it.get("file_name") or it["name"]).stem if it.get("file_name") else it["name"]
                    nome_aula_limpo = _limpar_legenda_midia(
                        nome_aula_bruto,
                        eh_video=bool(it.get("is_video")),
                        strip_hashtags=strip_hashtags,
                        strip_meta=strip_meta,
                    ) or nome_aula_bruto
                    _, frente_aula = _detectar_frente_arquivo(
                        Path(it.get("file_name") or it["name"]),
                        mod["title"],
                        em_materiais=False,
                    )
                    aulas_sumario.append((tag_item, nome_aula_limpo, frente_aula))
                    mapa_aula_por_vid_id[int(it["msg_id"])] = {
                        "tag": tag_item,
                        "nome": nome_aula_limpo,
                        "frente": frente_aula,
                        "indice": aula_seq_mod,
                    }
                else:
                    tag_item = ""
                itens_novos.append((it, tag_item))

            if not itens_novos:
                continue

            nome_topico_limpo = _limpar_nome_topico(mod["title"])
            reply_topico = (
                await obter_ou_criar_topico(
                    user_client,
                    dest_chat,
                    dest_id,
                    nome_topico_limpo,
                    None,
                    cache_topicos_org,
                    forcar_forum=True,
                )
                if eh_forum_dest
                else None
            )

            if preset_org.get("usar_figurinha_invisivel") and preset_org.get(
                "figurinha_posicao"
            ) in ("antes", "ambos"):
                await _enviar_figurinha_invisivel(
                    user_client, dest_id, preset_org, reply_topico, cancel_event
                )

            if eh_forum_dest:
                marcador_base = f"{tag_principal} — {_html.escape(nome_topico_limpo)}"
                capa_topico_html = _montar_capa_html(
                    cover_cfg,
                    marcador_base,
                    cover_cfg.get("main_hash_format", "blockquote"),
                )
                await _enviar_capa_no_destino(
                    user_client,
                    dest_id,
                    cover_cfg.get("type", "none"),
                    cover_cfg.get("path", ""),
                    capa_topico_html,
                    f"capa tópico {nome_topico_limpo}",
                    reply_to=reply_topico,
                    rate_limiter=limiter,
                )
                await limiter.passo()

            if tip_enabled and tip_text:
                tip_body = _render_template_html(
                    tip_text,
                    {
                        "subpasta": _html.escape(nome_topico_limpo),
                        "pasta": _html.escape(nome_topico_limpo),
                        "tag_principal": tag_principal,
                        "prefixo": f"#{tag_prefix}",
                        "sep": _html.escape(sep_char),
                    },
                    tip_bfmt,
                )
                tip_html = (
                    f"{_html.escape(tip_title)}\n{tip_body}"
                    if tip_title
                    else tip_body
                )
                w_tip = proximo_worker()
                tkw_tip = _filtrar_kwargs_assinatura(
                    w_tip["client"].send_message,
                    _thread_kwargs(w_tip["client"].send_message, reply_topico),
                )
                await _executar_com_floodwait(
                    lambda cl=w_tip["client"], did=w_tip["dest_id"], p=tip_html, kw=tkw_tip: cl.send_message(
                        did, p, parse_mode=enums.ParseMode.HTML, **kw
                    ),
                    cancel_event,
                    f"dica {nome_topico_limpo}",
                    rate_limiter=limiter,
                )
                await limiter.passo()

            if subpanel_tpl:
                # Sumário enviado UMA ÚNICA VEZ por módulo/tópico contendo SOMENTE as aulas (sem repetir PDFs)
                linhas_aulas_sum: List[str] = []
                frentes_distintas = {fr for _, _, fr in aulas_sumario if fr}
                agrupar_frentes_sum = summary_group_by_front and len(frentes_distintas) >= 2
                frente_atual_sum = None
                ic_aula = f"{sum_item_icon} " if sum_item_icon else ""
                ic_sec = f"{sum_sec_icon} " if sum_sec_icon else ""
                sep_esc = _html.escape(sep_char)
                sep_pad = f" {sep_esc} " if sep_esc else " "

                for tg, nm, fr in aulas_sumario:
                    if agrupar_frentes_sum and fr and fr != frente_atual_sum:
                        if linhas_aulas_sum:
                            linhas_aulas_sum.append("")
                        linhas_aulas_sum.append(
                            f"{ic_sec}= {_html.escape(nome_topico_limpo)} › {_html.escape(fr)}"
                        )
                        frente_atual_sum = fr
                    if summary_include_tags and tg:
                        linhas_aulas_sum.append(f"{ic_aula}{tg}{sep_pad}{_html.escape(nm)}")
                    else:
                        linhas_aulas_sum.append(f"{ic_aula}{_html.escape(nm)}")

                blocos_sum: List[str] = []
                if "{lista_aulas}" in subpanel_tpl and linhas_aulas_sum:
                    bloco_cur: List[str] = []
                    tam_cur = 0
                    for ln in linhas_aulas_sum:
                        if bloco_cur and (tam_cur + len(ln) + 1) > 3200:
                            blocos_sum.append("\n".join(bloco_cur))
                            bloco_cur = [ln]
                            tam_cur = len(ln)
                        else:
                            bloco_cur.append(ln)
                            tam_cur += len(ln) + 1
                    if bloco_cur:
                        blocos_sum.append("\n".join(bloco_cur))
                else:
                    blocos_sum.append("\n".join(linhas_aulas_sum))

                w_sum = proximo_worker()
                tkw_s = _filtrar_kwargs_assinatura(
                    w_sum["client"].send_message,
                    _thread_kwargs(w_sum["client"].send_message, reply_topico),
                )
                for b_i, lista_txt in enumerate(blocos_sum, start=1):
                    suf_p = f" ({b_i}/{len(blocos_sum)})" if len(blocos_sum) > 1 else ""
                    sum_raw = (
                        subpanel_tpl.replace("{subpasta}", f"{_html.escape(nome_topico_limpo)}{suf_p}")
                        .replace("{pasta}", f"{_html.escape(nome_topico_limpo)}{suf_p}")
                        .replace("{tag_principal}", tag_principal)
                        .replace("{lista_aulas}", lista_txt)
                        .replace("{icon_modulo}", sum_sec_icon)
                        .replace("{icon_aula}", sum_item_icon)
                        .replace("{sep}", sep_esc)
                        .replace("{indice}", str(idx_m))
                        .replace("{total_aulas}", str(len(aulas_sumario)))
                        .replace("{total_arquivos}", str(len(aulas_sumario) or len(itens_novos)))
                    )
                    sum_html = _render_template_html(
                        sum_raw,
                        {},
                        subpanel_cfg.get("block_format", "none"),
                    )
                    await _executar_com_floodwait(
                        lambda cl=w_sum["client"], did=w_sum["dest_id"], p=sum_html, kw=tkw_s: cl.send_message(
                            did, p, parse_mode=enums.ParseMode.HTML, **kw
                        ),
                        cancel_event,
                        f"sumário {nome_topico_limpo}{suf_p}",
                        rate_limiter=limiter,
                    )
                    await limiter.passo()

            tags_enviadas_vid: set = set()

            for start_i in range(0, len(itens_novos), LOTE_ENCAMINHAMENTO_ORG):
                if cancel_event.is_set():
                    raise asyncio.CancelledError()

                bloco = itens_novos[start_i : start_i + LOTE_ENCAMINHAMENTO_ORG]
                msg_ids_bloco = [it["msg_id"] for it, _ in bloco]

                msgs_orig = await _executar_com_floodwait(
                    lambda ids=msg_ids_bloco: user_client.get_messages(
                        source_chat.id, ids
                    ),
                    cancel_event,
                    f"leitura bloco ({len(msg_ids_bloco)} msgs)",
                    rate_limiter=limiter,
                )
                if not isinstance(msgs_orig, list):
                    msgs_orig = [msgs_orig] if msgs_orig else []
                mapa_msgs = {
                    m.id: m
                    for m in msgs_orig
                    if m
                    and (
                        _extrair_info_midia_pyro(m) is not None
                        or (include_text_messages and bool(str(getattr(m, "text", None) or "").strip()))
                    )
                }

                for offset, (it, tag_aula) in enumerate(bloco, start=1):
                    if cancel_event.is_set():
                        raise asyncio.CancelledError()

                    orig_msg = mapa_msgs.get(it["msg_id"])
                    if not orig_msg:
                        state.upload_status["skipped"] += 1
                        state.log(
                            f"Aviso: msg #{it['msg_id']} ('{it['name']}') não retornou conteúdo em get_messages; pulando.",
                            "warn",
                        )
                        continue

                    item_ov = custom_items.get(str(it["msg_id"])) or {}
                    item_mode = str(item_ov.get("mode") or "inherit").strip().lower()
                    if item_mode == "inherit":
                        item_mode = caption_mode
                    edited_txt = str(item_ov.get("text") or "").strip()

                    # Tag/cabeçalho da aula: enviada UMA ÚNICA VEZ por aula (NUNCA repetida para PDFs).
                    # Se a aula tem PDFs associados acima dela, a tag da aula abre o bloco antes do 1º PDF.
                    tag_bloco_info = None
                    tag_vid_key = None
                    if lesson_tpl:
                        paired_vid_id = it.get("_paired_to_video_msg_id")
                        if (
                            paired_vid_id is not None
                            and int(paired_vid_id) in mapa_aula_por_vid_id
                            and int(paired_vid_id) not in tags_enviadas_vid
                        ):
                            tag_vid_key = int(paired_vid_id)
                            tag_bloco_info = mapa_aula_por_vid_id[tag_vid_key]
                        elif (
                            not it.get("_is_material_before_lesson")
                            and not it.get("_is_unpaired_material")
                            and tag_aula
                            and (bool(it.get("is_video")) or not tem_videos_no_mod)
                            and int(it["msg_id"]) not in tags_enviadas_vid
                        ):
                            tag_vid_key = int(it["msg_id"])
                            tag_bloco_info = mapa_aula_por_vid_id.get(tag_vid_key) or {
                                "tag": tag_aula,
                                "nome": it["name"],
                                "indice": start_i + offset,
                            }

                    if tag_bloco_info:
                        if tag_vid_key is not None:
                            tags_enviadas_vid.add(tag_vid_key)
                        w_tag = proximo_worker()
                        tag_raw = (
                            lesson_tpl.replace("{tag_aula}", tag_bloco_info["tag"])
                            .replace("{tag}", tag_bloco_info["tag"])
                            .replace("{tag_principal}", tag_principal)
                            .replace("{subpasta}", _html.escape(nome_topico_limpo))
                            .replace("{frente}", _html.escape(tag_bloco_info.get("frente") or ""))
                            .replace("{icon}", vid_icon)
                            .replace("{sep}", _html.escape(sep_char))
                            .replace("{nome}", _html.escape(tag_bloco_info["nome"]))
                            .replace("{indice}", str(tag_bloco_info["indice"]))
                        )
                        tag_html = _render_template_html(
                            tag_raw,
                            {},
                            lesson_cfg.get("block_format", "none"),
                        )
                        tkw_t = _filtrar_kwargs_assinatura(
                            w_tag["client"].send_message,
                            _thread_kwargs(w_tag["client"].send_message, reply_topico),
                        )
                        await _executar_com_floodwait(
                            lambda cl=w_tag["client"], did=w_tag["dest_id"], txt=tag_html, kw=tkw_t: cl.send_message(
                                did, txt, parse_mode=enums.ParseMode.HTML, **kw
                            ),
                            cancel_event,
                            f"tag {tag_bloco_info['nome']}",
                            rate_limiter=limiter,
                        )
                        await limiter.passo()

                    # Mensagem de texto puro (sem mídia)
                    if it.get("is_text") or _extrair_info_midia_pyro(orig_msg) is None:
                        texto_src = edited_txt or str(getattr(orig_msg, "text", None) or "").strip()
                        if custom_footer and not edited_txt:
                            texto_src = f"{texto_src}\n\n{custom_footer}"
                        elif custom_footer and edited_txt and custom_footer not in edited_txt:
                            texto_src = f"{texto_src}\n\n{custom_footer}"
                        texto_html = _texto_personalizado_para_html(texto_src, custom_block_format)
                        if not texto_html:
                            state.upload_status["skipped"] += 1
                            continue
                        try:
                            await _enviar_texto_longo(
                                user_client,
                                dest_id,
                                texto_html,
                                cancel_event,
                                f"mensagem #{orig_msg.id}",
                                reply_to=reply_topico,
                                rate_limiter=limiter,
                            )
                            ids_encaminhados.add(orig_msg.id)
                            novas_enviadas += 1
                            state.upload_status["done"] = novas_enviadas
                            state.upload_status["current_file"] = (
                                f"[{nome_topico_limpo}] [MSG] {it['name']}"
                            )
                            state.upload_status["file_pct"] = min(
                                100.0, (novas_enviadas / max(1, total_itens)) * 100.0
                            )
                            state.emit("status", state.upload_status)
                            await limiter.passo()
                        except asyncio.CancelledError:
                            raise
                        except Exception as e_txt:
                            state.upload_status["failed"] += 1
                            state.log(f"Falha ao enviar mensagem #{orig_msg.id}: {e_txt}", "error")
                        continue

                    minfo = _extrair_info_midia_pyro(orig_msg) or {}
                    eh_vid = bool(minfo.get("is_video"))
                    legenda_orig = (
                        getattr(orig_msg, "caption", None)
                        or getattr(orig_msg, "text", None)
                        or ""
                    )
                    legenda_limpa = _limpar_legenda_midia(
                        legenda_orig,
                        eh_video=eh_vid,
                        strip_hashtags=strip_hashtags,
                        strip_meta=strip_meta,
                    )
                    nome_item_bruto = Path(it.get("file_name") or it["name"]).stem if it.get("file_name") else it["name"]
                    nome_item_limpo = _limpar_legenda_midia(
                        nome_item_bruto,
                        eh_video=eh_vid,
                        strip_hashtags=strip_hashtags,
                        strip_meta=strip_meta,
                    ) or nome_item_bruto
                    _, frente_item = _detectar_frente_arquivo(
                        Path(it.get("file_name") or it["name"]),
                        mod["title"],
                        em_materiais=not eh_vid,
                    )
                    icon_atual = vid_icon if eh_vid else pdf_icon

                    vars_org = {
                        "nome": nome_item_limpo,
                        "arquivo": it.get("file_name") or it["name"],
                        "pasta": nome_topico_limpo,
                        "subpasta": nome_topico_limpo,
                        "topico": nome_topico_limpo,
                        "frente": frente_item,
                        "legenda": legenda_limpa,
                        "tag": tag_aula,
                        "tag_aula": tag_aula,
                        "tag_principal": tag_principal,
                        "indice": start_i + offset,
                        "icon": icon_atual,
                        "sep": sep_char,
                    }

                    msg_separada_html = ""
                    modo_midia = vid_cap_mode if eh_vid else pdf_cap_mode
                    tpl_midia = vid_cap_tpl if eh_vid else pdf_cap_tpl
                    bfmt_midia = vid_cap_bfmt if eh_vid else pdf_cap_bfmt

                    if edited_txt:
                        base_txt = _render_placeholders_texto(edited_txt, vars_org)
                        msg_separada_html, legenda_html = _montar_msg_e_legenda_personalizada(
                            base_txt,
                            nome_item_limpo,
                            caption_mode=item_mode,
                            include_filename=include_filename,
                            footer=custom_footer,
                            block_format=custom_block_format if custom_block_format != "none" else bfmt_midia,
                        )
                    elif modo_midia == "empty" and not custom_template and item_mode == "caption":
                        legenda_html = ""
                    elif modo_midia == "template" and tpl_midia:
                        base_txt = _render_placeholders_texto(tpl_midia, vars_org)
                        base_txt = re.sub(r"\s{2,}", " ", base_txt).strip()
                        bfmt_efetivo = bfmt_midia if bfmt_midia != "none" else custom_block_format
                        msg_separada_html, legenda_html = _montar_msg_e_legenda_personalizada(
                            base_txt,
                            nome_item_limpo,
                            caption_mode=item_mode,
                            include_filename=False,
                            footer=custom_footer,
                            block_format=bfmt_efetivo,
                        )
                    elif (
                        custom_template
                        or custom_footer
                        or include_filename
                        or item_mode != "caption"
                        or custom_block_format != "none"
                        or bfmt_midia != "none"
                    ):
                        if custom_template:
                            base_txt = _render_placeholders_texto(custom_template, vars_org)
                            if legenda_limpa and legenda_limpa.lower() not in base_txt.lower():
                                base_txt = f"{base_txt}\n{legenda_limpa}"
                        else:
                            base_txt = legenda_limpa or nome_item_limpo
                        bfmt_efetivo = bfmt_midia if bfmt_midia != "none" else custom_block_format
                        msg_separada_html, legenda_html = _montar_msg_e_legenda_personalizada(
                            base_txt,
                            nome_item_limpo,
                            caption_mode=item_mode,
                            include_filename=include_filename,
                            footer=custom_footer,
                            block_format=bfmt_efetivo,
                        )
                    else:
                        legenda_html = _html.escape(legenda_limpa) if legenda_limpa else ""

                    try:
                        if msg_separada_html:
                            await _enviar_texto_longo(
                                user_client,
                                dest_id,
                                msg_separada_html,
                                cancel_event,
                                f"mensagem {it['name']}",
                                reply_to=reply_topico,
                                rate_limiter=limiter,
                            )
                            await limiter.passo()

                        await _org_enviar_midia_limpa(
                            user_client,
                            source_chat.id,
                            dest_id,
                            orig_msg,
                            legenda_html,
                            cancel_event,
                            f"cópia {it['name']}",
                            reply_to=reply_topico,
                            rate_limiter=limiter,
                            video_cover_state=video_cover_state,
                            pdf_cover_state=pdf_cover_state,
                        )
                        ids_encaminhados.add(orig_msg.id)
                        novas_enviadas += 1
                        tipo_lbl = "VÍDEO" if eh_vid else "PDF"
                        state.upload_status["done"] = novas_enviadas
                        state.upload_status["current_file"] = (
                            f"[{nome_topico_limpo}] [{tipo_lbl}] {it['name']}"
                        )
                        state.upload_status["file_pct"] = min(
                            100.0, (novas_enviadas / max(1, total_itens)) * 100.0
                        )
                        state.emit("status", state.upload_status)
                        await limiter.passo()
                    except asyncio.CancelledError:
                        raise
                    except Exception as e_fwd:
                        state.upload_status["failed"] += 1
                        state.log(f"Falha ao copiar '{it['name']}': {e_fwd}", "error")

                mapa_msgs.clear()
                gc.collect()

            if preset_org.get("usar_figurinha_invisivel") and preset_org.get(
                "figurinha_posicao"
            ) in ("depois", "ambos"):
                await _enviar_figurinha_invisivel(
                    user_client, dest_id, preset_org, reply_topico, cancel_event
                )

            if state.ghost:
                await state.ghost.forcar_offline()

            if eh_forum_dest and end_cfg.get("enabled") and not cancel_event.is_set():
                end_topico_html = ""
                if end_cfg.get("use_text") and (end_cfg.get("text") or "").strip():
                    end_topico_html = _aplicar_bloco_html(
                        end_cfg["text"].strip(), end_cfg.get("text_block_format", "none")
                    )
                await _enviar_capa_no_destino(
                    user_client,
                    dest_id,
                    end_cfg.get("type", "none"),
                    end_cfg.get("path", ""),
                    end_topico_html,
                    f"capa final tópico {nome_topico_limpo}",
                    reply_to=reply_topico,
                    rate_limiter=limiter,
                )

        if not eh_forum_dest and end_cfg.get("enabled") and not cancel_event.is_set():
            end_html = ""
            if end_cfg.get("use_text") and (end_cfg.get("text") or "").strip():
                end_html = _aplicar_bloco_html(
                    end_cfg["text"].strip(), end_cfg.get("text_block_format", "none")
                )
            await _enviar_capa_no_destino(
                user_client,
                dest_id,
                end_cfg.get("type", "none"),
                end_cfg.get("path", ""),
                end_html,
                "capa final",
                reply_to=None,
                rate_limiter=limiter,
            )

        state.log(
            f"Organização concluída em '{nome_base_org}': {novas_enviadas} aula(s)/mensagem(ns) "
            f"nova(s) enviada(s) (ignorados fora do filtro: {ignorados}).",
            "ok",
        )
    except asyncio.CancelledError:
        state.log("Organização cancelada com segurança.", "warn")
    except Exception as e:
        logging.exception("Erro em executar_tarefa_organizar")
        state.log(f"Erro na organização: {e}", "error")
    finally:
        for _, b_client in org_bots:
            try:
                await asyncio.wait_for(b_client.stop(), timeout=2.0)
            except Exception:
                pass
        if state.ghost:
            try:
                await state.ghost.forcar_offline()
            except Exception:
                pass
        gc.collect()
        if run_id == state.active_run_id:
            state.upload_status["running"] = False
            state.upload_status["speed_mb"] = 0.0
            state.upload_status["phase"] = (
                "cancelado" if cancel_event.is_set() else "concluido"
            )
            state.emit("status", state.upload_status, force=True)
            state.upload_task = None


# ======================== GOOGLE DRIVE → TELEGRAM ========================


def _sanitizar_nome_arquivo(nome: str, fallback: str = "arquivo") -> str:
    limpo = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(nome or "").strip())
    limpo = re.sub(r"\s+", " ", limpo).strip(" .")
    return (limpo[:180] or fallback)


def extrair_gdrive_id_e_chave(link_ou_id: str) -> Tuple[str, str]:
    """Extrai (folder_or_file_id, resource_key) de qualquer link ou ID do Google Drive."""
    bruto = str(link_ou_id or "").strip().strip('"').strip("'")
    if not bruto:
        raise ValueError("Informe o link ou ID da pasta do Google Drive.")

    resource_key = ""
    if bruto.startswith("http://") or bruto.startswith("https://") or "drive.google.com" in bruto:
        url = bruto if bruto.startswith(("http://", "https://")) else f"https://{bruto}"
        parsed = urlparse(url)
        qs = parse_qs(parsed.query)
        if qs.get("resourcekey"):
            resource_key = qs["resourcekey"][0].strip()

        for pat in (
            r"/folders/([A-Za-z0-9_-]{10,})",
            r"/file/d/([A-Za-z0-9_-]{10,})",
            r"/d/([A-Za-z0-9_-]{10,})",
        ):
            m = re.search(pat, parsed.path)
            if m:
                return m.group(1), resource_key

        if qs.get("id"):
            cand = qs["id"][0].strip()
            if re.fullmatch(r"[A-Za-z0-9_-]{10,}", cand):
                return cand, resource_key

        raise ValueError("Não foi possível extrair o ID da pasta/arquivo desse link do Google Drive.")

    if re.fullmatch(r"[A-Za-z0-9_-]{10,128}", bruto):
        return bruto, ""

    raise ValueError("Link ou ID do Google Drive inválido.")


def _gdrive_extrair_credenciais_json(raw_obj: dict) -> Tuple[str, str, str]:
    """Extrai (client_id, client_secret, redirect_uri) de um credentials.json do Google Cloud."""
    if not isinstance(raw_obj, dict):
        return "", "", ""
    bloco = raw_obj.get("web") or raw_obj.get("installed") or raw_obj
    if not isinstance(bloco, dict):
        return "", "", ""
    cid = str(bloco.get("client_id") or "").strip()
    csec = str(bloco.get("client_secret") or "").strip()
    ruris = bloco.get("redirect_uris") or []
    ruri = ""
    if isinstance(ruris, list):
        for u in ruris:
            if isinstance(u, str) and "127.0.0.1:8080" in u:
                ruri = u.strip()
                break
    return cid, csec, ruri


def _gdrive_obter_config(cfg: dict) -> dict:
    gcfg = dict(cfg.get("gdrive") or {})
    if (not gcfg.get("client_id") or not gcfg.get("client_secret")) and GDRIVE_CREDS_FILE.is_file():
        try:
            raw = json.loads(GDRIVE_CREDS_FILE.read_text(encoding="utf-8"))
            cid, csec, ruri = _gdrive_extrair_credenciais_json(raw)
            if cid and not gcfg.get("client_id"):
                gcfg["client_id"] = cid
            if csec and not gcfg.get("client_secret"):
                gcfg["client_secret"] = csec
            if ruri and not gcfg.get("redirect_uri"):
                gcfg["redirect_uri"] = ruri
        except Exception:
            pass
    if not gcfg.get("redirect_uri"):
        gcfg["redirect_uri"] = "http://127.0.0.1:8080/api/gdrive/oauth/callback"
    return gcfg


def _gdrive_carregar_token() -> dict:
    if GDRIVE_TOKEN_FILE.is_file():
        try:
            return json.loads(GDRIVE_TOKEN_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _gdrive_salvar_token(tok: dict):
    tmp = GDRIVE_TOKEN_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(tok, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(GDRIVE_TOKEN_FILE)


def _gdrive_remover_token():
    try:
        if GDRIVE_TOKEN_FILE.exists():
            GDRIVE_TOKEN_FILE.unlink()
    except Exception:
        pass


class GoogleDriveClient:
    """
    Cliente assíncrono leve para Google Drive (puro aiohttp, zero dependências extras).
    Prioridade automática de acesso:
      1) OAuth2 conectado (acessa pastas privadas, Compartilhados comigo e Drives Compartilhados)
      2) API Key do Google Cloud (rápido e paginado para pastas públicas)
      3) Modo Público Direto (sem credencial, para pastas abertas com 'Qualquer pessoa com o link')
    """

    API_BASE = "https://www.googleapis.com/drive/v3"
    TOKEN_URL = "https://oauth2.googleapis.com/token"
    USER_AGENT = (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    )

    def __init__(self, cfg: dict):
        self.gcfg = _gdrive_obter_config(cfg)
        self.token_data = _gdrive_carregar_token()

    def modo_atual(self) -> str:
        if self.token_data.get("access_token") or self.token_data.get("refresh_token"):
            return "oauth"
        if (self.gcfg.get("api_key") or "").strip():
            return "api_key"
        return "public"

    async def _obter_access_token(self, session: aiohttp.ClientSession) -> Optional[str]:
        if self.modo_atual() != "oauth":
            return None
        agora = time.time()
        access = self.token_data.get("access_token")
        exp = float(self.token_data.get("expires_at") or 0)
        if access and exp > (agora + 90):
            return access

        refresh = self.token_data.get("refresh_token")
        cid = (self.gcfg.get("client_id") or "").strip()
        csec = (self.gcfg.get("client_secret") or "").strip()
        if not refresh or not cid or not csec:
            return access

        payload = {
            "client_id": cid,
            "client_secret": csec,
            "refresh_token": refresh,
            "grant_type": "refresh_token",
        }
        async with session.post(self.TOKEN_URL, data=payload, timeout=aiohttp.ClientTimeout(total=30)) as resp:
            data = await resp.json(content_type=None)
            if resp.status != 200 or not data.get("access_token"):
                err_msg = data.get("error_description") or data.get("error") or f"HTTP {resp.status}"
                raise RuntimeError(f"Falha ao renovar token OAuth2 do Google Drive: {err_msg}")
            self.token_data["access_token"] = data["access_token"]
            self.token_data["expires_at"] = time.time() + int(data.get("expires_in", 3600))
            _gdrive_salvar_token(self.token_data)
            return self.token_data["access_token"]

    async def _headers_api(
        self, session: aiohttp.ClientSession, item_id: str = "", resource_key: str = ""
    ) -> dict:
        headers = {"User-Agent": self.USER_AGENT}
        tok = await self._obter_access_token(session)
        if tok:
            headers["Authorization"] = f"Bearer {tok}"
        if item_id and resource_key:
            headers["X-Goog-Drive-Resource-Keys"] = f"{item_id}/{resource_key}"
        return headers

    def _params_api_base(self, extra: Optional[dict] = None) -> dict:
        p = dict(extra or {})
        if self.modo_atual() == "api_key":
            p["key"] = (self.gcfg.get("api_key") or "").strip()
        return p

    async def obter_usuario_oauth(self, session: aiohttp.ClientSession) -> Optional[dict]:
        if self.modo_atual() != "oauth":
            return None
        headers = await self._headers_api(session)
        url = f"{self.API_BASE}/about?fields=user(emailAddress,displayName,photoLink)"
        async with session.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=20)) as resp:
            if resp.status != 200:
                return None
            data = await resp.json(content_type=None)
            u = data.get("user") or {}
            return {
                "email": u.get("emailAddress") or "",
                "name": u.get("displayName") or "",
                "photo": u.get("photoLink") or "",
            }

    async def _api_get_json(
        self,
        session: aiohttp.ClientSession,
        path: str,
        params: Optional[dict] = None,
        item_id: str = "",
        resource_key: str = "",
    ) -> dict:
        url = f"{self.API_BASE}{path}"
        headers = await self._headers_api(session, item_id=item_id, resource_key=resource_key)
        qp = self._params_api_base(params)
        for tentativa in range(4):
            async with session.get(
                url, headers=headers, params=qp, timeout=aiohttp.ClientTimeout(total=40)
            ) as resp:
                if resp.status in (429, 500, 502, 503, 504) and tentativa < 3:
                    await asyncio.sleep(1.5 * (tentativa + 1))
                    continue
                data = await resp.json(content_type=None)
                if resp.status >= 400:
                    err = (data.get("error") or {}).get("message") if isinstance(data, dict) else str(data)
                    raise RuntimeError(f"Google Drive API ({resp.status}): {err}")
                return data
        raise RuntimeError("Google Drive API não respondeu após várias tentativas.")

    async def _public_obter_pasta_html(
        self, session: aiohttp.ClientSession, folder_id: str, resource_key: str = ""
    ) -> Tuple[str, List[dict]]:
        """Parser leve para pastas públicas do Google Drive sem precisar de API Key/OAuth."""
        qp = {"id": folder_id}
        if resource_key:
            qp["resourcekey"] = resource_key
        url = f"https://drive.google.com/embeddedfolderview?{urlencode(qp)}"
        headers = {"User-Agent": self.USER_AGENT, "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8"}

        async with session.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=35)) as resp:
            if resp.status == 404:
                raise RuntimeError(
                    "Pasta não encontrada ou privada no Google Drive. "
                    "Conecte sua conta Google (OAuth2) ou deixe o link como 'Qualquer pessoa com o link'."
                )
            if resp.status >= 400:
                raise RuntimeError(f"Não foi possível acessar a pasta pública do Drive (HTTP {resp.status}).")
            html_txt = await resp.text(errors="ignore")

        if "accounts.google.com/ServiceLogin" in html_txt or "Sign in - Google Accounts" in html_txt:
            raise RuntimeError(
                "Esta pasta do Google Drive é privada. Conecte sua conta Google via OAuth2 no painel."
            )

        m_title = re.search(r"<title>(.*?)</title>", html_txt, re.IGNORECASE | re.DOTALL)
        titulo = _html.unescape(m_title.group(1)).strip() if m_title else f"Drive_{folder_id[:8]}"
        titulo = re.sub(r"\s*[-–—]\s*Google Drive\s*$", "", titulo, flags=re.IGNORECASE).strip() or f"Drive_{folder_id[:8]}"

        itens: List[dict] = []
        vistos: set = set()
        for m in re.finditer(
            r'<div[^>]+class="[^"]*flip-entry[^"]*"[^>]+id="entry-([A-Za-z0-9_-]+)"[^>]*>(.*?)</div>\s*</div>',
            html_txt,
            re.IGNORECASE | re.DOTALL,
        ):
            eid = m.group(1).strip()
            bloco = m.group(2)
            if eid in vistos:
                continue
            vistos.add(eid)
            m_name = re.search(
                r'class="[^"]*flip-entry-title[^"]*"[^>]*>(.*?)</',
                bloco,
                re.IGNORECASE | re.DOTALL,
            )
            nome = _html.unescape(re.sub(r"<[^>]+>", "", m_name.group(1))).strip() if m_name else eid
            eh_pasta = bool(re.search(r"/folders/|folderview", bloco, re.IGNORECASE))
            m_rk = re.search(r"resourcekey=([A-Za-z0-9_-]+)", bloco, re.IGNORECASE)
            rk = m_rk.group(1) if m_rk else ""
            itens.append(
                {
                    "id": eid,
                    "name": nome,
                    "mimeType": "application/vnd.google-apps.folder" if eh_pasta else "",
                    "size": 0,
                    "resourceKey": rk,
                }
            )

        # Fallback: caso o Google só entregue os itens no JSON embutido da página padrão da pasta
        if not itens:
            url_std = f"https://drive.google.com/drive/folders/{folder_id}"
            if resource_key:
                url_std += f"?resourcekey={quote(resource_key)}"
            async with session.get(url_std, headers=headers, timeout=aiohttp.ClientTimeout(total=35)) as resp2:
                if resp2.status == 200:
                    html2 = await resp2.text(errors="ignore")
                    m_t2 = re.search(r"<title>(.*?)</title>", html2, re.IGNORECASE | re.DOTALL)
                    if m_t2 and titulo.startswith("Drive_"):
                        t2 = _html.unescape(m_t2.group(1)).strip()
                        t2 = re.sub(r"\s*[-–—]\s*Google Drive\s*$", "", t2, flags=re.IGNORECASE).strip()
                        if t2:
                            titulo = t2
                    m_ivd = re.search(r"window\['_DRIVE_ivd'\]\s*=\s*'([^']+)'", html2)
                    if m_ivd:
                        try:
                            dec = bytes(m_ivd.group(1), "utf-8").decode("unicode_escape")
                            arr = json.loads(dec)
                            lista_raw = arr[0] if (isinstance(arr, list) and arr and isinstance(arr[0], list)) else []
                            for row in lista_raw:
                                if not isinstance(row, list) or len(row) < 4:
                                    continue
                                eid = str(row[0] or "").strip()
                                nome = str(row[2] or "").strip()
                                mime = str(row[3] or "").strip()
                                if not eid or eid in vistos or not nome:
                                    continue
                                vistos.add(eid)
                                tam = 0
                                if len(row) > 13 and str(row[13] or "").isdigit():
                                    tam = int(row[13])
                                itens.append(
                                    {
                                        "id": eid,
                                        "name": nome,
                                        "mimeType": mime,
                                        "size": tam,
                                        "resourceKey": "",
                                    }
                                )
                        except Exception:
                            pass

        return titulo, itens

    async def obter_metadados_pasta(
        self, session: aiohttp.ClientSession, folder_id: str, resource_key: str = ""
    ) -> dict:
        if self.modo_atual() in ("oauth", "api_key"):
            data = await self._api_get_json(
                session,
                f"/files/{folder_id}",
                params={
                    "fields": "id,name,mimeType,shortcutDetails,resourceKey",
                    "supportsAllDrives": "true",
                },
                item_id=folder_id,
                resource_key=resource_key,
            )
            if data.get("mimeType") == "application/vnd.google-apps.shortcut":
                sd = data.get("shortcutDetails") or {}
                target_id = sd.get("targetId")
                if target_id:
                    return await self.obter_metadados_pasta(
                        session, target_id, sd.get("targetResourceKey") or ""
                    )
            return data

        titulo, _ = await self._public_obter_pasta_html(session, folder_id, resource_key)
        return {
            "id": folder_id,
            "name": titulo,
            "mimeType": "application/vnd.google-apps.folder",
            "resourceKey": resource_key,
        }

    async def listar_filhos_pasta(
        self, session: aiohttp.ClientSession, folder_id: str, resource_key: str = ""
    ) -> List[dict]:
        if self.modo_atual() in ("oauth", "api_key"):
            itens: List[dict] = []
            page_token = None
            while True:
                params = {
                    "q": f"'{folder_id}' in parents and trashed = false",
                    "fields": "nextPageToken, files(id,name,mimeType,size,shortcutDetails,resourceKey)",
                    "pageSize": "1000",
                    "supportsAllDrives": "true",
                    "includeItemsFromAllDrives": "true",
                    "orderBy": "folder,name_natural",
                }
                if page_token:
                    params["pageToken"] = page_token
                try:
                    data = await self._api_get_json(
                        session,
                        "/files",
                        params=params,
                        item_id=folder_id,
                        resource_key=resource_key,
                    )
                except RuntimeError as e:
                    # Alguns endpoints/Drives rejeitam orderBy=name_natural; refaz sem orderBy
                    if "orderBy" in str(e) or "400" in str(e):
                        params.pop("orderBy", None)
                        data = await self._api_get_json(
                            session,
                            "/files",
                            params=params,
                            item_id=folder_id,
                            resource_key=resource_key,
                        )
                    else:
                        raise
                itens.extend(data.get("files") or [])
                page_token = data.get("nextPageToken")
                if not page_token:
                    break
            return itens

        _, itens = await self._public_obter_pasta_html(session, folder_id, resource_key)
        return itens

    async def escanear_arvore(
        self,
        root_id: str,
        resource_key: str = "",
        max_depth: int = 8,
        log_fn=None,
    ) -> dict:
        """
        Escaneia recursivamente a raiz do Google Drive e retorna:
        - metadados da raiz
        - todas as subpastas (nível 1 e aninhadas) com contagem recursiva
        - lista leve de todos os arquivos com caminho relativo e ancestralidade de pastas
        """
        timeout = aiohttp.ClientTimeout(total=None, sock_connect=30, sock_read=60)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            modo = self.modo_atual()
            meta_raiz = await self.obter_metadados_pasta(session, root_id, resource_key)
            real_root_id = str(meta_raiz.get("id") or root_id)
            root_name = str(meta_raiz.get("name") or f"Drive_{real_root_id[:8]}").strip()
            root_rk = str(meta_raiz.get("resourceKey") or resource_key or "")

            if log_fn:
                log_fn(
                    f"Conectado ao Google Drive ({modo.upper()}): escaneando '{root_name}'...",
                    "info",
                )

            subfolders_map: Dict[str, dict] = {}
            all_files: List[dict] = []
            visited: set = set()

            async def _walk(
                fid: str,
                frk: str,
                path_parts: List[str],
                ancestor_ids: List[str],
                depth: int,
            ):
                if fid in visited or depth > max_depth:
                    return
                visited.add(fid)

                filhos = await self.listar_filhos_pasta(session, fid, frk)
                pastas_locais: List[Tuple[str, str, str]] = []
                arqs_locais: List[dict] = []

                for item in filhos:
                    iid = str(item.get("id") or "").strip()
                    nome = str(item.get("name") or iid).strip()
                    mime = str(item.get("mimeType") or "").strip()
                    irk = str(item.get("resourceKey") or "")

                    # Resolve atalhos (shortcuts) do Google Drive
                    if mime == "application/vnd.google-apps.shortcut":
                        sd = item.get("shortcutDetails") or {}
                        tid = str(sd.get("targetId") or "").strip()
                        tmime = str(sd.get("targetMimeType") or "").strip()
                        trk = str(sd.get("targetResourceKey") or "")
                        if not tid:
                            continue
                        iid = tid
                        mime = tmime
                        irk = trk

                    if mime == "application/vnd.google-apps.folder":
                        pastas_locais.append((iid, nome, irk))
                        continue

                    export_mime = ""
                    if mime.startswith("application/vnd.google-apps."):
                        if mime in GDRIVE_EXPORT_MAP:
                            export_mime, exp_ext = GDRIVE_EXPORT_MAP[mime]
                            if not nome.lower().endswith(exp_ext):
                                nome = f"{nome}{exp_ext}"
                        else:
                            # Ignora Google Forms/Sites/Maps não exportáveis
                            continue

                    tam = int(item.get("size") or 0)
                    ext = _ext_real_arquivo(nome)
                    if not ext and export_mime == "application/pdf":
                        ext = ".pdf"
                    is_vid = ext in VIDEO_EXTS or mime.lower().startswith("video/")
                    is_pdf = ext == ".pdf" or mime.lower() == "application/pdf" or export_mime == "application/pdf"
                    is_txt = ext in TEXT_MSG_EXTS or mime.lower() in ("text/plain", "text/markdown")

                    top_folder = path_parts[0] if path_parts else ""
                    parent_folder = path_parts[-1] if path_parts else root_name
                    sub_folder = " / ".join(path_parts[1:]) if len(path_parts) > 1 else (top_folder or root_name)
                    folder_path = "/".join(path_parts)
                    rel_path = f"{folder_path}/{nome}" if folder_path else nome

                    arqs_locais.append(
                        {
                            "id": iid,
                            "name": nome,
                            "size": tam,
                            "mime": mime,
                            "ext": ext,
                            "is_video": bool(is_vid),
                            "is_pdf": bool(is_pdf),
                            "is_text": bool(is_txt),
                            "rel_path": rel_path,
                            "top_folder": top_folder,
                            "parent_folder": parent_folder,
                            "sub_folder": sub_folder,
                            "folder_path": folder_path,
                            "folder_ids": list(ancestor_ids),
                            "export_mime": export_mime,
                            "resource_key": irk,
                        }
                    )

                arqs_locais.sort(key=lambda x: natural_sort_key(x["name"]))
                all_files.extend(arqs_locais)

                # Atualiza estatísticas para a pasta atual e todos os ancestrais (exceto raiz)
                if arqs_locais:
                    v_cnt = sum(1 for a in arqs_locais if a["is_video"])
                    p_cnt = sum(1 for a in arqs_locais if a["is_pdf"])
                    b_sum = sum(a["size"] for a in arqs_locais)
                    for aid in ancestor_ids:
                        if aid in subfolders_map:
                            sf = subfolders_map[aid]
                            sf["recursive_files"] += len(arqs_locais)
                            sf["total_bytes"] += b_sum
                            sf["videos"] += v_cnt
                            sf["pdfs"] += p_cnt
                            if aid == fid:
                                sf["direct_files"] += len(arqs_locais)
                            if len(sf["sample_files"]) < 4:
                                for a in arqs_locais:
                                    if len(sf["sample_files"]) < 4:
                                        sf["sample_files"].append(a["name"])

                pastas_locais.sort(key=lambda x: natural_sort_key(x[1]))
                for child_id, child_name, child_rk in pastas_locais:
                    new_parts = path_parts + [child_name]
                    rel_folder = "/".join(new_parts)
                    if child_id not in subfolders_map:
                        subfolders_map[child_id] = {
                            "id": child_id,
                            "name": child_name,
                            "rel_path": rel_folder,
                            "depth": len(new_parts),
                            "top_folder": new_parts[0],
                            "direct_files": 0,
                            "recursive_files": 0,
                            "total_bytes": 0,
                            "videos": 0,
                            "pdfs": 0,
                            "sample_files": [],
                            "resource_key": child_rk,
                        }
                    await _walk(
                        child_id,
                        child_rk,
                        new_parts,
                        ancestor_ids + [child_id],
                        depth + 1,
                    )

            await _walk(real_root_id, root_rk, [], [real_root_id], 0)

            subfolders_list = sorted(
                subfolders_map.values(),
                key=lambda sf: [natural_sort_key(p) for p in sf["rel_path"].split("/")],
            )
            total_bytes = sum(a["size"] for a in all_files)
            total_videos = sum(1 for a in all_files if a["is_video"])
            total_pdfs = sum(1 for a in all_files if a["is_pdf"])
            total_texts = sum(1 for a in all_files if a.get("is_text"))
            root_direct = [a for a in all_files if not a["top_folder"]]

            if log_fn:
                log_fn(
                    f"Drive '{root_name}' escaneado ({modo.upper()}): {len(subfolders_list)} subpasta(s) | "
                    f"{len(all_files)} arquivo(s) ({total_videos} vídeo(s), {total_pdfs} PDF(s), {total_texts} texto(s)) | "
                    f"{formatar_tamanho(total_bytes) if total_bytes else 'tamanho sob demanda'}",
                    "ok",
                )

            return {
                "root_id": real_root_id,
                "root_name": root_name,
                "resource_key": root_rk,
                "auth_mode": modo,
                "total_files": len(all_files),
                "total_bytes": total_bytes,
                "total_videos": total_videos,
                "total_pdfs": total_pdfs,
                "total_texts": total_texts,
                "root_direct_files": len(root_direct),
                "subfolders": subfolders_list,
                "all_files": all_files,
            }

    async def ler_texto_arquivo(
        self,
        session: aiohttp.ClientSession,
        file_info: dict,
        max_bytes: int = 256 * 1024,
        cancel_event: Optional[asyncio.Event] = None,
    ) -> str:
        """Lê um arquivo de texto (.txt/.md) pequeno do Drive para pré-visualização, edição ou envio como mensagem."""
        tmp_path = GDRIVE_DL_DIR / f"txt_{file_info['id'][:12]}_{secrets.token_hex(3)}.txt"
        try:
            await self.baixar_arquivo(session, file_info, tmp_path, cancel_event=cancel_event)
            raw = tmp_path.read_bytes()[:max_bytes]
            try:
                return raw.decode("utf-8").strip()
            except UnicodeDecodeError:
                return raw.decode("latin-1", errors="ignore").strip()
        finally:
            try:
                tmp_path.unlink(missing_ok=True)
            except Exception:
                pass

    async def baixar_arquivo(
        self,
        session: aiohttp.ClientSession,
        file_info: dict,
        dest_path: Path,
        progress_cb=None,
        cancel_event: Optional[asyncio.Event] = None,
    ) -> Path:
        """Baixa um arquivo do Google Drive em streaming (1 MB/chunk) sem carregar na RAM."""
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        part_path = dest_path.with_name(dest_path.name + ".part")
        fid = file_info["id"]
        frk = file_info.get("resource_key") or ""
        export_mime = file_info.get("export_mime") or ""
        expected_size = int(file_info.get("size") or 0)
        modo = self.modo_atual()

        async def _montar_requisicao() -> Tuple[str, dict, dict]:
            if modo in ("oauth", "api_key"):
                headers = await self._headers_api(session, item_id=fid, resource_key=frk)
                if export_mime:
                    url = f"{self.API_BASE}/files/{fid}/export"
                    qp = self._params_api_base({"mimeType": export_mime})
                else:
                    url = f"{self.API_BASE}/files/{fid}"
                    qp = self._params_api_base(
                        {
                            "alt": "media",
                            "supportsAllDrives": "true",
                            "acknowledgeAbuse": "true",
                        }
                    )
                return url, headers, qp

            headers = {"User-Agent": self.USER_AGENT}
            if export_mime:
                url = f"https://docs.google.com/feeds/download/documents/export/Export"
                qp = {"id": fid, "exportFormat": "pdf"}
            else:
                url = "https://drive.usercontent.google.com/download"
                qp = {"id": fid, "export": "download", "confirm": "t"}
                if frk:
                    qp["resourcekey"] = frk
            return url, headers, qp

        async def _gravar_stream(resp: aiohttp.ClientResponse) -> Path:
            total = int(resp.headers.get("Content-Length") or expected_size or 0)
            baixado = 0
            inicio = time.monotonic()
            ultimo_emit = 0.0
            primeiros_bytes = b""

            with open(part_path, "wb") as fp:
                async for chunk in resp.content.iter_chunked(1024 * 1024):
                    if cancel_event and cancel_event.is_set():
                        raise asyncio.CancelledError()
                    if not chunk:
                        continue
                    if len(primeiros_bytes) < 512:
                        primeiros_bytes += chunk[: 512 - len(primeiros_bytes)]
                    fp.write(chunk)
                    baixado += len(chunk)
                    agora = time.monotonic()
                    if progress_cb and (agora - ultimo_emit >= 0.35 or (total and baixado >= total)):
                        ultimo_emit = agora
                        dt = max(0.05, agora - inicio)
                        mb_s = (baixado / (1024 * 1024)) / dt
                        pct = (baixado / total * 100.0) if total > 0 else 0.0
                        progress_cb(baixado, total, pct, mb_s)

            # Proteção contra página HTML disfarçada de vídeo/PDF (quota/login do Google Drive)
            ext_low = dest_path.suffix.lower()
            if ext_low not in (".html", ".htm"):
                head = primeiros_bytes.lstrip().lower()
                if head.startswith(b"<!doctype html") or head.startswith(b"<html"):
                    part_path.unlink(missing_ok=True)
                    raise RuntimeError(
                        "Google Drive retornou uma página HTML em vez do arquivo (arquivo privado ou cota pública excedida). "
                        "Conecte sua conta Google (OAuth2) para baixar sem limite público."
                    )

            part_path.replace(dest_path)
            return dest_path

        for tentativa in range(3):
            if cancel_event and cancel_event.is_set():
                raise asyncio.CancelledError()
            try:
                url, headers, qp = await _montar_requisicao()
                async with session.get(url, headers=headers, params=qp, allow_redirects=True) as resp:
                    if resp.status in (429, 500, 502, 503, 504) and tentativa < 2:
                        await asyncio.sleep(2.0 * (tentativa + 1))
                        continue
                    if resp.status >= 400:
                        txt_err = (await resp.text(errors="ignore"))[:240]
                        raise RuntimeError(
                            f"Falha ao baixar '{file_info['name']}' (HTTP {resp.status}): {txt_err}"
                        )

                    ctype = (resp.headers.get("Content-Type") or "").lower()
                    # Em modo público, arquivos grandes (>100 MB) podem exibir formulário de confirmação de vírus
                    if (
                        modo == "public"
                        and "text/html" in ctype
                        and dest_path.suffix.lower() not in (".html", ".htm")
                    ):
                        html_conf = await resp.text(errors="ignore")
                        m_form = re.search(
                            r'<form[^>]+id="download-form"[^>]+action="([^"]+)"[^>]*>(.*?)</form>',
                            html_conf,
                            re.IGNORECASE | re.DOTALL,
                        )
                        if not m_form:
                            raise RuntimeError(
                                "Google Drive bloqueou o download público deste arquivo (privado ou limite de cota). "
                                "Conecte sua conta Google via OAuth2."
                            )
                        action_url = _html.unescape(m_form.group(1))
                        form_body = m_form.group(2)
                        form_params = {}
                        for inp in re.finditer(
                            r'<input[^>]+name="([^"]+)"[^>]+value="([^"]*)"',
                            form_body,
                            re.IGNORECASE,
                        ):
                            form_params[inp.group(1)] = _html.unescape(inp.group(2))
                        async with session.get(
                            action_url,
                            headers=headers,
                            params=form_params,
                            allow_redirects=True,
                        ) as resp2:
                            if resp2.status >= 400:
                                raise RuntimeError(
                                    f"Falha na confirmação de download de '{file_info['name']}' (HTTP {resp2.status})."
                                )
                            return await _gravar_stream(resp2)

                    return await _gravar_stream(resp)
            except asyncio.CancelledError:
                part_path.unlink(missing_ok=True)
                raise
            except Exception:
                part_path.unlink(missing_ok=True)
                if tentativa >= 2:
                    raise
                await asyncio.sleep(2.0 * (tentativa + 1))

        raise RuntimeError(f"Não foi possível baixar '{file_info['name']}' do Google Drive.")


def _gerar_hashtag_subpasta(nome: str) -> str:
    """Converte o nome da subpasta em uma #hashtag clicável limpa no Telegram."""
    sem_acento = (
        unicodedata.normalize("NFKD", str(nome or ""))
        .encode("ascii", "ignore")
        .decode("ascii")
    )
    limpo = re.sub(r"[^A-Za-z0-9]+", "_", sem_acento).strip("_")
    if not limpo:
        return "#Subpasta"
    if limpo[0].isdigit():
        limpo = f"S_{limpo}"
    return f"#{limpo[:48]}"


def _resumo_fila_gdrive() -> dict:
    itens = [
        {
            "id": it["id"],
            "label": it["label"],
            "drive_link": it["drive_link"],
            "scope": it["scope"],
            "subfolder_name": it.get("subfolder_name") or "",
            "dest_summary": it["dest_summary"],
            "status": it["status"],
            "error": it.get("error") or "",
        }
        for it in state.gdrive_queue
    ]
    return {"items": itens, "running": bool(state.gdrive_queue_running)}


async def executar_tarefa_gdrive(params: dict, run_id: int, _from_queue: bool = False):
    """
    Baixa e envia arquivos diretamente de uma raiz (ou subpasta) do Google Drive para o Telegram.
    Modos suportados:
      - scope="all" + dest_kind="forum"       -> Todo o Drive em um Supergrupo com Tópicos (novo ou existente)
      - scope="all" + dest_kind="channel"     -> Todo o Drive em um Canal (novo ou existente)
      - scope="subfolder" + dest_kind="topic" -> Uma subpasta do Drive em um Tópico (novo ou existente)
      - scope="subfolder" + dest_kind="channel" -> Uma subpasta do Drive em um Canal (novo ou existente)
    Baixa 1 arquivo por vez em streaming e remove o temporário logo após enviar (baixo uso de RAM e disco).
    """
    cancel_event = state.cancel_event
    state.cfg = carregar_config()
    cfg_snapshot = json.loads(json.dumps(state.cfg))

    bots_conectados: List[Tuple[dict, Client]] = []
    db: Optional[ProgressDB] = None

    try:
        drive_link = str(params.get("drive_link") or "").strip()
        root_id, resource_key = extrair_gdrive_id_e_chave(drive_link)
        scope = str(params.get("scope") or "all").strip().lower()  # "all" | "subfolder"
        subfolder_id = str(params.get("subfolder_id") or "").strip()
        dest_kind = str(params.get("dest_kind") or "forum").strip().lower()  # "forum" | "channel" | "topic"
        dest_mode = str(params.get("dest_mode") or "create").strip().lower()  # "create" | "existing"
        file_filter = str(params.get("file_filter") or "all").strip().lower()  # "all" | "video_pdf" | "video" | "pdf"
        only_download = bool(params.get("only_download", False))
        keep_local_copy = bool(params.get("keep_local_copy", False)) or only_download
        local_save_dir_raw = str(params.get("local_save_dir") or "").strip().strip('"')

        # Personalização de mensagens e legendas (editadas antes de encaminhar)
        caption_mode = str(params.get("caption_mode") or "caption").strip().lower()
        include_filename = bool(params.get("include_filename", True))
        custom_template = str(params.get("custom_template") or "").strip()
        custom_footer = str(params.get("custom_footer") or "").strip()
        custom_block_format = str(params.get("custom_block_format") or "none").strip()
        intro_message = str(params.get("intro_message") or "").strip()
        send_txt_as_message = bool(params.get("send_txt_as_message", True))
        merge_txt_into_media = bool(params.get("merge_txt_into_media", True))
        mark_subfolder_before = bool(params.get("mark_subfolder_before", True))
        subfolder_marker_template = str(
            params.get("subfolder_marker_template") or "📂 **{subpasta}**"
        ).strip()
        subfolder_marker_format = str(params.get("subfolder_marker_format") or "none").strip()
        include_subfolder_hashtag = bool(params.get("include_subfolder_hashtag", False))
        custom_items_raw = params.get("custom_items") or {}
        custom_items: Dict[str, dict] = (
            {str(k): v for k, v in custom_items_raw.items() if isinstance(v, dict)}
            if isinstance(custom_items_raw, dict)
            else {}
        )

        # Tabela de Mapeamento Origem (Subpastas) -> Destino Existente (Tópico ou Canal)
        raw_mappings = params.get("subfolder_mappings") or []
        if (
            dest_mode == "existing"
            and isinstance(raw_mappings, list)
            and len(raw_mappings) > 0
            and not params.get("_is_mapping_subjob")
            and not only_download
        ):
            mappings_ativos = [
                m for m in raw_mappings
                if isinstance(m, dict) and m.get("enabled", True) is not False and m.get("subfolder_id") and m.get("dest_chat_id")
            ]
            if not mappings_ativos:
                raise ValueError("Marque pelo menos uma subpasta de origem com destino na tabela de mapeamento.")

            state.upload_status = {
                "running": True,
                "current_file": "Preparando tabela de mapeamento do Google Drive...",
                "phase": "escaneando Drive",
                "file_pct": 0.0,
                "speed_mb": 0.0,
                "done": 0,
                "skipped": 0,
                "failed": 0,
                "total": 0,
            }
            state.emit("status", state.upload_status, force=True)

            gdrive_map = GoogleDriveClient(state.cfg)
            cached_map = state.gdrive_last_scan
            if (
                cached_map
                and cached_map.get("root_id") == root_id
                and cached_map.get("auth_mode") == gdrive_map.modo_atual()
                and not params.get("force_rescan", False)
            ):
                scan_map = cached_map
            else:
                scan_map = await gdrive_map.escanear_arvore(
                    root_id, resource_key=resource_key, log_fn=state.log
                )
                state.gdrive_last_scan = scan_map

            # Atribui cada arquivo à subpasta mapeada mais específica (mais profunda) para evitar duplicação
            mapped_ids_set = {str(m["subfolder_id"]) for m in mappings_ativos}
            arquivos_por_regra: Dict[str, List[str]] = {str(m["subfolder_id"]): [] for m in mappings_ativos}
            for a in (scan_map.get("all_files") or []):
                fids = [str(x) for x in (a.get("folder_ids") or [])]
                if not a.get("top_folder") and "__root__" in mapped_ids_set:
                    arquivos_por_regra["__root__"].append(a["id"])
                    continue
                alvo_regra = None
                for fid in reversed(fids):
                    if fid in mapped_ids_set:
                        alvo_regra = fid
                        break
                if alvo_regra is not None:
                    arquivos_por_regra[alvo_regra].append(a["id"])

            total_regras = len(mappings_ativos)
            state.log(
                f"Iniciando envio por Tabela de Mapeamento: {total_regras} subpasta(s) configurada(s).",
                "info",
            )
            for idx_r, reg in enumerate(mappings_ativos, start=1):
                if cancel_event.is_set():
                    raise asyncio.CancelledError()
                sid = str(reg["subfolder_id"])
                exp_ids = arquivos_por_regra.get(sid) or []
                if not exp_ids:
                    state.log(
                        f"Mapeamento [{idx_r}/{total_regras}]: '{reg.get('subfolder_name') or sid}' sem arquivos pendentes; pulando.",
                        "warn",
                    )
                    continue
                dk_reg = str(reg.get("dest_kind") or "topic").strip().lower()
                if dk_reg == "forum":
                    dk_reg = "topic"
                sub_p = dict(params)
                sub_p.update(
                    {
                        "_is_mapping_subjob": True,
                        "_explicit_file_ids": exp_ids,
                        "subfolder_mappings": [],
                        "scope": "subfolder",
                        "subfolder_id": sid,
                        "dest_mode": "existing",
                        "target_chat_id": int(reg["dest_chat_id"]),
                        "dest_kind": "channel" if dk_reg == "channel" else "topic",
                        "topic_mode": str(reg.get("topic_mode") or "existing").strip().lower(),
                        "target_topic_id": int(reg["target_topic_id"]) if reg.get("target_topic_id") else None,
                        "new_topic_name": str(reg.get("new_topic_name") or reg.get("subfolder_name") or "").strip(),
                    }
                )
                state.log(
                    f"Mapeamento [{idx_r}/{total_regras}]: '{reg.get('subfolder_rel_path') or reg.get('subfolder_name') or sid}' "
                    f"({len(exp_ids)} arq.) → destino ID {sub_p['target_chat_id']}"
                    f"{' (Canal)' if sub_p['dest_kind'] == 'channel' else (' • Tópico #' + str(sub_p['target_topic_id']) if sub_p['topic_mode'] == 'existing' and sub_p['target_topic_id'] else ' • Novo tópico: ' + (sub_p['new_topic_name'] or 'auto'))}",
                    "info",
                )
                await executar_tarefa_gdrive(sub_p, run_id, _from_queue=True)

            state.log(f"Tabela de mapeamento concluída ({total_regras} origem(ns) processada(s))!", "ok")
            return

        if scope == "subfolder" and not subfolder_id:
            raise ValueError("Selecione qual subpasta do Google Drive deseja enviar.")

        state.upload_status = {
            "running": True,
            "current_file": "Conectando ao Google Drive...",
            "phase": "escaneando Drive",
            "file_pct": 0.0,
            "speed_mb": 0.0,
            "done": 0,
            "skipped": 0,
            "failed": 0,
            "total": 0,
        }
        state.emit("status", state.upload_status, force=True)

        gdrive = GoogleDriveClient(state.cfg)
        cached = state.gdrive_last_scan
        if (
            cached
            and cached.get("root_id") == root_id
            and cached.get("auth_mode") == gdrive.modo_atual()
            and not params.get("force_rescan", False)
        ):
            scan_data = cached
            state.log(
                f"Usando índice em cache do Drive '{scan_data['root_name']}' ({scan_data['total_files']} arquivo(s)).",
                "info",
            )
        else:
            scan_data = await gdrive.escanear_arvore(
                root_id, resource_key=resource_key, log_fn=state.log
            )
            state.gdrive_last_scan = scan_data

        all_files = list(scan_data.get("all_files") or [])
        subfolders_by_id = {sf["id"]: sf for sf in (scan_data.get("subfolders") or [])}

        # Filtra pela subpasta escolhida (se scope == "subfolder")
        subpasta_sel: Optional[dict] = None
        explicit_ids_raw = params.get("_explicit_file_ids")
        if scope == "subfolder":
            if subfolder_id == "__root__":
                arquivos_alvo = [a for a in all_files if not a["top_folder"]]
                subpasta_sel = {
                    "id": "__root__",
                    "name": scan_data["root_name"],
                    "rel_path": scan_data["root_name"],
                }
            else:
                subpasta_sel = subfolders_by_id.get(subfolder_id)
                if not subpasta_sel:
                    raise ValueError(
                        "Subpasta selecionada não encontrada no índice do Drive. Escaneie o link novamente."
                    )
                arquivos_alvo = [
                    a for a in all_files if subfolder_id in (a.get("folder_ids") or [])
                ]
        else:
            arquivos_alvo = all_files

        if isinstance(explicit_ids_raw, list) and explicit_ids_raw:
            exp_set = {str(x) for x in explicit_ids_raw}
            arquivos_alvo = [a for a in arquivos_alvo if str(a["id"]) in exp_set]

        # Filtra por tipo de arquivo (mantendo .txt/.md quando send_txt_as_message/merge_txt_into_media está ativo)
        manter_txt = send_txt_as_message or merge_txt_into_media
        if file_filter == "video_pdf":
            arquivos_alvo = [
                a for a in arquivos_alvo
                if a["is_video"] or a["is_pdf"] or (manter_txt and a.get("is_text"))
            ]
        elif file_filter == "video":
            arquivos_alvo = [
                a for a in arquivos_alvo
                if a["is_video"] or (manter_txt and a.get("is_text"))
            ]
        elif file_filter == "pdf":
            arquivos_alvo = [
                a for a in arquivos_alvo
                if a["is_pdf"] or (manter_txt and a.get("is_text"))
            ]

        # Aplica seleção individual (itens desmarcados no editor pré-envio)
        if custom_items:
            arquivos_alvo = [
                a for a in arquivos_alvo
                if custom_items.get(a["id"], {}).get("enabled", True) is not False
            ]

        if not arquivos_alvo:
            state.log("Nenhum arquivo encontrado no Google Drive para os filtros selecionados.", "warn")
            return

        # Organiza plano de tópicos/seções preservando ordem natural
        # Estrutura: [(nome_topico_ou_None, [(nome_secao, [file_info, ...]), ...]), ...]
        plano_topicos: List[Tuple[Optional[str], List[Tuple[str, List[dict]]]]] = []
        if scope == "subfolder" and subpasta_sel:
            base_prefix = (subpasta_sel["rel_path"] + "/") if subpasta_sel["id"] != "__root__" else ""
            secoes_map: Dict[str, List[dict]] = {}
            for a in arquivos_alvo:
                fp = a.get("folder_path") or ""
                if base_prefix and fp.startswith(base_prefix):
                    sec = fp[len(base_prefix) :] or subpasta_sel["name"]
                elif fp == subpasta_sel.get("rel_path"):
                    sec = subpasta_sel["name"]
                else:
                    sec = subpasta_sel["name"]
                secoes_map.setdefault(sec, []).append(a)
            secoes_ord = [
                (sec, sorted(arqs, key=lambda x: natural_sort_key(x["name"])))
                for sec, arqs in sorted(
                    secoes_map.items(),
                    key=lambda kv: [natural_sort_key(p) for p in kv[0].split("/")],
                )
            ]
            plano_topicos.append((subpasta_sel["name"], secoes_ord))
        else:
            # Todo o Drive: cada subpasta raiz vira um tópico; arquivos soltos na raiz vão em Geral
            top_map: Dict[str, Dict[str, List[dict]]] = {}
            for a in arquivos_alvo:
                top_nome = a.get("top_folder") or ""
                sec_nome = a.get("sub_folder") or scan_data["root_name"]
                top_map.setdefault(top_nome, {}).setdefault(sec_nome, []).append(a)

            chaves_top = sorted(
                top_map.keys(),
                key=lambda k: (0 if k == "" else 1, natural_sort_key(k)),
            )
            for top_k in chaves_top:
                secoes_ord = [
                    (sec, sorted(arqs, key=lambda x: natural_sort_key(x["name"])))
                    for sec, arqs in sorted(
                        top_map[top_k].items(),
                        key=lambda kv: [natural_sort_key(p) for p in kv[0].split("/")],
                    )
                ]
                plano_topicos.append((top_k or None, secoes_ord))

        total_arquivos = sum(len(arqs) for _, secs in plano_topicos for _, arqs in secs)
        state.upload_status["total"] = total_arquivos
        state.emit("status", state.upload_status, force=True)

        # Diretório de download (temporário ou pasta escolhida pelo usuário)
        if keep_local_copy and local_save_dir_raw:
            base_dl_dir = Path(local_save_dir_raw).expanduser().resolve()
        elif only_download:
            base_dl_dir = (BASE_DIR / "downloads_gdrive" / _sanitizar_nome_arquivo(scan_data["root_name"])).resolve()
        else:
            base_dl_dir = GDRIVE_DL_DIR
        base_dl_dir.mkdir(parents=True, exist_ok=True)

        # Modo somente download local (sem Telegram)
        if only_download:
            dl_timeout = aiohttp.ClientTimeout(total=None, sock_connect=30, sock_read=300)
            async with aiohttp.ClientSession(timeout=dl_timeout) as dl_session:
                baixados = 0
                for _, secs in plano_topicos:
                    for _, arqs in secs:
                        for finfo in arqs:
                            if cancel_event.is_set():
                                raise asyncio.CancelledError()
                            rel_parts = [_sanitizar_nome_arquivo(p) for p in finfo["rel_path"].split("/") if p]
                            dest_arq = base_dl_dir.joinpath(*rel_parts)
                            if dest_arq.is_file() and (not finfo["size"] or dest_arq.stat().st_size == finfo["size"]):
                                state.upload_status["skipped"] += 1
                                state.emit("status", state.upload_status)
                                continue
                            state.upload_status["phase"] = "baixando do Drive"
                            state.upload_status["current_file"] = finfo["rel_path"]
                            state.upload_status["file_pct"] = 0.0
                            state.emit("status", state.upload_status, force=True)

                            def _dl_cb(cur, tot, pct, mb_s, _rel=finfo["rel_path"]):
                                state.upload_status["phase"] = "baixando do Drive"
                                state.upload_status["current_file"] = _rel
                                state.upload_status["file_pct"] = round(pct, 1)
                                state.upload_status["speed_mb"] = round(mb_s, 2)
                                state.emit("status", state.upload_status)

                            try:
                                await gdrive.baixar_arquivo(
                                    dl_session, finfo, dest_arq, progress_cb=_dl_cb, cancel_event=cancel_event
                                )
                                baixados += 1
                                state.upload_status["done"] = baixados
                                state.upload_status["file_pct"] = 100.0
                                state.emit("status", state.upload_status)
                                state.log(f"Baixado do Drive: {finfo['rel_path']}", "ok")
                            except asyncio.CancelledError:
                                raise
                            except Exception as e_dl:
                                state.upload_status["failed"] += 1
                                state.log(f"Erro ao baixar '{finfo['name']}': {e_dl}", "error")
            state.log(
                f"Download do Google Drive concluído em '{base_dl_dir}'! "
                f"Baixados: {state.upload_status['done']} | Pulados: {state.upload_status['skipped']} | "
                f"Falhas: {state.upload_status['failed']}",
                "ok",
            )
            return

        # ---- Envio para o Telegram ----
        profile = SPEED_PROFILES.get(
            params.get("speed_profile", "equilibrado"), SPEED_PROFILES["equilibrado"]
        )
        parallel_conns = max(1, min(4, int(params.get("parallel_conns", profile["connections"]))))

        user_client = await state.garantir_user_client(parallel_conns=parallel_conns)
        limits = await state.atualizar_diagnostico_conta()
        assert limits is not None

        use_progress_db = bool(params.get("use_progress_db", True))
        force_reupload = bool(params.get("force_reupload", False))
        enable_tables = bool(params.get("enable_tables", state.cfg.get("enable_tables", True)))
        pin_general_table = bool(params.get("pin_general_table", state.cfg.get("pin_general_table", True)))
        tag_blockquote = bool(params.get("tag_blockquote", state.cfg.get("tag_blockquote", True)))
        tag_style = params.get("tag_style") or state.cfg.get("tag_style", "letras000")
        tag_prefix = (params.get("tag_prefix") or state.cfg.get("tag_prefix", "AA")).strip()
        forum_layout = params.get("forum_layout", "list")

        preset_id = params.get("preset_id") or cfg_snapshot.get("active_preset_id")
        preset = next(
            (p for p in cfg_snapshot["presets"] if p["id"] == preset_id),
            cfg_snapshot["presets"][0],
        )
        antiban = AntiBanManager(profile, state.log, cancel_event)

        if params.get("use_bots", True):
            bots_conectados = await conectar_bots_ativos(
                state.cfg, cancel_event, parallel_conns=parallel_conns
            )
        if use_progress_db:
            db = ProgressDB(DB_FILE)

        thumb_cfg = await _preparar_thumb_fixa(params)

        # Resolve ou cria destino no Telegram conforme modo escolhido
        nome_padrao_dest = (
            subpasta_sel["name"]
            if (scope == "subfolder" and subpasta_sel)
            else scan_data["root_name"]
        )
        nome_dest = (params.get("new_dest_name") or "").strip() or nome_padrao_dest
        dest_eh_forum = dest_kind in ("forum", "topic")

        if dest_mode == "existing":
            raw_tid = params.get("target_chat_id")
            if not raw_tid:
                raise ValueError("Selecione um grupo/supergrupo ou canal de destino existente.")
            target_id = int(raw_tid)
            chat_obj = await user_client.get_chat(target_id)
            eh_forum = bool(getattr(chat_obj, "is_forum", False))
            if dest_eh_forum and not eh_forum:
                # Tenta ativar tópicos se for um supergrupo sem fórum ativo
                try:
                    peer = await user_client.resolve_peer(target_id)
                    await user_client.invoke(ToggleForum(channel=peer, enabled=True))
                    chat_obj = await user_client.get_chat(target_id)
                    eh_forum = True
                    state.log(f"Modo Tópicos ativado no supergrupo '{chat_obj.title}'.", "ok")
                except Exception as e_tf:
                    state.log(
                        f"Aviso: não foi possível ativar tópicos em '{getattr(chat_obj, 'title', target_id)}' ({e_tf}). Enviando sem tópicos.",
                        "warn",
                    )
                    eh_forum = False
            if dest_kind == "channel":
                eh_forum = False
        else:
            if dest_eh_forum:
                chat_obj = await _criar_supergrupo_forum(
                    user_client,
                    nome_dest[:128],
                    f"Acervo importado do Google Drive ({scan_data['root_name']})",
                    forum_layout,
                )
                target_id = int(chat_obj.id)
                eh_forum = True
            else:
                res_ch = await _executar_com_floodwait(
                    lambda: user_client.invoke(
                        CreateChannel(
                            title=nome_dest[:128],
                            about=f"Acervo importado do Google Drive ({scan_data['root_name']})",
                            broadcast=True,
                            megagroup=False,
                        )
                    ),
                    cancel_event,
                    "criação do canal (Google Drive)",
                )
                target_id = _chat_id_from_raw(res_ch.chats[0])
                chat_obj = await user_client.get_chat(target_id)
                eh_forum = False
                state.log(f"Novo canal criado para o Drive: '{chat_obj.title}'", "ok")
            state.emit("dialogs_refresh", {})

        if state.ghost:
            await state.ghost.forcar_offline()

        workers = await _preparar_workers(
            user_client,
            chat_obj,
            target_id,
            eh_forum,
            bots_conectados,
            params.get("use_bots", True),
            cancel_event,
        )
        pool_workers = PyrogramWorkerPool(workers)

        # Tópico fixo quando o usuário escolhe "Subpasta -> Tópico específico"
        fixed_reply_topic: Optional[int] = None
        if scope == "subfolder" and dest_kind == "topic" and eh_forum:
            topic_mode = str(params.get("topic_mode") or "create").strip().lower()
            if topic_mode == "existing" and params.get("target_topic_id"):
                fixed_reply_topic = int(params["target_topic_id"])
            else:
                nome_topico_novo = (
                    (params.get("new_topic_name") or "").strip()
                    or (subpasta_sel["name"] if subpasta_sel else nome_dest)
                )
                fixed_reply_topic = await obter_ou_criar_topico(
                    user_client,
                    chat_obj,
                    target_id,
                    nome_topico_novo,
                    db,
                    {},
                    forcar_forum=True,
                )

        state.log(
            f"Iniciando Drive → Telegram: {total_arquivos} arquivo(s) | "
            f"Destino: '{getattr(chat_obj, 'title', target_id)}' ({'Supergrupo Fórum' if eh_forum else 'Canal'}) | "
            f"Modo Drive: {gdrive.modo_atual().upper()}",
            "info",
        )

        cache_topicos: Dict[str, int] = {}
        tabela_geral_entradas: List[dict] = []
        seq_global = 0
        global_tag_idx = 0
        limite_bot_bytes = 1950 * 1024 * 1024
        max_conta_bytes = limits["max_file_bytes"]

        dl_timeout = aiohttp.ClientTimeout(total=None, sock_connect=30, sock_read=300)
        intro_enviada_global = False
        async with aiohttp.ClientSession(timeout=dl_timeout) as dl_session:
            for idx_top, (nome_topico, secoes) in enumerate(plano_topicos, start=1):
                if cancel_event.is_set():
                    raise asyncio.CancelledError()

                nome_topico_alvo = nome_topico or scan_data["root_name"] or "Geral"
                if fixed_reply_topic is not None:
                    reply_topico = fixed_reply_topic
                elif eh_forum:
                    reply_topico = (
                        1
                        if nome_topico is None
                        else await obter_ou_criar_topico(
                            user_client,
                            chat_obj,
                            target_id,
                            nome_topico_alvo,
                            db,
                            cache_topicos,
                            forcar_forum=True,
                        )
                    )
                else:
                    reply_topico = None

                # Mensagem personalizada de abertura (editada antes de encaminhar)
                if intro_message and (eh_forum or not intro_enviada_global):
                    intro_render = _render_placeholders_texto(
                        intro_message,
                        {
                            "pasta": nome_topico_alvo,
                            "topico": nome_topico_alvo,
                            "raiz": scan_data["root_name"],
                            "total": total_arquivos,
                        },
                    )
                    intro_html = _texto_personalizado_para_html(intro_render, custom_block_format)
                    if intro_html:
                        await _enviar_texto_longo(
                            user_client,
                            chat_obj.id,
                            intro_html,
                            cancel_event,
                            f"mensagem inicial ({nome_topico_alvo})",
                            reply_to=reply_topico,
                        )
                    intro_enviada_global = True

                for sec_idx, (sec_nome, arqs) in enumerate(secoes, start=1):
                    if cancel_event.is_set():
                        raise asyncio.CancelledError()

                    # Mapeia arquivos .txt/.md homônimos na mesma pasta para mesclar na legenda do .mp4/PDF
                    txt_companions: Dict[str, dict] = {}
                    txt_ids_mesclados: set = set()
                    if merge_txt_into_media:
                        stems_midia = {
                            Path(fi["name"]).stem.strip().lower()
                            for fi in arqs
                            if not fi.get("is_text")
                        }
                        for fi in arqs:
                            if fi.get("is_text"):
                                st_key = Path(fi["name"]).stem.strip().lower()
                                if st_key in stems_midia and st_key not in txt_companions:
                                    txt_companions[st_key] = fi
                                    txt_ids_mesclados.add(fi["id"])

                    pendentes: List[Tuple[int, dict, str, str]] = []
                    for i_arq, finfo in enumerate(arqs, start=1):
                        if finfo["id"] in txt_ids_mesclados:
                            continue
                        seq_global += 1
                        db_key = f"gdrive:{finfo['id']}"
                        tag_aula = _gerar_tag_por_indice(
                            global_tag_idx, tag_style, tag_prefix, idx_top, i_arq
                        )
                        global_tag_idx += 1

                        if db and not force_reupload and db.ja_enviado(target_id, db_key):
                            state.upload_status["skipped"] += 1
                            continue
                        pendentes.append((i_arq, finfo, db_key, tag_aula))

                    if not pendentes:
                        state.emit("status", state.upload_status)
                        continue

                    if preset.get("usar_figurinha_invisivel") and preset.get(
                        "figurinha_posicao"
                    ) in ("antes", "ambos"):
                        await _enviar_figurinha_invisivel(
                            user_client, chat_obj.id, preset, reply_topico, cancel_event
                        )

                    # Reconhece o nome da subpasta imediata que contém os PDFs/vídeos desta seção
                    subpasta_imediata = (
                        pendentes[0][1].get("parent_folder")
                        or (sec_nome.split("/")[-1].strip() if "/" in sec_nome else sec_nome)
                        or nome_topico_alvo
                    )
                    tag_subpasta = _gerar_hashtag_subpasta(subpasta_imediata)

                    if mark_subfolder_before and subpasta_imediata:
                        marc_txt = _render_placeholders_texto(
                            subfolder_marker_template or "📂 **{subpasta}**",
                            {
                                "subpasta": subpasta_imediata,
                                "subpasta_imediata": subpasta_imediata,
                                "pasta": subpasta_imediata,
                                "caminho_pasta": sec_nome,
                                "topico": nome_topico_alvo,
                                "indice": sec_idx,
                                "total_pastas": len(secoes),
                                "total_arquivos": len(pendentes),
                                "tag_subpasta": tag_subpasta,
                            },
                        )
                        if include_subfolder_hashtag and tag_subpasta not in marc_txt:
                            marc_txt = f"{marc_txt}\n{tag_subpasta}"
                        marc_html = _texto_personalizado_para_html(
                            marc_txt, subfolder_marker_format
                        )
                        if marc_html:
                            await _enviar_texto_longo(
                                user_client,
                                chat_obj.id,
                                marc_html,
                                cancel_event,
                                f"marcador subpasta '{subpasta_imediata}'",
                                reply_to=reply_topico,
                            )
                            state.log(
                                f"Subpasta marcada antes dos arquivos: '{subpasta_imediata}' ({len(pendentes)} item(ns))",
                                "info",
                            )

                    if enable_tables:
                        linhas_mini = "\n".join(
                            f"{tg} - {_html.escape(Path(fi['name']).stem)}"
                            for _, fi, _, tg in pendentes
                        )
                        titulo_mod = (
                            f"{nome_topico} • {sec_nome}"
                            if nome_topico and nome_topico != sec_nome
                            else sec_nome
                        )
                        mini_html = (
                            f"➥ <b>{_html.escape(titulo_mod)}</b>\n\n"
                            f"<blockquote>{linhas_mini}</blockquote>"
                        )
                        tkw_msg = _filtrar_kwargs_assinatura(
                            user_client.send_message,
                            _thread_kwargs(user_client.send_message, reply_topico),
                        )
                        mini_msg = await _executar_com_floodwait(
                            lambda html_txt=mini_html[:4000], kw=tkw_msg: user_client.send_message(
                                chat_obj.id,
                                html_txt,
                                parse_mode=enums.ParseMode.HTML,
                                **kw,
                            ),
                            cancel_event,
                            f"Mini Tabela {sec_nome}",
                        )
                        tabela_geral_entradas.append(
                            {
                                "titulo": titulo_mod,
                                "msg_id": mini_msg.id,
                                "qtd": len(pendentes),
                                "tag_ini": pendentes[0][3],
                                "tag_fim": pendentes[-1][3],
                            }
                        )
                    elif (not mark_subfolder_before) and preset.get("enviar_nome_subpasta_antes"):
                        cab_html = _render_template_html(
                            preset.get("pasta_template", "{icon} **{pasta}**"),
                            {
                                "icon": preset.get("pasta_icon", "📂"),
                                "pasta": _html.escape(sec_nome),
                                "subpasta": _html.escape(sec_nome),
                                "indice": sec_idx,
                                "total_pastas": len(secoes),
                                "total_arquivos": len(arqs),
                            },
                            preset.get("pasta_block_format", "none"),
                        )
                        tkw_msg = _filtrar_kwargs_assinatura(
                            user_client.send_message,
                            _thread_kwargs(user_client.send_message, reply_topico),
                        )
                        await _executar_com_floodwait(
                            lambda html_txt=cab_html[:4000], kw=tkw_msg: user_client.send_message(
                                chat_obj.id,
                                html_txt,
                                parse_mode=enums.ParseMode.HTML,
                                **kw,
                            ),
                            cancel_event,
                            f"cabeçalho {sec_nome}",
                        )

                    for idx_local, finfo, db_key, tag_aula in pendentes:
                        if cancel_event.is_set():
                            raise asyncio.CancelledError()

                        item_ov = custom_items.get(finfo["id"]) or {}
                        item_mode = str(item_ov.get("mode") or "inherit").strip().lower()
                        if item_mode == "inherit":
                            item_mode = caption_mode
                        nome_limpo_exib = Path(finfo["name"]).stem

                        # Caso especial: arquivo .txt/.md enviado como mensagem de texto no Telegram
                        if finfo.get("is_text") and send_txt_as_message:
                            try:
                                texto_msg_raw = str(item_ov.get("text") or "").strip()
                                if not texto_msg_raw:
                                    state.upload_status["phase"] = "lendo mensagem (.txt)"
                                    state.upload_status["current_file"] = f"{tag_aula} • {finfo['rel_path']}"
                                    state.emit("status", state.upload_status, force=True)
                                    texto_msg_raw = await gdrive.ler_texto_arquivo(
                                        dl_session, finfo, cancel_event=cancel_event
                                    )
                                if not texto_msg_raw:
                                    state.upload_status["skipped"] += 1
                                    continue

                                msg_txt_html, _ = _montar_msg_e_legenda_personalizada(
                                    texto_msg_raw,
                                    nome_limpo_exib,
                                    caption_mode="separate_before",
                                    include_filename=include_filename,
                                    footer=custom_footer,
                                    block_format=custom_block_format,
                                )
                                msg_env = await _enviar_texto_longo(
                                    user_client,
                                    chat_obj.id,
                                    msg_txt_html,
                                    cancel_event,
                                    f"mensagem {finfo['name']}",
                                    reply_to=reply_topico,
                                )
                                state.upload_status["done"] += 1
                                state.upload_status["file_pct"] = 100.0
                                state.emit("status", state.upload_status)
                                if db and msg_env:
                                    db.registrar_upload(
                                        target_id,
                                        db_key,
                                        len(texto_msg_raw.encode("utf-8")),
                                        msg_env.id,
                                        reply_topico,
                                        nome_topico_alvo,
                                        sec_nome,
                                        tag_aula,
                                        seq_global,
                                    )
                                state.log(f"[Drive → Mensagem] Enviada: {finfo['name']}", "ok")
                            except asyncio.CancelledError:
                                raise
                            except Exception as e_txt:
                                state.upload_status["failed"] += 1
                                state.log(f"Erro ao enviar mensagem '{finfo['name']}': {e_txt}", "error")
                            if state.ghost:
                                await state.ghost.forcar_offline()
                            await antiban.aguardar()
                            continue

                        if finfo["size"] and finfo["size"] > max_conta_bytes:
                            state.upload_status["failed"] += 1
                            state.log(
                                f"Ignorado (> limite da conta): {finfo['name']} ({formatar_tamanho(finfo['size'])})",
                                "warn",
                            )
                            continue

                        if keep_local_copy:
                            rel_parts = [
                                _sanitizar_nome_arquivo(p)
                                for p in finfo["rel_path"].split("/")
                                if p
                            ]
                            arq_local = base_dl_dir.joinpath(*rel_parts)
                        else:
                            arq_local = base_dl_dir / f"{finfo['id'][:10]}_{_sanitizar_nome_arquivo(finfo['name'])}"

                        # 1) Baixa do Google Drive em streaming
                        state.upload_status["phase"] = "baixando do Drive"
                        state.upload_status["current_file"] = f"{tag_aula} • {finfo['rel_path']}"
                        state.upload_status["file_pct"] = 0.0
                        state.upload_status["speed_mb"] = 0.0
                        state.emit("status", state.upload_status, force=True)

                        def _dl_cb(cur, tot, pct, mb_s, _lbl=f"{tag_aula} • {finfo['rel_path']}"):
                            state.upload_status["phase"] = "baixando do Drive"
                            state.upload_status["current_file"] = _lbl
                            state.upload_status["file_pct"] = round(pct, 1)
                            state.upload_status["speed_mb"] = round(mb_s, 2)
                            state.emit("status", state.upload_status)

                        try:
                            if not (
                                keep_local_copy
                                and arq_local.is_file()
                                and (not finfo["size"] or arq_local.stat().st_size == finfo["size"])
                            ):
                                await gdrive.baixar_arquivo(
                                    dl_session,
                                    finfo,
                                    arq_local,
                                    progress_cb=_dl_cb,
                                    cancel_event=cancel_event,
                                )

                            tam = arq_local.stat().st_size
                            if tam == 0:
                                raise RuntimeError("Arquivo baixado com 0 bytes.")
                            if tam > max_conta_bytes:
                                raise RuntimeError(
                                    f"Arquivo excede o limite da conta Telegram ({formatar_tamanho(tam)})."
                                )

                            worker = pool_workers.escolher_worker(tam, limite_bot_bytes)
                            ext = arq_local.suffix.lower()
                            cat = _categoria_ext(ext)
                            dur_txt = ""
                            res_txt = ""
                            if cat == "video":
                                vmeta = await asyncio.to_thread(inspecionar_video, arq_local)
                                dur_txt = formatar_duracao(vmeta["duration"])
                                res_txt = f"{vmeta['height']}p" if vmeta["height"] else ""
                                tpl = preset.get("video_template", "{icon} **{nome}**")
                                icon = preset.get("video_icon", "🎬")
                                bfmt = preset.get("video_block_format", "none")
                            elif cat == "pdf":
                                tpl = preset.get("pdf_template", "{icon} **{nome}**")
                                icon = preset.get("pdf_icon", "📄")
                                bfmt = preset.get("pdf_block_format", "none")
                            else:
                                tpl = preset.get("outros_template", "{icon} **{nome}**")
                                icon = preset.get("outros_icon", "📎")
                                bfmt = preset.get("outros_block_format", "none")

                            # Verifica se existe .txt homônimo na mesma pasta para mesclar na legenda/mensagem
                            companion_txt = ""
                            comp_info = txt_companions.get(nome_limpo_exib.strip().lower())
                            if comp_info and not str(item_ov.get("text") or "").strip():
                                try:
                                    comp_ov = custom_items.get(comp_info["id"]) or {}
                                    companion_txt = str(comp_ov.get("text") or "").strip() or await gdrive.ler_texto_arquivo(
                                        dl_session, comp_info, cancel_event=cancel_event
                                    )
                                except Exception:
                                    companion_txt = ""

                            vars_plain = {
                                "tag": tag_aula,
                                "icon": icon,
                                "nome": nome_limpo_exib,
                                "arquivo": finfo["name"],
                                "pasta": subpasta_imediata,
                                "subpasta": subpasta_imediata,
                                "subpasta_imediata": subpasta_imediata,
                                "caminho_pasta": sec_nome,
                                "tag_subpasta": tag_subpasta,
                                "topico": nome_topico_alvo,
                                "indice": idx_local,
                                "total": len(arqs),
                                "tamanho": formatar_tamanho(tam),
                                "duracao": dur_txt,
                                "resolucao": res_txt,
                            }

                            edited_txt = str(item_ov.get("text") or "").strip()
                            msg_separada_html = ""
                            if edited_txt or custom_template or companion_txt or item_mode != "caption" or custom_footer:
                                base_txt = (
                                    _render_placeholders_texto(edited_txt, vars_plain)
                                    if edited_txt
                                    else (
                                        _render_placeholders_texto(custom_template, vars_plain)
                                        if custom_template
                                        else _render_placeholders_texto(tpl, vars_plain)
                                    )
                                )
                                if companion_txt:
                                    base_txt = f"{base_txt}\n\n{companion_txt}" if base_txt else companion_txt
                                if enable_tables and "{tag}" not in (edited_txt or custom_template or tpl) and tag_aula not in base_txt:
                                    base_txt = f"{tag_aula}\n{base_txt}" if base_txt else tag_aula
                                msg_separada_html, caption_html = _montar_msg_e_legenda_personalizada(
                                    base_txt,
                                    nome_limpo_exib,
                                    caption_mode=item_mode,
                                    include_filename=include_filename,
                                    footer=custom_footer,
                                    block_format=custom_block_format if custom_block_format != "none" else bfmt,
                                )
                            else:
                                corpo_html = _render_template_html(
                                    tpl,
                                    {
                                        "tag": tag_aula,
                                        "icon": icon,
                                        "nome": _html.escape(nome_limpo_exib),
                                        "arquivo": _html.escape(finfo["name"]),
                                        "pasta": _html.escape(sec_nome),
                                        "subpasta": _html.escape(sec_nome),
                                        "topico": _html.escape(nome_topico_alvo),
                                        "indice": idx_local,
                                        "total": len(arqs),
                                        "tamanho": formatar_tamanho(tam),
                                        "duracao": dur_txt,
                                        "resolucao": res_txt,
                                    },
                                    bfmt,
                                )
                                if enable_tables and "{tag}" not in tpl:
                                    if tag_blockquote:
                                        caption_html = (
                                            f"<blockquote>{tag_aula}</blockquote>\n"
                                            f"<blockquote>{corpo_html}</blockquote>"
                                        )
                                    else:
                                        caption_html = f"{tag_aula}\n{corpo_html}"
                                else:
                                    caption_html = corpo_html

                            # 2) Envia mensagem separada antes do arquivo (quando escolhido pelo usuário)
                            if msg_separada_html:
                                await _enviar_texto_longo(
                                    user_client,
                                    chat_obj.id,
                                    msg_separada_html,
                                    cancel_event,
                                    f"mensagem {finfo['name']}",
                                    reply_to=reply_topico,
                                )

                            # 3) Envia o arquivo (.mp4 / PDF / outro) para o Telegram
                            state.upload_status["phase"] = f"enviando ({worker['nome']})"
                            state.upload_status["current_file"] = f"{tag_aula} • {finfo['rel_path']}"
                            state.upload_status["file_pct"] = 0.0
                            state.emit("status", state.upload_status, force=True)

                            msg_env = await _upload_unico_arquivo(
                                worker,
                                user_client,
                                chat_obj.id,
                                arq_local,
                                caption_html,
                                reply_topico,
                                thumb_cfg,
                                cancel_event,
                            )
                            state.upload_status["done"] += 1
                            state.upload_status["file_pct"] = 100.0
                            state.emit("status", state.upload_status)

                            if db and msg_env:
                                db.registrar_upload(
                                    target_id,
                                    db_key,
                                    tam,
                                    msg_env.id,
                                    reply_topico,
                                    nome_topico_alvo,
                                    sec_nome,
                                    tag_aula,
                                    seq_global,
                                )
                            state.log(
                                f"[Drive → {worker['nome']}] Enviado: {finfo['name']} ({formatar_tamanho(tam)})",
                                "ok",
                            )
                        except asyncio.CancelledError:
                            raise
                        except Exception as e_item:
                            state.upload_status["failed"] += 1
                            logging.exception(f"Falha Drive → Telegram em {finfo['rel_path']}")
                            state.log(f"Erro em '{finfo['name']}': {e_item}", "error")
                        finally:
                            if not keep_local_copy:
                                try:
                                    if arq_local.exists():
                                        arq_local.unlink()
                                except Exception:
                                    pass
                            gc.collect()

                        if state.ghost:
                            await state.ghost.forcar_offline()
                        await antiban.aguardar()

                    if preset.get("usar_figurinha_invisivel") and preset.get(
                        "figurinha_posicao"
                    ) in ("depois", "ambos"):
                        await _enviar_figurinha_invisivel(
                            user_client, chat_obj.id, preset, reply_topico, cancel_event
                        )
                    gc.collect()

        if enable_tables and tabela_geral_entradas and not cancel_event.is_set():
            linhas = []
            for idx_g, ent_g in enumerate(tabela_geral_entradas, start=1):
                link = _link_mensagem(chat_obj, ent_g["msg_id"])
                linhas.append(
                    f'<b>{idx_g:02d}.</b> <a href="{link}">{_html.escape(ent_g["titulo"])}</a> — '
                    f'<code>{ent_g["qtd"]} arq.</code> ({ent_g["tag_ini"]} → {ent_g["tag_fim"]})'
                )
            texto_geral = (
                "📚 <b>TABELA GERAL — ÍNDICE GOOGLE DRIVE</b>\n\n<blockquote>"
                + "\n".join(linhas)
                + "</blockquote>"
            )
            tkw_g = _filtrar_kwargs_assinatura(
                user_client.send_message,
                _thread_kwargs(user_client.send_message, 1 if eh_forum else None),
            )
            msg_geral = await _executar_com_floodwait(
                lambda: user_client.send_message(
                    chat_obj.id,
                    texto_geral[:4000],
                    parse_mode=enums.ParseMode.HTML,
                    **tkw_g,
                ),
                cancel_event,
                "Tabela Geral (Google Drive)",
            )
            if pin_general_table and msg_geral:
                try:
                    await user_client.pin_chat_message(
                        chat_obj.id, msg_geral.id, disable_notification=True
                    )
                except Exception:
                    pass

        state.log(
            f"Transferência do Google Drive finalizada! Enviados: {state.upload_status['done']} | "
            f"Pulados: {state.upload_status['skipped']} | Falhas: {state.upload_status['failed']}",
            "ok",
        )
    except asyncio.CancelledError:
        state.log("Transferência do Google Drive cancelada com segurança.", "warn")
        if _from_queue:
            raise
    except Exception as e:
        logging.exception("Erro em executar_tarefa_gdrive")
        state.log(f"Erro no Google Drive: {e}", "error")
        if _from_queue:
            raise
    finally:
        if db:
            db.close()
        for _, b_client in bots_conectados:
            try:
                await asyncio.wait_for(b_client.stop(), timeout=2.0)
            except Exception:
                pass
        if state.ghost:
            try:
                await state.ghost.forcar_offline()
            except Exception:
                pass
        if not bool(params.get("keep_local_copy", False)) and not bool(params.get("only_download", False)):
            try:
                shutil.rmtree(GDRIVE_DL_DIR, ignore_errors=True)
            except Exception:
                pass
        gc.collect()
        if (not _from_queue) and run_id == state.active_run_id:
            state.upload_status["running"] = False
            state.upload_status["speed_mb"] = 0.0
            state.upload_status["phase"] = (
                "cancelado" if cancel_event.is_set() else "concluido"
            )
            state.emit("status", state.upload_status, force=True)
            state.upload_task = None


async def executar_fila_gdrive(run_id: int):
    """Processa todos os itens pendentes da fila do Google Drive em sequência."""
    cancel_event = state.cancel_event
    state.gdrive_queue_running = True
    state.emit("gdrive_queue", _resumo_fila_gdrive(), force=True)
    concluidos = 0
    erros = 0
    try:
        while not cancel_event.is_set():
            prox = next((it for it in state.gdrive_queue if it["status"] == "pending"), None)
            if not prox:
                break
            prox["status"] = "running"
            prox["error"] = ""
            state.emit("gdrive_queue", _resumo_fila_gdrive(), force=True)
            state.log(f"▶ Fila Google Drive — iniciando: {prox['label']}", "info")
            try:
                await executar_tarefa_gdrive(prox["params"], run_id, _from_queue=True)
                prox["status"] = "done"
                concluidos += 1
                state.log(f"✔ Fila Google Drive — concluído: {prox['label']}", "ok")
            except asyncio.CancelledError:
                prox["status"] = "cancelled"
                state.emit("gdrive_queue", _resumo_fila_gdrive(), force=True)
                raise
            except Exception as e_item:
                prox["status"] = "error"
                prox["error"] = str(e_item)
                erros += 1
                state.log(f"✖ Fila Google Drive — falha em '{prox['label']}': {e_item}", "error")
            state.emit("gdrive_queue", _resumo_fila_gdrive(), force=True)

        state.log(
            f"Fila do Google Drive finalizada! Concluídos: {concluidos} | Erros: {erros}",
            "ok" if erros == 0 else "warn",
        )
    except asyncio.CancelledError:
        state.log("Fila do Google Drive interrompida com segurança.", "warn")
    finally:
        state.gdrive_queue_running = False
        state.emit("gdrive_queue", _resumo_fila_gdrive(), force=True)
        if run_id == state.active_run_id:
            state.upload_status["running"] = False
            state.upload_status["speed_mb"] = 0.0
            state.upload_status["phase"] = (
                "cancelado" if cancel_event.is_set() else "concluido"
            )
            state.emit("status", state.upload_status, force=True)
            state.upload_task = None


# ======================== ROTAS HTTP & WEBSOCKET ========================


def exigir_auth(handler):
    async def wrapper(request: web.Request):
        tok = request.headers.get("X-Auth-Token", "")
        if not tok or tok not in state.tokens:
            return web.json_response(
                {"error": "Sessão bloqueada. Faça login novamente."}, status=401
            )
        return await handler(request)

    return wrapper


GDRIVE_LAUNCHER_SNIPPET = """
<script>
(function(){
  try {
    const _origFetch = window.fetch.bind(window);
    window.fetch = async function(input, init) {
      try {
        const hdrs = init && init.headers;
        let tok = "";
        if (hdrs instanceof Headers) tok = hdrs.get("X-Auth-Token") || "";
        else if (hdrs && typeof hdrs === "object") tok = hdrs["X-Auth-Token"] || hdrs["x-auth-token"] || "";
        if (tok) sessionStorage.setItem("tg_auth_token_bridge", tok);
      } catch(e) {}
      const resp = await _origFetch(input, init);
      try {
        const url = typeof input === "string" ? input : (input && input.url) || "";
        if (url.includes("/api/auth/unlock") && resp.ok) {
          resp.clone().json().then(d => {
            if (d && d.token) sessionStorage.setItem("tg_auth_token_bridge", d.token);
          }).catch(()=>{});
        }
      } catch(e) {}
      return resp;
    };
    const btn = document.createElement("a");
    btn.href = "/gdrive";
    btn.id = "tg-gdrive-float-btn";
    btn.className = "btn btn-accent";
    btn.innerHTML = "&#9729;&#65039; Google Drive &amp; Editor";
    btn.title = "Google Drive → Telegram e Editor de Mensagens/Legendas antes de encaminhar";
    Object.assign(btn.style, {
      position: "fixed",
      right: "18px",
      bottom: "18px",
      zIndex: "9999",
      borderRadius: "999px",
      padding: "10px 16px",
      textDecoration: "none",
      boxShadow: "0 8px 24px rgba(0,0,0,0.35)"
    });
    document.body.appendChild(btn);
  } catch(e) {}
})();
</script>
"""


async def handle_index(request: web.Request):
    idx_path = STATIC_DIR / "index.html"
    if not idx_path.is_file():
        raise web.HTTPFound("/gdrive")
    try:
        html_txt = idx_path.read_text(encoding="utf-8")
        if "tabGDrive" not in html_txt and "tg-gdrive-float-btn" not in html_txt:
            if "</body>" in html_txt:
                html_txt = html_txt.replace("</body>", GDRIVE_LAUNCHER_SNIPPET + "\n</body>", 1)
            else:
                html_txt += GDRIVE_LAUNCHER_SNIPPET
        return web.Response(
            text=html_txt,
            content_type="text/html",
            charset="utf-8",
            headers={"Cache-Control": "no-store"},
        )
    except Exception:
        return web.FileResponse(idx_path, headers={"Cache-Control": "no-store"})


async def handle_css(request: web.Request):
    return web.FileResponse(STATIC_DIR / "style.css", headers={"Cache-Control": "no-store"})


async def handle_auth_status(request: web.Request):
    tok = request.headers.get("X-Auth-Token", "")
    unlocked = bool(tok and tok in state.tokens)
    authorized = False
    account = state.account_info

    if state.cfg.get("api_id") and state.cfg.get("api_hash"):
        try:
            account = await state.atualizar_diagnostico_conta()
            authorized = True
        except Exception:
            authorized = False

    return web.json_response(
        {
            "authorized": authorized,
            "unlocked": unlocked,
            "api_id": state.cfg.get("api_id", ""),
            "session_name": state.cfg.get("session_name", "conta_principal"),
            "ghost_mode": bool(state.cfg.get("ghost_mode", True)),
            "use_progress_db": bool(state.cfg.get("use_progress_db", True)),
            "enable_tables": bool(state.cfg.get("enable_tables", True)),
            "enable_topics": bool(state.cfg.get("enable_topics", True)),
            "tag_style": state.cfg.get("tag_style", "letras000"),
            "tag_prefix": state.cfg.get("tag_prefix", "AA"),
            "pin_general_table": bool(state.cfg.get("pin_general_table", True)),
            "tag_blockquote": bool(state.cfg.get("tag_blockquote", True)),
            "encoder": state.encoder,
            "account": account,
        }
    )


async def handle_send_code(request: web.Request):
    body = await request.json()
    api_id = str(body.get("api_id") or "").strip()
    api_hash = str(body.get("api_hash") or "").strip()
    session_name = re.sub(
        r"[^a-zA-Z0-9_-]", "_", str(body.get("session_name") or "conta_principal")
    )
    phone = str(body.get("phone") or "").strip()

    if not api_id or not api_hash or not phone:
        return web.json_response(
            {"error": "Preencha API ID, API Hash e Telefone."}, status=400
        )

    state.cfg["api_id"] = int(api_id)
    state.cfg["api_hash"] = api_hash
    state.cfg["session_name"] = session_name
    salvar_config(state.cfg)

    if state.pending_auth_client:
        try:
            await state.pending_auth_client.disconnect()
        except Exception:
            pass
        state.pending_auth_client = None

    if state.user_client:
        try:
            await state.user_client.stop()
        except Exception:
            pass
        state.user_client = None

    client = _build_pyro_client(
        session_name=session_name,
        api_id=int(api_id),
        api_hash=api_hash,
    )
    await client.connect()

    try:
        await client.get_me()
        state.user_client = client
        await state.atualizar_diagnostico_conta()
        return web.json_response({"already_authorized": True})
    except Exception:
        pass

    sent = await client.send_code(phone)
    state.pending_auth_client = client
    state.pending_phone = phone
    state.pending_phone_code_hash = sent.phone_code_hash
    return web.json_response({"already_authorized": False})


async def handle_verify_code(request: web.Request):
    body = await request.json()
    code = str(body.get("code") or "").strip()
    client = state.pending_auth_client
    if not client:
        return web.json_response({"error": "Envie o código primeiro."}, status=400)

    try:
        await client.sign_in(state.pending_phone, state.pending_phone_code_hash, code)
        state.user_client = client
        state.pending_auth_client = None
        await state.atualizar_diagnostico_conta()
        return web.json_response({"need_password": False})
    except SessionPasswordNeeded:
        return web.json_response({"need_password": True})
    except Exception as e:
        return web.json_response({"error": str(e)}, status=400)


async def handle_verify_password(request: web.Request):
    body = await request.json()
    pwd = str(body.get("password") or "")
    client = state.pending_auth_client
    if not client:
        return web.json_response({"error": "Fluxo de login não iniciado."}, status=400)

    try:
        await client.check_password(pwd)
        state.user_client = client
        state.pending_auth_client = None
        await state.atualizar_diagnostico_conta()
        return web.json_response({"ok": True})
    except PasswordHashInvalid:
        return web.json_response({"error": "Senha 2FA incorreta."}, status=400)
    except Exception as e:
        return web.json_response({"error": str(e)}, status=400)


async def handle_unlock(request: web.Request):
    body = await request.json()
    sym = str(body.get("symbol") or "").strip().lower()
    if sym not in {"x", "✕", "×", "✖"}:
        return web.json_response(
            {"error": "Confirme o símbolo ✕ (ou digite x) para entrar."}, status=403
        )

    try:
        await state.atualizar_diagnostico_conta()
    except Exception as e:
        return web.json_response(
            {"error": f"Conta Telegram não autenticada: {e}"}, status=400
        )

    tok = secrets.token_hex(24)
    state.tokens.add(tok)
    return web.json_response({"token": tok})


async def handle_logout(request: web.Request):
    tok = request.headers.get("X-Auth-Token", "")
    state.tokens.discard(tok)
    return web.json_response({"ok": True})


@exigir_auth
async def handle_ghost(request: web.Request):
    body = await request.json()
    enabled = bool(body.get("ghost_mode", True))
    state.cfg["ghost_mode"] = enabled
    salvar_config(state.cfg)
    if state.ghost:
        state.ghost.enabled = enabled
        if enabled:
            await state.ghost.forcar_offline()
    return web.json_response({"ghost_mode": enabled})


@exigir_auth
async def handle_progress_stats(request: web.Request):
    db = ProgressDB(DB_FILE)
    try:
        return web.json_response(db.stats())
    finally:
        db.close()


@exigir_auth
async def handle_progress_clear(request: web.Request):
    db = ProgressDB(DB_FILE)
    try:
        db.limpar()
        return web.json_response({"ok": True})
    finally:
        db.close()


@exigir_auth
async def handle_presets_get(request: web.Request):
    return web.json_response(
        {
            "presets": state.cfg.get("presets", []),
            "active_preset_id": state.cfg.get("active_preset_id", ""),
        }
    )


@exigir_auth
async def handle_presets_save(request: web.Request):
    body = await request.json()
    pid = str(body.get("id") or "").strip() or f"preset_{secrets.token_hex(4)}"
    body["id"] = pid
    presets = state.cfg.get("presets", [])
    for idx, p in enumerate(presets):
        if p["id"] == pid:
            presets[idx] = body
            break
    else:
        presets.append(body)
    state.cfg["presets"] = presets
    state.cfg["active_preset_id"] = pid
    salvar_config(state.cfg)
    return web.json_response({"presets": presets, "active_preset_id": pid})


@exigir_auth
async def handle_presets_select(request: web.Request):
    body = await request.json()
    state.cfg["active_preset_id"] = str(body.get("id") or "")
    salvar_config(state.cfg)
    return web.json_response({"ok": True})


@exigir_auth
async def handle_presets_delete(request: web.Request):
    pid = request.match_info["pid"]
    presets = [p for p in state.cfg.get("presets", []) if p["id"] != pid]
    if not presets:
        return web.json_response(
            {"error": "Mantenha pelo menos um padrão cadastrado."}, status=400
        )
    state.cfg["presets"] = presets
    if state.cfg.get("active_preset_id") == pid:
        state.cfg["active_preset_id"] = presets[0]["id"]
    salvar_config(state.cfg)
    return web.json_response(
        {"presets": presets, "active_preset_id": state.cfg["active_preset_id"]}
    )


@exigir_auth
async def handle_bots_get(request: web.Request):
    return web.json_response({"bots": state.cfg.get("bots", [])})


@exigir_auth
async def handle_bots_add(request: web.Request):
    body = await request.json()
    nome = str(body.get("nome") or "").strip()
    token = str(body.get("token") or "").strip()
    if not nome or not token:
        return web.json_response({"error": "Informe apelido e token do bot."}, status=400)
    bots = state.cfg.get("bots", [])
    bots.append(
        {
            "nome": nome,
            "token": token,
            "username": str(body.get("username") or "").strip(),
            "ativo": True,
        }
    )
    state.cfg["bots"] = bots
    salvar_config(state.cfg)
    return web.json_response({"bots": bots})


@exigir_auth
async def handle_bots_update(request: web.Request):
    idx = int(request.match_info["idx"])
    body = await request.json()
    bots = state.cfg.get("bots", [])
    if idx < 0 or idx >= len(bots):
        return web.json_response({"error": "Bot não encontrado."}, status=404)
    for k in ("nome", "token", "username", "ativo"):
        if k in body:
            bots[idx][k] = body[k]
    salvar_config(state.cfg)
    return web.json_response({"bots": bots})


@exigir_auth
async def handle_bots_delete(request: web.Request):
    idx = int(request.match_info["idx"])
    bots = state.cfg.get("bots", [])
    if idx < 0 or idx >= len(bots):
        return web.json_response({"error": "Bot não encontrado."}, status=404)
    bots.pop(idx)
    salvar_config(state.cfg)
    return web.json_response({"bots": bots})


@exigir_auth
async def handle_dialogs(request: web.Request):
    try:
        client = await state.garantir_user_client()
        dialogs = []
        async for d in client.get_dialogs(limit=120):
            chat = d.chat
            ctype = getattr(chat, "type", None)
            if ctype in CHANNEL_LIKE_TYPES:
                tipo = (
                    "Fórum"
                    if getattr(chat, "is_forum", False)
                    else ("Grupo" if ctype == enums.ChatType.SUPERGROUP else "Canal")
                )
            elif ctype == enums.ChatType.GROUP:
                tipo = "Grupo"
            else:
                continue
            dialogs.append(
                {
                    "id": int(chat.id),
                    "name": getattr(chat, "title", None) or str(chat.id),
                    "type": tipo,
                }
            )
        if state.ghost:
            await state.ghost.forcar_offline()
        return web.json_response({"dialogs": dialogs})
    except Exception as e:
        logging.exception("Erro ao listar diálogos no Pyrogram")
        return web.json_response({"error": str(e)}, status=400)


@exigir_auth
async def handle_scan_local(request: web.Request):
    body = await request.json()
    raiz = Path(str(body.get("root_path") or "").strip().strip('"')).resolve()
    modo = body.get("org_mode", "subpastas")
    pair_materials = bool(body.get("pair_materials", True))
    try:
        plano = escanear_por_topicos(raiz, modo, pair_materials=pair_materials)
    except Exception as e:
        return web.json_response({"error": str(e)}, status=400)

    grupos = []
    total_arquivos = 0
    total_mini = 0
    total_bytes = 0
    for nome_topico, secoes in plano:
        qtd_top = 0
        bytes_top = 0
        total_mini += len(secoes)
        for _, arqs in secoes:
            qtd_top += len(arqs)
            bytes_top += sum(a.stat().st_size for a in arqs)
        total_arquivos += qtd_top
        total_bytes += bytes_top
        grupos.append(
            {
                "pasta": nome_topico or (raiz.name or "Geral"),
                "qtd": qtd_top,
                "tamanho": formatar_tamanho(bytes_top),
                "secoes": [{"nome": sn, "qtd": len(arqs)} for sn, arqs in secoes],
            }
        )

    return web.json_response(
        {
            "total_arquivos": total_arquivos,
            "total_grupos": len(grupos),
            "total_mini_tabelas": total_mini,
            "tamanho_total": formatar_tamanho(total_bytes),
            "grupos": grupos,
        }
    )


@exigir_auth
async def handle_check_remote(request: web.Request):
    body = await request.json()
    try:
        dest_raw = str(body.get("dest_id") or "").strip()
        if not dest_raw:
            return web.json_response(
                {"error": "Selecione um canal ou grupo de destino antes de escanear."},
                status=400,
            )
        dest_id = int(dest_raw)
        client = await state.garantir_user_client()
        raiz = Path(str(body.get("root_path") or "").strip().strip('"')).resolve()
        modo = body.get("org_mode", "subpastas")
        pair_materials = bool(body.get("pair_materials", True))
        state.log("Iniciando scanner do destino no Telegram...", "info")
        res = await escanear_arquivos_no_destino(
            client, dest_id, raiz, modo, max_messages=None, pair_materials=pair_materials
        )
        state.log(
            f"Scanner concluído ({res['scanned_messages']} msgs, {res['topics_detected']} tópico(s)): "
            f"{res['existing_count']} de {res['total_local']} arquivo(s) já estão em '{res['dest_name']}' "
            f"({res['new_count']} novos).",
            "ok",
        )
        return web.json_response(res)
    except Exception as e:
        logging.exception("Erro no scanner remoto")
        state.log(f"Erro no scanner do destino: {e}", "error")
        return web.json_response({"error": str(e)}, status=400)


@exigir_auth
async def handle_upload_start(request: web.Request):
    if state.upload_task and not state.upload_task.done():
        return web.json_response(
            {"error": "Já existe uma tarefa em andamento."}, status=409
        )
    params = await request.json()
    state.cancel_event.clear()
    state.active_run_id += 1
    run_id = state.active_run_id
    state.upload_task = asyncio.create_task(executar_tarefa_upload(params, run_id))
    return web.json_response({"started": True, "run_id": run_id})


@exigir_auth
async def handle_upload_stop(request: web.Request):
    task = state.upload_task
    state.cancel_event.set()
    state.active_run_id += 1

    if task and not task.done():
        task.cancel()
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=2.5)
        except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
            pass

    state.upload_task = None
    state.upload_status = criar_status_limpo("cancelado")
    state.emit("status", state.upload_status, force=True)
    return web.json_response({"stopped": True})


@exigir_auth
async def handle_organize_topics(request: web.Request):
    try:
        src_id = int(request.query.get("source_id", "0"))
        client = await state.garantir_user_client()
        chat = await client.get_chat(src_id)
        eh_forum, topics = await _listar_topicos_seguro(client, chat)
        return web.json_response({"is_forum": eh_forum, "topics": topics})
    except Exception as e:
        return web.json_response({"error": str(e)}, status=400)


@exigir_auth
async def handle_organize_modules(request: web.Request):
    try:
        src_id = int(request.query.get("source_id", "0"))
        topic_raw = request.query.get("topic_id")
        topic_id = (
            int(topic_raw)
            if (
                topic_raw
                and str(topic_raw).strip().lower() not in {"", "all", "none", "null"}
            )
            else None
        )
        client = await state.garantir_user_client()
        _, modulos, ignorados = await coletar_modulos_origem(
            client, src_id, topic_id=topic_id, only_pdf_mp4=True
        )
        resumo = [
            {
                "key": m["key"],
                "title": m["title"],
                "count": m["count"],
                "sampleLessons": m["sampleLessons"],
            }
            for m in modulos
        ]
        return web.json_response({"modules": resumo, "ignored_non_pdf_mp4": ignorados})
    except Exception as e:
        return web.json_response({"error": str(e)}, status=400)


@exigir_auth
async def handle_organize_upload_cover(request: web.Request):
    try:
        reader = await request.multipart()
        field = None
        while True:
            part = await reader.next()
            if part is None:
                break
            if part.name in ("file", "cover", "image"):
                field = part
                break
        if field is None:
            return web.json_response({"error": "Nenhuma imagem enviada."}, status=400)

        raw_name = Path(field.filename or "capa.jpg").name
        ext = Path(raw_name).suffix.lower()
        if ext not in IMAGE_EXTS:
            ext = ".jpg"

        raw_tmp = TEMP_DIR / f"org_cover_raw_{secrets.token_hex(4)}{ext}"
        total = 0
        max_raw = 15 * 1024 * 1024
        with open(raw_tmp, "wb") as fp:
            while True:
                chunk = await field.read_chunk(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_raw:
                    fp.close()
                    raw_tmp.unlink(missing_ok=True)
                    return web.json_response(
                        {"error": "Imagem muito grande (máximo 15 MB)."}, status=400
                    )
                fp.write(chunk)

        eh_quadrada = request.query.get("square", "0") in ("1", "true", "yes")
        dest_hd = TEMP_DIR / (
            f"org_pdf_sq_{secrets.token_hex(4)}.jpg"
            if eh_quadrada
            else f"org_cover_hd_{secrets.token_hex(4)}.jpg"
        )
        capa_ok = await asyncio.to_thread(
            preparar_imagem_capa_pdf_quadrada if eh_quadrada else preparar_imagem_capa_hd,
            raw_tmp,
            dest_hd,
        )
        raw_tmp.unlink(missing_ok=True)
        if not capa_ok:
            return web.json_response(
                {"error": "Arquivo inválido. Envie uma imagem JPG, PNG ou WEBP."},
                status=400,
            )

        w, h = 0, 0
        try:
            with Image.open(capa_ok) as im:
                w, h = im.size
        except Exception:
            pass

        size_kb = round(capa_ok.stat().st_size / 1024.0, 1)
        return web.json_response(
            {
                "ok": True,
                "path": str(capa_ok),
                "name": raw_name,
                "width": w,
                "height": h,
                "size_kb": size_kb,
            }
        )
    except Exception as e:
        return web.json_response({"error": str(e)}, status=400)


@exigir_auth
async def handle_organize_start(request: web.Request):
    if state.upload_task and not state.upload_task.done():
        return web.json_response(
            {"error": "Já existe uma tarefa em andamento."}, status=409
        )
    params = await request.json()
    topic_raw = str(params.get("topic_id") or "").strip()
    if topic_raw and topic_raw.lower() not in {"all", "none", "null"}:
        params["scope_mode"] = "topic"
        params["topic_id"] = int(topic_raw)
    state.cancel_event.clear()
    state.active_run_id += 1
    run_id = state.active_run_id
    state.upload_task = asyncio.create_task(executar_tarefa_organizar(params, run_id))
    return web.json_response({"started": True, "run_id": run_id})


# ======================== ROTAS GOOGLE DRIVE ========================


GDRIVE_PAGE_HTML = r"""<!DOCTYPE html>
<html lang="pt-BR" data-theme="dark" data-eco="false">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>✕ — Google Drive &amp; Editor | Telegram Uploader Pro</title>
  <link rel="stylesheet" href="/style.css" />
</head>
<body>

  <!-- ======================== CENA VETORIAL LEVE ======================== -->
  <div class="scene-layer" aria-hidden="true">
    <div class="ambient-orb"></div>
    <div class="ambient-orb-2"></div>

    <svg id="sceneSvg" class="scene-svg" viewBox="0 0 1440 900" preserveAspectRatio="xMidYMid slice">
      <path d="M0,760 Q360,690 760,745 T1440,720 L1440,900 L0,900 Z" fill="var(--ground-fill)" opacity="0.62" />

      <g id="treeGroup" opacity="0.9">
        <path
          d="M118,900 C138,760 155,660 198,555 C235,465 215,380 285,295 C330,240 410,210 510,185
             L495,212 C425,235 360,268 325,315 C285,370 296,445 278,525 C262,600 245,730 265,900 Z"
          fill="var(--tree-trunk)"
        />
        <path d="M210,500 C145,450 92,415 24,385 L34,365 C106,390 165,425 224,468 Z" fill="var(--tree-trunk)" />
        <path d="M262,380 C360,330 480,315 620,285 L616,304 C488,336 376,360 278,412 Z" fill="var(--tree-trunk-hi)" />
        <path d="M280,305 C265,220 220,165 155,115 L178,108 C242,155 288,215 304,295 Z" fill="var(--tree-trunk-hi)" />

        <g class="tree-canopy-sway">
          <ellipse cx="140" cy="195" rx="175" ry="95" fill="var(--foliage-1)" opacity="0.86" />
          <ellipse cx="330" cy="165" rx="200" ry="105" fill="var(--foliage-1)" opacity="0.84" />
          <ellipse cx="525" cy="215" rx="165" ry="82" fill="var(--foliage-1)" opacity="0.8" />
          <ellipse cx="85" cy="340" rx="140" ry="74" fill="var(--foliage-1)" opacity="0.84" />

          <ellipse cx="185" cy="175" rx="150" ry="78" fill="var(--foliage-2)" opacity="0.9" />
          <ellipse cx="370" cy="150" rx="168" ry="84" fill="var(--foliage-2)" opacity="0.9" />
          <ellipse cx="565" cy="250" rx="140" ry="68" fill="var(--foliage-2)" opacity="0.86" />
          <ellipse cx="115" cy="315" rx="115" ry="58" fill="var(--foliage-2)" opacity="0.88" />
        </g>

        <g class="tree-canopy-sway-2">
          <ellipse cx="220" cy="152" rx="110" ry="52" fill="var(--foliage-3)" opacity="0.82" />
          <ellipse cx="415" cy="135" rx="125" ry="56" fill="var(--foliage-3)" opacity="0.78" />
          <ellipse cx="595" cy="235" rx="95" ry="44" fill="var(--foliage-3)" opacity="0.75" />
          <ellipse cx="135" cy="296" rx="82" ry="38" fill="var(--foliage-3)" opacity="0.75" />
          <circle cx="485" cy="308" r="36" fill="var(--foliage-3)" opacity="0.7" />
          <circle cx="670" cy="276" r="42" fill="var(--foliage-2)" opacity="0.76" />
        </g>
      </g>

      <g id="tigerScene" opacity="0.92">
        <path d="M840,860 C855,792 925,758 1035,756 C1148,754 1235,786 1272,852 L1290,900 L820,900 Z" fill="var(--rock-1)" />
        <path d="M890,825 C940,782 1030,768 1135,778 C1195,784 1232,808 1254,845 L1185,848 C1095,826 985,824 890,825 Z" fill="var(--rock-2)" opacity="0.7" />

        <path class="tiger-tail" d="M1140,742 C1198,742 1238,712 1255,668 C1264,644 1284,644 1286,664 C1288,708 1236,766 1148,766 Z" fill="var(--tiger-body)" />
        <g class="tiger-tail" fill="var(--tiger-stripe)">
          <path d="M1202,732 L1214,748 L1204,752 L1192,736 Z" />
          <path d="M1236,704 L1250,715 L1242,724 L1228,712 Z" />
          <path d="M1260,670 L1278,676 L1274,686 L1256,680 Z" />
        </g>

        <g class="tiger-breathe">
          <path d="M952,758 C955,692 982,638 1026,612 C1065,589 1126,605 1152,656 C1172,695 1170,742 1150,762 L952,762 Z" fill="var(--tiger-body)" />
          <path d="M1072,610 C1118,612 1154,650 1164,705 C1168,728 1162,748 1148,762 L1090,762 C1106,725 1106,665 1072,610 Z" fill="var(--tiger-shade)" opacity="0.72" />
          <path d="M968,756 C968,695 985,656 1014,638 C1030,665 1032,712 1026,756 Z" fill="var(--tiger-belly)" opacity="0.92" />
          <path d="M944,764 C940,732 954,684 976,668 L1000,678 C986,706 984,740 992,766 Z" fill="var(--tiger-body)" />
          <path d="M1006,766 C1006,734 1018,690 1036,675 L1056,688 C1044,715 1044,744 1052,766 Z" fill="var(--tiger-shade)" />
          <ellipse cx="964" cy="766" rx="24" ry="11" fill="var(--tiger-belly)" />
          <ellipse cx="1028" cy="768" rx="23" ry="11" fill="var(--tiger-body)" />

          <path d="M978,616 C966,584 982,550 1016,544 C1050,538 1078,562 1074,598 C1070,628 1048,648 1016,648 C992,648 982,634 978,616 Z" fill="var(--tiger-body)" />
          <path d="M984,562 L976,530 L1004,548 Z" fill="var(--tiger-body)" />
          <path d="M986,554 L982,538 L996,548 Z" fill="var(--tiger-stripe)" />
          <path d="M1044,546 L1068,528 L1066,562 Z" fill="var(--tiger-body)" />
          <path d="M1050,548 L1062,538 L1062,554 Z" fill="var(--tiger-stripe)" />
          <path d="M968,612 C968,596 984,588 1004,592 C1022,596 1026,618 1012,630 C994,640 970,630 968,612 Z" fill="var(--tiger-belly)" />
          <polygon points="978,608 994,608 986,618" fill="var(--tiger-nose)" />

          <ellipse cx="998" cy="584" rx="7" ry="4.5" transform="rotate(-8 998 584)" fill="var(--tiger-eye)" />
          <ellipse cx="1032" cy="584" rx="7" ry="4.5" transform="rotate(8 1032 584)" fill="var(--tiger-eye)" />
          <circle cx="997" cy="584" r="2.2" fill="#0b0c10" />
          <circle cx="1031" cy="584" r="2.2" fill="#0b0c10" />

          <g fill="var(--tiger-stripe)" opacity="0.9">
            <path d="M1008,546 L1026,546 L1020,564 L1014,564 Z" />
            <path d="M994,554 L1006,560 L1002,568 L990,562 Z" />
            <path d="M1042,554 L1030,560 L1034,568 L1046,562 Z" />
            <path d="M1054,596 L1072,592 L1070,602 L1052,604 Z" />
            <path d="M1048,612 L1068,612 L1064,620 L1044,618 Z" />
            <path d="M1046,620 C1062,642 1068,668 1062,692 C1054,672 1046,648 1034,628 Z" />
            <path d="M1076,612 C1094,638 1102,672 1094,704 C1084,678 1076,646 1064,620 Z" />
            <path d="M1108,622 C1126,648 1134,684 1126,718 C1116,690 1108,656 1096,630 Z" />
            <path d="M1136,648 C1150,672 1156,704 1148,732 C1140,706 1132,680 1124,658 Z" />
            <path d="M956,702 L982,708 L978,718 L952,712 Z" />
            <path d="M950,726 L978,730 L976,740 L948,736 Z" />
          </g>
        </g>
      </g>
    </svg>
  </div>

  <canvas id="leafCanvas"></canvas>

  <!-- ======================== CONTEÚDO INTERATIVO ======================== -->
  <div class="app-root">
    <!-- PORTAL DE DESBLOQUEIO (SE ABRIR /gdrive DIRETO) -->
    <section id="gateView" class="gate-wrapper hidden">
      <div class="gate-card">
        <div class="gate-controls-bar">
          <button id="gateVersionBadge" class="version-pill" type="button" onclick="openUpdateModal()" title="Versão instalada e tutorial de atualização">
            <span class="version-dot"></span>
            <span class="version-label">v3.0.0</span>
          </button>
          <button id="gateEcoToggle" class="eco-pill" type="button" title="Alternar Modo Eco">
            <span class="eco-dot"></span>
            <span class="eco-label">Eco em 60s</span>
          </button>
          <button id="gateThemeToggle" class="theme-pill" type="button" title="Alternar tema de cor">
            <span class="theme-dot"></span>
            <span class="theme-label">Preto • Sakura</span>
          </button>
        </div>

        <button id="xSealBtn" class="x-emblem-btn" type="button" title="Confirmar critério ✕">✕</button>
        <h1 class="gate-title">Google Drive &amp; Editor</h1>
        <p class="gate-sub">Confirme o símbolo ✕ e escolha manter ou trocar a conta Telegram</p>

        <div class="field">
          <label class="field-label" for="gateSymbol">Critério de Entrada (digite x ou clique no ✕)</label>
          <input type="text" id="gateSymbol" value="✕" autocomplete="off" />
        </div>

        <div id="existingAccountBox" class="hidden">
          <div class="list-card selected">
            <div class="row" style="gap:10px;flex-wrap:nowrap;">
              <img id="gateAccAvatar" class="account-avatar-sm hidden" alt="Foto da conta" />
              <div>
                <strong id="gateAccName">Conta conectada</strong>
                <div style="font-size:12px;color:var(--text-muted)" id="gateAccMeta"></div>
              </div>
            </div>
            <button class="btn btn-sm" id="btnSwitchAccount" type="button">Trocar conta</button>
          </div>
        </div>

        <div id="registerAccountBox" class="hidden">
          <div class="row" style="justify-content:space-between;margin-bottom:8px;">
            <span style="font-family:var(--mono);font-size:11px;color:var(--text-muted);">CONECTAR / TROCAR CONTA TELEGRAM</span>
            <button class="btn btn-sm hidden" id="btnKeepAccount" type="button">← Manter conta atual</button>
          </div>
          <div class="grid-2">
            <div class="field">
              <label class="field-label">API ID</label>
              <input type="number" id="regApiId" placeholder="12345678" />
            </div>
            <div class="field">
              <label class="field-label">Sessão</label>
              <input type="text" id="regSession" value="conta_principal" />
            </div>
          </div>
          <div class="field">
            <label class="field-label">API Hash</label>
            <input type="password" id="regApiHash" placeholder="my.telegram.org" />
          </div>
          <div class="field">
            <label class="field-label">Telefone (com DDI)</label>
            <div class="row">
              <input type="text" id="regPhone" placeholder="+5584999999999" style="flex:1" />
              <button class="btn" id="btnSendCode" type="button">Enviar Código</button>
            </div>
          </div>
          <div id="stepCode" class="field hidden">
            <label class="field-label">Código do Telegram</label>
            <div class="row">
              <input type="text" id="regCode" placeholder="12345" style="flex:1" />
              <button class="btn btn-accent" id="btnVerifyCode" type="button">Validar</button>
            </div>
          </div>
          <div id="stepPassword" class="field hidden">
            <label class="field-label">Senha 2FA</label>
            <div class="row">
              <input type="password" id="regPassword" placeholder="Sua senha 2FA" style="flex:1" />
              <button class="btn btn-accent" id="btnVerifyPwd" type="button">Confirmar</button>
            </div>
          </div>
        </div>

        <button id="btnUnlock" class="btn btn-accent btn-full" type="button" style="margin-top:8px;">
          ✕ Entrar no Painel Google Drive
        </button>
        <a href="/?tab=local" class="btn btn-full" style="margin-top:8px;text-align:center;text-decoration:none;">
          💾 Ir para Armazenamento Local
        </a>
        <div id="gateMsg" class="status-msg"></div>
      </div>
    </section>

    <!-- PAINEL GOOGLE DRIVE + EDITOR -->
    <main id="appView" class="app-shell hidden">
      <header class="topbar">
        <div class="brand">
          <div id="topBrandIcon" class="brand-x">✕</div>
          <div>
            <div style="font-weight:700;letter-spacing:0.08em;">UPLOADER PRO • GOOGLE DRIVE</div>
            <div style="font-size:11.5px;color:var(--text-muted)" id="topAccountInfo">Carregando conta...</div>
            <div style="font-size:11px;color:var(--text-dim)" id="oauthUserSpan">Verificando conexão com o Drive...</div>
          </div>
        </div>

        <div class="row">
          <div class="source-switch" role="group" aria-label="Alternar origem de upload">
            <a href="/?tab=local" class="source-switch-btn" title="Ir para upload com armazenamento local">💾 Local</a>
            <button type="button" class="source-switch-btn active" onclick="switchMainTab('drive')" title="Interface Google Drive">☁️ Google Drive</button>
          </div>

          <span id="authModeBadge" class="badge accent">Drive: —</span>

          <button id="topVersionBadge" class="version-pill" type="button" onclick="openUpdateModal()" title="Versão do script e tutorial para atualizar">
            <span class="version-dot"></span>
            <span class="version-label">v3.0.0</span>
          </button>

          <button id="topEcoToggle" class="eco-pill" type="button" title="Alternar Modo Eco manualmente">
            <span class="eco-dot"></span>
            <span class="eco-label">Eco em 60s</span>
          </button>

          <button id="topThemeToggle" class="theme-pill" type="button">
            <span class="theme-dot"></span>
            <span class="theme-label">Preto • Sakura</span>
          </button>

          <button class="btn btn-sm" type="button" onclick="carregarTudo()">Atualizar</button>
          <button class="btn btn-sm" type="button" onclick="bloquearConta()">Trocar / Bloquear</button>
        </div>
      </header>

      <div id="updateBanner" class="update-banner hidden">
        <div class="update-banner-info">
          <div class="update-banner-icon">⬆</div>
          <div>
            <div class="update-banner-title" id="updateBannerTitle">Nova versão disponível!</div>
            <div class="update-banner-sub" id="updateBannerSub">Há uma atualização disponível para o seu script local.</div>
          </div>
        </div>
        <div class="update-banner-actions">
          <button class="btn btn-sm btn-accent" type="button" onclick="openUpdateModal()">Ver Tutorial de Atualização</button>
          <a id="updateBannerDownload" class="btn btn-sm hidden" href="#" target="_blank" rel="noopener noreferrer" style="text-decoration:none;">Baixar Nova Versão</a>
          <button class="btn btn-sm" type="button" onclick="dismissUpdateBanner()">Dispensar</button>
        </div>
      </div>

      <nav class="tabs">
        <button id="mainTabDrive" class="tab-btn active" type="button" onclick="switchMainTab('drive')">Google Drive → Telegram (com Editor)</button>
        <button id="mainTabOrg" class="tab-btn" type="button" onclick="switchMainTab('org')">Organizar Telegram (Mensagens &amp; Editor)</button>
      </nav>

      <!-- ============ ABA 1: GOOGLE DRIVE ============ -->
      <section id="panelDrive" class="tab-pane">
        <div class="glass-panel" style="margin-bottom:18px;">
          <div class="row" style="justify-content:space-between;margin-bottom:14px;padding-bottom:9px;border-bottom:1px solid var(--border);">
            <h2 class="section-title" style="border:none;margin:0;padding:0;">1. Raiz do Google Drive &amp; Conexão</h2>
            <div class="source-switch">
              <a href="/?tab=local" class="source-switch-btn">💾 Local</a>
              <button type="button" class="source-switch-btn active" onclick="switchMainTab('drive')">☁️ Google Drive</button>
            </div>
          </div>
          <div class="field">
            <label class="field-label" for="driveLink">Link da Pasta Raiz do Google Drive (ou ID)</label>
            <div class="row">
              <input type="text" id="driveLink" placeholder="https://drive.google.com/drive/folders/..." style="flex:1" />
              <button id="btnScan" class="btn btn-accent" type="button" onclick="escanearDrive()">Conectar &amp; Escanear Drive</button>
            </div>
          </div>

          <div id="scanSummary" class="gd-stats-row hidden"></div>

          <div class="option-box" style="margin-top:12px;">
            <details class="gd-details">
              <summary>Configurar acesso a pastas privadas (OAuth2) ou API Key</summary>
              <div class="vars-hint" style="margin-bottom:10px;">
                Pastas abertas (<em>"Qualquer pessoa com o link"</em>) funcionam direto sem credencial.
                Para <strong>pastas privadas, Compartilhados comigo, Drives Compartilhados ou pastas com +50 itens</strong>, conecte via OAuth2 ou informe uma API Key.
              </div>
              <div class="grid-2">
                <div>
                  <div class="field">
                    <label class="field-label">Colar conteúdo do credentials.json (opcional)</label>
                    <textarea id="credsJson" rows="3" placeholder='{"installed":{"client_id":"...","client_secret":"..."}}'></textarea>
                  </div>
                  <div class="grid-2">
                    <div class="field">
                      <label class="field-label">OAuth Client ID</label>
                      <input type="text" id="gdClientId" placeholder="xxxx.apps.googleusercontent.com" />
                    </div>
                    <div class="field">
                      <label class="field-label">OAuth Client Secret</label>
                      <input type="password" id="gdClientSecret" placeholder="GOCSPX-..." />
                    </div>
                  </div>
                </div>
                <div>
                  <div class="field">
                    <label class="field-label">API Key do Google Drive (opcional)</label>
                    <input type="password" id="gdApiKey" placeholder="AIzaSy..." />
                  </div>
                  <div class="field">
                    <label class="field-label">Redirect URI (Google Cloud)</label>
                    <input type="text" id="gdRedirectUri" readonly value="http://127.0.0.1:8080/api/gdrive/oauth/callback" />
                  </div>
                  <div class="row" style="margin-top:10px;">
                    <button class="btn btn-sm" type="button" onclick="salvarConfigDrive()">Salvar Credenciais</button>
                    <button class="btn btn-accent btn-sm" type="button" onclick="iniciarOAuthDrive()">Conectar Conta Google</button>
                    <button id="btnDisconnectOAuth" class="btn btn-danger btn-sm hidden" type="button" onclick="desconectarOAuthDrive()">Desconectar</button>
                  </div>
                </div>
              </div>
            </details>
          </div>
        </div>

        <div class="grid-2">
          <div class="glass-panel">
            <h2 class="section-title">2. O que Baixar &amp; Enviar do Drive</h2>

            <div class="field">
              <label class="field-label" for="gdScopeSelect">Escopo do Google Drive</label>
              <select id="gdScopeSelect" onchange="setScope(this.value)">
                <option value="all" selected>Todo o Google Drive (todas as subpastas + raiz)</option>
                <option value="subfolder">Uma Subpasta específica do Drive</option>
              </select>
            </div>

            <div id="subfolderBox" class="option-box hidden">
              <div class="field" style="margin-bottom:8px;">
                <label class="field-label" for="subfolderFilter">Filtrar subpastas escaneadas</label>
                <input type="text" id="subfolderFilter" placeholder="Digite parte do nome da subpasta..." oninput="renderSubfolders()" />
              </div>
              <div class="field" style="margin-bottom:0;">
                <label class="field-label" for="subfolderSelect">Subpasta selecionada</label>
                <select id="subfolderSelect" class="gd-subselect" size="6" onchange="onSubfolderChange()"></select>
              </div>
            </div>

            <div class="field">
              <label class="field-label" for="fileFilter">Tipos de Arquivo</label>
              <select id="fileFilter" onchange="renderDriveEditor()">
                <option value="all">Todos os arquivos</option>
                <option value="video_pdf">Apenas Vídeos e PDFs (+ textos .txt)</option>
                <option value="video">Apenas Vídeos (+ textos .txt)</option>
                <option value="pdf">Apenas PDFs (+ textos .txt)</option>
              </select>
            </div>

            <div class="option-box">
              <label class="switch-row">
                <div class="switch-meta">
                  <strong>Manter cópia local após enviar</strong>
                  <span>Por padrão apaga cada temporário após o envio (economiza disco e RAM)</span>
                </div>
                <span class="switch">
                  <input type="checkbox" id="keepLocalCopy" onchange="toggleLocalDir()" />
                  <span class="slider"></span>
                </span>
              </label>
              <label class="switch-row" style="margin-top:10px;">
                <div class="switch-meta">
                  <strong>Apenas baixar do Drive para o PC</strong>
                  <span>Baixa a raiz ou subpasta localmente sem enviar ao Telegram</span>
                </div>
                <span class="switch">
                  <input type="checkbox" id="onlyDownload" onchange="toggleLocalDir()" />
                  <span class="slider"></span>
                </span>
              </label>
              <div id="localDirBox" class="field hidden" style="margin-top:10px;margin-bottom:0;">
                <label class="field-label" for="localSaveDir">Pasta local de destino (opcional)</label>
                <input type="text" id="localSaveDir" placeholder="Vazio = ./downloads_gdrive/" />
              </div>
            </div>
          </div>

          <div class="glass-panel" id="destCard">
            <h2 class="section-title">3. Destino no Telegram</h2>

            <div class="grid-2">
              <div class="field">
                <label class="field-label" for="gdDestKindSelect">Tipo de Destino</label>
                <select id="gdDestKindSelect" onchange="setDestKind(this.value)">
                  <option value="forum" selected>Supergrupo com Tópicos (Fórum)</option>
                  <option value="channel">Canal</option>
                </select>
              </div>
              <div class="field">
                <label class="field-label" for="gdDestModeSelect">Ação de Destino</label>
                <select id="gdDestModeSelect" onchange="setDestMode(this.value)">
                  <option value="create" selected>Criar Novo Destino</option>
                  <option value="existing">Usar Grupo / Canal Existente</option>
                </select>
              </div>
            </div>

            <div id="createDestBox">
              <div class="grid-2">
                <div class="field">
                  <label class="field-label" for="newDestName">Nome do Novo Supergrupo / Canal</label>
                  <input type="text" id="newDestName" placeholder="Automático (nome da pasta do Drive)" />
                </div>
                <div class="field" id="forumLayoutBox">
                  <label class="field-label" for="forumLayout">Formato dos Tópicos</label>
                  <select id="forumLayout">
                    <option value="list" selected>Lista (Padrão Telegram)</option>
                    <option value="tabs">Abas</option>
                  </select>
                </div>
              </div>
            </div>

            <div id="existingDestBox" class="hidden">
              <div class="field">
                <label class="field-label" for="existingChatSelect">Supergrupo / Canal Existente</label>
                <div class="row">
                  <select id="existingChatSelect" onchange="onExistingChatChange()" style="flex:1"></select>
                  <button class="btn" type="button" onclick="carregarDialogs()">Atualizar</button>
                </div>
              </div>
            </div>

            <div id="topicConfigBox" class="option-box hidden">
              <div class="field">
                <label class="field-label" for="topicModeSelect">Tópico no Supergrupo</label>
                <select id="topicModeSelect" onchange="toggleTopicMode()">
                  <option value="create">Criar novo tópico com o nome da subpasta</option>
                  <option value="existing">Usar um tópico existente</option>
                </select>
              </div>
              <div id="newTopicNameBox" class="field" style="margin-bottom:0;">
                <label class="field-label" for="newTopicName">Nome do Novo Tópico (opcional)</label>
                <input type="text" id="newTopicName" placeholder="Automático (nome da subpasta)" />
              </div>
              <div id="existingTopicBox" class="field hidden" style="margin-bottom:0;">
                <label class="field-label" for="existingTopicSelect">Selecione o Tópico Existente</label>
                <select id="existingTopicSelect"></select>
              </div>
            </div>

            <h2 class="section-title" style="margin-top:16px;">Ritmo, Bots &amp; Preset</h2>
            <div class="grid-2">
              <div class="field">
                <label class="field-label" for="presetSelect">Padrão de Mensagens</label>
                <select id="presetSelect"></select>
              </div>
              <div class="field">
                <label class="field-label" for="speedProfile">Perfil Anti-Ban</label>
                <select id="speedProfile">
                  <option value="seguro">Seguro (Conservador)</option>
                  <option value="equilibrado" selected>Equilibrado</option>
                  <option value="turbo">Turbo (Rotação de Bots)</option>
                </select>
              </div>
            </div>

            <div class="option-box">
              <label class="switch-row">
                <div class="switch-meta">
                  <strong>Rotação de Bots MTProto</strong>
                  <span>Alterna bots ativos; arquivos &gt;2 GB vão pela conta principal</span>
                </div>
                <span class="switch">
                  <input type="checkbox" id="useBots" checked />
                  <span class="slider"></span>
                </span>
              </label>
              <label class="switch-row" style="margin-top:8px;">
                <div class="switch-meta">
                  <strong>Tags # + Mini Tabelas + Tabela Geral</strong>
                  <span>Cria índice com links das seções no destino</span>
                </div>
                <span class="switch">
                  <input type="checkbox" id="enableTables" checked />
                  <span class="slider"></span>
                </span>
              </label>
              <label class="switch-row" style="margin-top:8px;">
                <div class="switch-meta">
                  <strong>Retomada Automática (progresso.db)</strong>
                  <span>Pula arquivos já enviados antes mesmo de baixar novamente</span>
                </div>
                <span class="switch">
                  <input type="checkbox" id="useProgressDb" checked />
                  <span class="slider"></span>
                </span>
              </label>
            </div>
          </div>
        </div>

        <!-- TABELA GRANDE DE MAPEAMENTO: SÓ APARECE QUANDO DESTINO = EXISTENTE -->
        <div id="gdMappingPanel" class="glass-panel gd-map-panel hidden">
          <div class="row" style="justify-content:space-between;margin-bottom:10px;">
            <h2 class="section-title" style="border:none;margin:0;padding:0;">
              Tabela de Mapeamento — Origem (Subpastas do Drive) → Destino Existente (Tópico ou Canal)
            </h2>
            <span id="gdMapCountBadge" class="badge accent">0 selecionada(s)</span>
          </div>

          <div class="gd-map-toolbar">
            <input type="text" id="gdMapSearch" placeholder="Filtrar subpastas de origem na tabela..." oninput="renderMappingTable()" style="flex:1;min-width:220px;" />
            <div class="row" style="gap:6px;">
              <button class="btn btn-sm" type="button" onclick="toggleAllMappingRows()">Marcar / Desmarcar Todas</button>
              <button class="btn btn-sm" type="button" onclick="applyMainDestToAllMappings()">Aplicar Destino Principal a Todas</button>
              <button class="btn btn-sm" type="button" onclick="setAllMappingsCreateTopic()">1 Tópico Novo por Subpasta</button>
            </div>
          </div>

          <div class="gd-map-table-wrap">
            <table class="gd-map-table">
              <thead>
                <tr>
                  <th style="width:52px;text-align:center;">Enviar</th>
                  <th style="width:34%;">Subpasta de Origem (Google Drive)</th>
                  <th style="width:30%;">Destino Existente (Supergrupo ou Canal)</th>
                  <th style="width:36%;">Tópico de Destino / Modo de Envio</th>
                </tr>
              </thead>
              <tbody id="gdMapTableBody">
                <tr>
                  <td colspan="4" style="color:var(--text-muted);text-align:center;padding:22px;">
                    Escaneie o link da raiz do Google Drive acima para preencher a tabela de origens e destinos.
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>

        <div class="glass-panel" style="margin-top:18px;">
          <div class="row" style="justify-content:space-between;margin-bottom:10px;">
            <h2 class="section-title" style="border:none;margin:0;padding:0;">4. Mensagens, Legendas (.mp4 / Arquivos) &amp; Edição antes de Encaminhar</h2>
            <span id="driveEditorCount" class="badge accent">0 item(ns)</span>
          </div>

          <div class="grid-2">
            <div>
              <div class="field">
                <label class="field-label" for="gdCaptionMode">Onde enviar o texto / mensagem</label>
                <select id="gdCaptionMode">
                  <option value="caption" selected>Na legenda do arquivo / .mp4 (com respectivo nome)</option>
                  <option value="separate_before">Como mensagem de texto separada (antes do arquivo)</option>
                  <option value="both">Mensagem separada acima + respectivo nome na legenda do .mp4</option>
                </select>
              </div>
              <div class="option-box">
                <label class="switch-row">
                  <div class="switch-meta">
                    <strong>Incluir o respectivo nome do arquivo / .mp4</strong>
                    <span>Adiciona automaticamente o nome do arquivo na legenda/mensagem</span>
                  </div>
                  <span class="switch">
                    <input type="checkbox" id="gdIncludeFilename" checked />
                    <span class="slider"></span>
                  </span>
                </label>
                <label class="switch-row" style="margin-top:8px;">
                  <div class="switch-meta">
                    <strong>Enviar arquivos .txt / .md como mensagem</strong>
                    <span>Publica o texto diretamente no Telegram em vez de anexo .txt</span>
                  </div>
                  <span class="switch">
                    <input type="checkbox" id="gdSendTxtAsMsg" checked onchange="renderDriveEditor()" />
                    <span class="slider"></span>
                  </span>
                </label>
                <label class="switch-row" style="margin-top:8px;">
                  <div class="switch-meta">
                    <strong>Mesclar .txt homônimo na legenda do .mp4 / PDF</strong>
                    <span>Ex.: 01_Aula.txt vai direto na legenda de 01_Aula.mp4</span>
                  </div>
                  <span class="switch">
                    <input type="checkbox" id="gdMergeTxtMedia" checked />
                    <span class="slider"></span>
                  </span>
                </label>
                <label class="switch-row" style="margin-top:8px;">
                  <div class="switch-meta">
                    <strong>Marcar nome da subpasta antes de enviar PDFs / vídeos</strong>
                    <span>Reconhece a subpasta que contém o arquivo e envia o marcador no Telegram antes</span>
                  </div>
                  <span class="switch">
                    <input type="checkbox" id="gdMarkSubfolder" checked />
                    <span class="slider"></span>
                  </span>
                </label>
                <label class="switch-row" style="margin-top:8px;">
                  <div class="switch-meta">
                    <strong>Adicionar #hashtag clicável da subpasta no marcador</strong>
                    <span>Ex.: #Aula_03_Citologia para localizar rapidamente no Telegram</span>
                  </div>
                  <span class="switch">
                    <input type="checkbox" id="gdSubfolderHashtag" />
                    <span class="slider"></span>
                  </span>
                </label>
              </div>
              <div class="grid-2" style="margin-top:8px;">
                <div class="field" style="margin-bottom:0;">
                  <label class="field-label" for="gdSubfolderMarkerTpl">Modelo do Marcador de Subpasta</label>
                  <input type="text" id="gdSubfolderMarkerTpl" value="📂 **{subpasta}**" placeholder="📂 **{subpasta}**" />
                </div>
                <div class="field" style="margin-bottom:0;">
                  <label class="field-label" for="gdSubfolderMarkerFmt">Formato do Marcador</label>
                  <select id="gdSubfolderMarkerFmt">
                    <option value="none">Normal</option>
                    <option value="blockquote">Citação (Blockquote)</option>
                    <option value="b">Negrito</option>
                    <option value="code">Código</option>
                  </select>
                </div>
              </div>
            </div>

            <div>
              <div class="vars-hint">
                Variáveis: <code>{nome}</code> <code>{arquivo}</code> <code>{pasta}</code> <code>{indice}</code> <code>{tamanho}</code> <code>{duracao}</code> <code>{icon}</code>
              </div>
              <div class="field">
                <label class="field-label" for="gdCustomTemplate">Modelo Global de Texto / Legenda (opcional)</label>
                <input type="text" id="gdCustomTemplate" placeholder="Ex.: {icon} **{nome}** — {pasta}" />
              </div>
              <div class="grid-2">
                <div class="field">
                  <label class="field-label" for="gdCustomFooter">Rodapé / Assinatura Fixa</label>
                  <input type="text" id="gdCustomFooter" placeholder="Ex.: @MeuCanal" />
                </div>
                <div class="field">
                  <label class="field-label" for="gdBlockFormat">Formato de Bloco</label>
                  <select id="gdBlockFormat">
                    <option value="none">Bloco: Normal</option>
                    <option value="b">Bloco: Negrito</option>
                    <option value="i">Bloco: Itálico</option>
                    <option value="blockquote">Bloco: Citação</option>
                    <option value="blockquote-expandable">Bloco: Citação Expansível</option>
                    <option value="code">Bloco: Código</option>
                  </select>
                </div>
              </div>
              <div class="field">
                <label class="field-label" for="gdIntroMessage">Mensagem de Abertura Personalizada (opcional)</label>
                <textarea id="gdIntroMessage" data-tg-editor rows="2" placeholder="Ex.: 📚 Módulo **{pasta}** — {total} itens"></textarea>
              </div>
            </div>
          </div>

          <div class="row" style="margin-top:10px;">
            <input type="text" id="gdEditorSearch" placeholder="Filtrar arquivos para editar texto/legenda antes de encaminhar..." oninput="renderDriveEditor()" style="flex:1" />
            <button class="btn btn-sm" type="button" onclick="aplicarModeloDrive()">Aplicar Modelo nos Itens</button>
            <button id="btnLoadDriveTxts" class="btn btn-sm" type="button" onclick="carregarTextosDrive()">Carregar Textos .txt/.md</button>
          </div>

          <div id="driveEditorList" class="gd-editor-list">
            <div style="font-size:12px;color:var(--text-muted);padding:8px;">
              Escaneie o link da raiz do Google Drive acima para visualizar e editar o texto/legenda de cada arquivo antes de encaminhar.
            </div>
          </div>

          <div class="row" style="margin-top:14px;">
            <button id="btnStart" class="btn btn-accent" type="button" onclick="iniciarEnvioDrive()" style="flex:1;padding:12px;">
              Iniciar Download &amp; Envio Agora
            </button>
            <button id="btnAddQueue" class="btn" type="button" onclick="adicionarNaFilaDrive()" style="padding:12px 16px;">
              + Adicionar à Fila
            </button>
            <button id="btnStop" class="btn btn-danger" type="button" onclick="pararTarefa()" style="padding:12px 18px;" disabled>
              Parar
            </button>
          </div>
        </div>

        <div class="glass-panel" style="margin-top:18px;">
          <div class="row" style="justify-content:space-between;margin-bottom:10px;">
            <h2 class="section-title" style="border:none;margin:0;padding:0;">5. Fila do Google Drive (Opcional)</h2>
            <div class="row" style="gap:8px;">
              <span id="gdQueueBadge" class="badge">0 na fila</span>
              <button id="btnRunQueue" class="btn btn-accent btn-sm" type="button" onclick="executarFilaDrive()">▶ Executar Fila</button>
              <button class="btn btn-sm" type="button" onclick="limparFilaDrive(true)">Limpar Concluídos</button>
              <button class="btn btn-danger btn-sm" type="button" onclick="limparFilaDrive(false)">Limpar Tudo</button>
            </div>
          </div>
          <div style="font-size:12px;color:var(--text-muted);">
            Configure um link ou subpasta acima e clique em <strong>+ Adicionar à Fila</strong> para enfileirar vários Drives/subpastas em sequência automática.
          </div>
          <div id="gdQueueList" class="gd-queue-list">
            <div style="font-size:12px;color:var(--text-muted);padding:8px;">Nenhum item na fila.</div>
          </div>
        </div>
      </section>

      <!-- ============ ABA 2: ORGANIZAR TELEGRAM (COM EDITOR) ============ -->
      <section id="panelOrg" class="tab-pane hidden">
        <div class="grid-2">
          <div class="glass-panel">
            <h2 class="section-title">1. Origem no Telegram (Vídeos .mp4, PDFs e Mensagens)</h2>
            <div class="field">
              <label class="field-label" for="orgSourceSelect">Canal / Grupo de Origem</label>
              <div class="row">
                <select id="orgSourceSelect" onchange="carregarTopicosOrigemOrg()" style="flex:1"></select>
                <button id="btnOrgPreview" class="btn btn-accent" type="button" onclick="carregarPreviewOrganizar()">Carregar Aulas &amp; Mensagens</button>
              </div>
            </div>
            <div class="field">
              <label class="field-label" for="orgTopicSelect">Tópico (ou origem completa)</label>
              <select id="orgTopicSelect">
                <option value="">Origem completa (todos os tópicos)</option>
              </select>
            </div>
            <div class="option-box">
              <label class="switch-row">
                <div class="switch-meta">
                  <strong>Incluir mensagens de texto da origem</strong>
                  <span>Envia mensagens de texto puro na ordem cronológica junto com vídeos .mp4 e PDFs</span>
                </div>
                <span class="switch">
                  <input type="checkbox" id="orgIncludeText" checked />
                  <span class="slider"></span>
                </span>
              </label>
            </div>
            <div id="orgPreviewStats" class="gd-stats-row hidden"></div>
          </div>

          <div class="glass-panel">
            <h2 class="section-title">2. Destino &amp; Personalização das Legendas</h2>
            <div class="grid-2">
              <div class="field">
                <label class="field-label" for="orgDestKind">Destino Organizado</label>
                <select id="orgDestKind">
                  <option value="forum">Novo Supergrupo com Tópicos (Fórum)</option>
                  <option value="channel">Novo Canal</option>
                </select>
              </div>
              <div class="field">
                <label class="field-label" for="orgDestName">Nome do Novo Destino</label>
                <input type="text" id="orgDestName" placeholder="Automático (origem ou tópico)" />
              </div>
            </div>
            <div class="field">
              <label class="field-label" for="orgCaptionMode">Onde enviar o texto / legenda de cada .mp4 ou PDF</label>
              <select id="orgCaptionMode">
                <option value="caption" selected>Na legenda do arquivo / .mp4 (com respectivo nome)</option>
                <option value="separate_before">Como mensagem de texto separada (antes do arquivo)</option>
                <option value="both">Mensagem separada acima + respectivo nome na legenda do .mp4</option>
              </select>
            </div>
            <div class="option-box">
              <label class="switch-row">
                <div class="switch-meta">
                  <strong>Incluir o respectivo nome do arquivo / .mp4</strong>
                  <span>Garante o nome do vídeo/PDF na legenda ou mensagem personalizada</span>
                </div>
                <span class="switch">
                  <input type="checkbox" id="orgIncludeFilename" checked />
                  <span class="slider"></span>
                </span>
              </label>
            </div>
            <div class="grid-2" style="margin-top:10px;">
              <div class="field">
                <label class="field-label" for="orgCustomTemplate">Modelo Global (opcional)</label>
                <input type="text" id="orgCustomTemplate" placeholder="Ex.: {icon} **{nome}**" />
              </div>
              <div class="field">
                <label class="field-label" for="orgCustomFooter">Rodapé Fixo (opcional)</label>
                <input type="text" id="orgCustomFooter" placeholder="Ex.: @MeuCanal" />
              </div>
            </div>
            <div class="grid-2">
              <div class="field">
                <label class="field-label" for="orgBlockFormat">Formato de Bloco</label>
                <select id="orgBlockFormat">
                  <option value="none">Bloco: Normal</option>
                  <option value="b">Bloco: Negrito</option>
                  <option value="i">Bloco: Itálico</option>
                  <option value="blockquote">Bloco: Citação</option>
                  <option value="blockquote-expandable">Bloco: Citação Expansível</option>
                  <option value="code">Bloco: Código</option>
                </select>
              </div>
              <div class="field">
                <label class="field-label" for="orgIntroMessage">Mensagem Inicial (opcional)</label>
                <input type="text" id="orgIntroMessage" placeholder="Ex.: Acervo organizado — {pasta}" />
              </div>
            </div>

            <div class="option-box" style="margin-top:8px;">
              <label class="switch-row" style="margin-bottom:8px;">
                <div class="switch-meta">
                  <strong>🧹 Remover #hashtags e excesso de info (tamanho, duração, resolução)</strong>
                  <span>Limpa #tags, MB/GB, 01:32:36, 1080p e ícones de metadados das legendas originais</span>
                </div>
                <span class="switch">
                  <input type="checkbox" id="orgCleanAll" checked />
                  <span class="slider"></span>
                </span>
              </label>

              <label class="switch-row" style="margin-bottom:8px;">
                <div class="switch-meta">
                  <strong>📄 Enviar PDFs sem legenda (só o arquivo limpo)</strong>
                  <span>Desmarque para aplicar ícone/modelo nos PDFs também</span>
                </div>
                <span class="switch">
                  <input type="checkbox" id="orgPdfEmptyCaption" checked />
                  <span class="slider"></span>
                </span>
              </label>

              <div class="icon-grid-5" style="margin-top:8px;">
                <div class="field" style="margin:0;">
                  <label class="field-label" for="orgGdVideoIcon">Ícone Vídeo</label>
                  <input type="text" id="orgGdVideoIcon" value="▶️" />
                </div>
                <div class="field" style="margin:0;">
                  <label class="field-label" for="orgGdPdfIcon">Ícone PDF</label>
                  <input type="text" id="orgGdPdfIcon" value="📄" />
                </div>
                <div class="field" style="margin:0;">
                  <label class="field-label" for="orgGdSeparator">Separador</label>
                  <input type="text" id="orgGdSeparator" value="•" />
                </div>
              </div>
            </div>

            <div class="option-box" style="margin-top:8px;">
              <label class="switch-row">
                <div class="switch-meta">
                  <strong>📚 Reorganizar Materiais Complementares (PDFs) antes de cada aula</strong>
                  <span>Associa cada PDF ao respectivo vídeo por título/frente/semanas e coloca 1 ou vários PDFs imediatamente antes da aula (e separa Frentes)</span>
                </div>
                <span class="switch">
                  <input type="checkbox" id="orgPairMaterials" checked />
                  <span class="slider"></span>
                </span>
              </label>
            </div>

            <div class="option-box" style="margin-top:8px;">
              <label class="switch-row">
                <div class="switch-meta">
                  <strong>🖼️ Modificar Capa dos Vídeos (Full HD — sem baixar o vídeo)</strong>
                  <span>Troca a capa dos vídeos por outra imagem em alta qualidade instantaneamente</span>
                </div>
                <span class="switch">
                  <input type="checkbox" id="orgUseVideoCover" onchange="toggleOrgVideoCover()" />
                  <span class="slider"></span>
                </span>
              </label>

              <div id="orgVideoCoverBox" class="org-vcover-box hidden">
                <div class="row" style="gap:8px;flex-wrap:wrap;">
                  <input type="file" id="orgVideoCoverFile" accept="image/jpeg,image/png,image/webp,image/bmp" class="hidden" onchange="uploadOrgVideoCover(this)" />
                  <button class="btn btn-sm btn-accent" type="button" id="btnPickOrgVideoCover" onclick="$('orgVideoCoverFile').click()">🖼️ Escolher Imagem</button>
                  <button class="btn btn-sm" type="button" onclick="clearOrgVideoCover()">Limpar</button>
                  <span id="orgVideoCoverUploadMsg" style="font-size:11.5px;color:var(--text-muted);"></span>
                </div>

                <div id="orgVideoCoverPreview" class="org-vcover-preview-card hidden">
                  <img id="orgVideoCoverImg" class="org-vcover-preview-img" alt="Prévia da nova capa" />
                  <div class="org-vcover-meta">
                    <strong id="orgVideoCoverName">Nova capa HD</strong>
                    <span id="orgVideoCoverMeta">Qualidade máxima Full HD (4:4:4)</span>
                  </div>
                </div>

                <div class="field" style="margin:0;">
                  <label class="field-label" for="orgVideoCoverPath">Ou informe o caminho local da nova capa (.jpg / .png / .webp)</label>
                  <input type="text" id="orgVideoCoverPath" placeholder="/caminho/para/nova_capa_hd.jpg" />
                </div>

                <div class="thumb-hd-note" style="margin-top:0;">
                  <span>⚡</span>
                  <span><strong>Zero download do vídeo:</strong> reenvia cada vídeo por <code>file_id</code> aplicando a nova capa em Full HD (até 1920px, JPEG Q98 4:4:4) e reutiliza a capa enviada nos demais vídeos.</span>
                </div>
              </div>
            </div>

            <div class="option-box" style="margin-top:8px;">
              <label class="switch-row">
                <div class="switch-meta">
                  <strong>📄 Capa Quadrada para PDFs (1:1 • 320×320 Máxima Qualidade)</strong>
                  <span>Recorta em quadrado 1:1 (JPEG Q98 4:4:4) e aplica em todos os PDFs via streaming rápido em RAM</span>
                </div>
                <span class="switch">
                  <input type="checkbox" id="orgUsePdfCover" onchange="toggleOrgPdfCover()" />
                  <span class="slider"></span>
                </span>
              </label>

              <div id="orgPdfCoverBox" class="org-vcover-box hidden">
                <div class="row" style="gap:8px;flex-wrap:wrap;">
                  <input type="file" id="orgPdfCoverFile" accept="image/jpeg,image/png,image/webp,image/bmp" class="hidden" onchange="uploadOrgPdfCover(this)" />
                  <button class="btn btn-sm btn-accent" type="button" id="btnPickOrgPdfCover" onclick="$('orgPdfCoverFile').click()">📄 Escolher Imagem (1:1)</button>
                  <button class="btn btn-sm" type="button" onclick="clearOrgPdfCover()">Limpar</button>
                  <span id="orgPdfCoverUploadMsg" style="font-size:11.5px;color:var(--text-muted);"></span>
                </div>

                <div id="orgPdfCoverPreview" class="org-vcover-preview-card hidden">
                  <img id="orgPdfCoverImg" class="org-vcover-preview-img square" alt="Prévia da capa quadrada do PDF" />
                  <div class="org-vcover-meta">
                    <strong id="orgPdfCoverName">Capa quadrada 1:1</strong>
                    <span id="orgPdfCoverMeta">320×320 px • JPEG Q98 4:4:4</span>
                  </div>
                </div>

                <div class="field" style="margin:0;">
                  <label class="field-label" for="orgPdfCoverPath">Ou informe o caminho local da imagem (.jpg / .png / .webp)</label>
                  <input type="text" id="orgPdfCoverPath" placeholder="/caminho/para/capa_pdf.jpg" />
                </div>

                <div class="thumb-hd-note" style="margin-top:0;">
                  <span>📐</span>
                  <span><strong>Corte 1:1 automático (320×320 • 4:4:4):</strong> como o Telegram só aceita troca de capa sem download em <em>vídeos</em>, para PDFs o script faz streaming rápido em <strong>RAM</strong> (~1s por PDF) mantendo zero download nos vídeos.</span>
                </div>
              </div>
            </div>
          </div>
        </div>

        <!-- TABELA GRANDE DE MAPEAMENTO: SÓ APARECE QUANDO DESTINO = EXISTENTE -->
        <div id="gdMappingPanel" class="glass-panel gd-map-panel hidden">
          <div class="row" style="justify-content:space-between;margin-bottom:10px;">
            <h2 class="section-title" style="border:none;margin:0;padding:0;">
              Tabela de Mapeamento — Origem (Subpastas do Drive) → Destino Existente (Tópico ou Canal)
            </h2>
            <span id="gdMapCountBadge" class="badge accent">0 selecionada(s)</span>
          </div>

          <div class="gd-map-toolbar">
            <input type="text" id="gdMapSearch" placeholder="Filtrar subpastas de origem na tabela..." oninput="renderMappingTable()" style="flex:1;min-width:220px;" />
            <div class="row" style="gap:6px;">
              <button class="btn btn-sm" type="button" onclick="toggleAllMappingRows()">Marcar / Desmarcar Todas</button>
              <button class="btn btn-sm" type="button" onclick="applyMainDestToAllMappings()">Aplicar Destino Principal a Todas</button>
              <button class="btn btn-sm" type="button" onclick="setAllMappingsCreateTopic()">1 Tópico Novo por Subpasta</button>
            </div>
          </div>

          <div class="gd-map-table-wrap">
            <table class="gd-map-table">
              <thead>
                <tr>
                  <th style="width:52px;text-align:center;">Enviar</th>
                  <th style="width:34%;">Subpasta de Origem (Google Drive)</th>
                  <th style="width:30%;">Destino Existente (Supergrupo ou Canal)</th>
                  <th style="width:36%;">Tópico de Destino / Modo de Envio</th>
                </tr>
              </thead>
              <tbody id="gdMapTableBody">
                <tr>
                  <td colspan="4" style="color:var(--text-muted);text-align:center;padding:22px;">
                    Escaneie o link da raiz do Google Drive acima para preencher a tabela de origens e destinos.
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>

        <div class="glass-panel" style="margin-top:18px;">
          <div class="row" style="justify-content:space-between;margin-bottom:10px;">
            <h2 class="section-title" style="border:none;margin:0;padding:0;">3. Editar Mensagens e Legendas antes de Encaminhar</h2>
            <span id="orgEditorCount" class="badge accent">0 item(ns)</span>
          </div>
          <div class="row">
            <input type="text" id="orgEditorSearch" placeholder="Filtrar vídeos, PDFs ou mensagens para editar..." oninput="renderOrgEditor()" style="flex:1" />
            <button class="btn btn-sm" type="button" onclick="aplicarModeloOrg()">Aplicar Modelo nos Itens</button>
          </div>
          <div id="orgEditorList" class="gd-editor-list">
            <div style="font-size:12px;color:var(--text-muted);padding:8px;">
              Selecione uma origem acima e clique em <strong>Carregar Aulas &amp; Mensagens</strong> para editar cada texto antes de encaminhar.
            </div>
          </div>
          <div class="row" style="margin-top:14px;">
            <button id="btnStartOrg" class="btn btn-accent" type="button" onclick="iniciarOrganizarPersonalizado()" style="flex:1;padding:12px;">
              Encaminhar Organizado com Textos Editados
            </button>
            <button id="btnStopOrg" class="btn btn-danger" type="button" onclick="pararTarefa()" style="padding:12px 18px;" disabled>
              Parar
            </button>
          </div>
        </div>
      </section>

      <!-- ============ MONITOR EM TEMPO REAL ============ -->
      <div class="glass-panel" style="margin-top:18px;">
        <div class="row" style="justify-content:space-between;margin-bottom:8px;">
          <h2 class="section-title" style="border:none;margin:0;padding:0;">Monitor em Tempo Real</h2>
          <div class="row">
            <span class="badge" id="statPhase">Aguardando</span>
            <span class="badge accent" id="statSpeed">0.00 MB/s</span>
            <span class="badge" id="statCounts">0 / 0</span>
          </div>
        </div>
        <div style="font-family:var(--mono);font-size:12px;color:var(--text-muted);" id="statCurrentFile">Pronto para iniciar</div>
        <div class="progress-track"><div class="progress-fill" id="progressBar"></div></div>
        <div class="console-box" id="consoleLog"></div>
      </div>
    </main>
  </div>

  <!-- MODAL DE ATUALIZAÇÃO & TUTORIAL LOCAL -->
  <div id="updateModal" class="update-modal-backdrop hidden" onclick="if(event.target===this) closeUpdateModal()">
    <div class="update-modal" role="dialog" aria-modal="true" aria-labelledby="updateModalTitle">
      <div class="update-modal-header">
        <div>
          <div class="update-modal-title" id="updateModalTitle">Atualização do Script Local &amp; Tutorial</div>
          <div style="font-size:11.5px;color:var(--text-muted);margin-top:2px;">Verifique novas versões e atualize seu script sem perder sessões nem configurações</div>
        </div>
        <button class="btn btn-sm" type="button" onclick="closeUpdateModal()">Fechar ✕</button>
      </div>

      <div class="update-modal-body">
        <div class="update-version-grid">
          <div class="update-stat-box">
            <div class="update-stat-label">Versão Local Instalada</div>
            <div class="update-stat-val" id="updCurrentVer">v3.0.0</div>
            <div style="font-size:11px;color:var(--text-muted);margin-top:2px;" id="updCurrentDate">—</div>
          </div>
          <div class="update-stat-box">
            <div class="update-stat-label">Última Versão Disponível</div>
            <div class="update-stat-val accent" id="updLatestVer">v3.0.0</div>
            <div style="font-size:11px;color:var(--text-muted);margin-top:2px;" id="updStatusText">Clique em Verificar Agora</div>
          </div>
        </div>

        <div class="row" style="justify-content:space-between;flex-wrap:wrap;gap:8px;">
          <div class="row" style="gap:8px;">
            <button class="btn btn-sm btn-accent" id="btnCheckUpdateNow" type="button" onclick="checkAppVersion(true)">🔄 Verificar Agora</button>
            <a id="updModalDownloadBtn" class="btn btn-sm hidden" href="#" target="_blank" rel="noopener noreferrer" style="text-decoration:none;">⬇ Baixar Nova Versão</a>
            <a id="updModalReleaseBtn" class="btn btn-sm hidden" href="#" target="_blank" rel="noopener noreferrer" style="text-decoration:none;">📄 Ver Release</a>
          </div>
          <span id="updCheckMsg" style="font-size:11.5px;color:var(--text-muted);"></span>
        </div>

        <div id="updNotesBox" class="option-box" style="margin:0;">
          <strong style="font-size:12.5px;" id="updNotesTitle">Novidades desta versão</strong>
          <ul id="updNotesList" class="update-notes-list"></ul>
        </div>

        <div class="option-box" style="margin:0;">
          <label class="field-label" for="updCheckUrlInput">Origem de Verificação Automática (GitHub ou link direto version.json)</label>
          <div class="row" style="gap:8px;">
            <input type="text" id="updCheckUrlInput" placeholder="Ex: https://github.com/usuario/repo ou https://.../version.json" style="flex:1;" />
            <button class="btn btn-sm btn-accent" id="btnSaveUpdateUrl" type="button" onclick="saveUpdateCheckUrl()">Salvar &amp; Checar</button>
          </div>
          <div style="font-size:11px;color:var(--text-muted);margin-top:6px;">
            Quando preenchido, o script avisa automaticamente no topo sempre que houver uma versão maior disponível.
          </div>
        </div>

        <div class="tutorial-section">
          <div style="font-weight:700;font-size:13.5px;color:var(--text);">📘 Tutorial Passo a Passo para Atualizar o Script Local</div>

          <div class="tutorial-warn-box">
            <strong>⚠️ NÃO apague seus arquivos de dados e login!</strong><br />
            Mantenha intactos: <code>config.json</code>, <code>gdrive_token.json</code>, <code>credentials.json</code>, a pasta <code>sessoes/</code> e o banco <code>~/.tg_uploader_progresso.db</code>. Assim você não precisará fazer login novamente no Telegram nem no Google Drive.
          </div>

          <div class="tutorial-step">
            <div class="tutorial-step-num">1</div>
            <div class="tutorial-step-body">
              <div class="tutorial-step-title">Pare o servidor local em execução</div>
              <div class="tutorial-step-desc">No terminal onde o script está rodando, aguarde terminar qualquer envio ativo e pressione <strong>Ctrl + C</strong> para encerrar com segurança.</div>
            </div>
          </div>

          <div class="tutorial-step">
            <div class="tutorial-step-num">2</div>
            <div class="tutorial-step-body">
              <div class="tutorial-step-title">Atualize os arquivos do script (Git ou Manual)</div>
              <div class="tutorial-step-desc"><strong>Opção A — Se você clonou com Git:</strong> abra o terminal na pasta do script e execute:</div>
              <div class="tutorial-code">
                <code>git pull origin main</code>
                <button class="btn btn-sm" type="button" onclick="copyTutorialCmd('git pull origin main')">Copiar</button>
              </div>
              <div class="tutorial-step-desc" style="margin-top:8px;"><strong>Opção B — Atualização manual (ZIP / download):</strong> extraia a nova versão e substitua apenas <code>master.py</code>, <code>version.json</code> e a pasta <code>static/</code> (preservando <code>config.json</code> e <code>sessoes/</code>).</div>
            </div>
          </div>

          <div class="tutorial-step">
            <div class="tutorial-step-num">3</div>
            <div class="tutorial-step-body">
              <div class="tutorial-step-title">Atualize as bibliotecas Python (recomendado para Capa HD)</div>
              <div class="tutorial-step-desc">Garante Pillow (nitidez/4:4:4) e Pyrogram/Kurigram atualizados com suporte nativo à capa Full HD do Telegram:</div>
              <div class="tutorial-code">
                <code>pip install -U aiohttp pillow</code>
                <button class="btn btn-sm" type="button" onclick="copyTutorialCmd('pip install -U aiohttp pillow')">Copiar</button>
              </div>
            </div>
          </div>

          <div class="tutorial-step">
            <div class="tutorial-step-num">4</div>
            <div class="tutorial-step-body">
              <div class="tutorial-step-title">Inicie novamente o servidor</div>
              <div class="tutorial-step-desc">Execute o script na pasta do projeto:</div>
              <div class="tutorial-code">
                <code>python3 master.py</code>
                <button class="btn btn-sm" type="button" onclick="copyTutorialCmd('python3 master.py')">Copiar</button>
              </div>
            </div>
          </div>

          <div class="tutorial-step">
            <div class="tutorial-step-num">5</div>
            <div class="tutorial-step-body">
              <div class="tutorial-step-title">Limpe o cache do navegador</div>
              <div class="tutorial-step-desc">Com o painel aberto em <code>http://127.0.0.1:8080</code>, pressione <strong>Ctrl + Shift + R</strong> (ou <strong>Cmd + Shift + R</strong> no Mac) para carregar o novo <code>style.css</code> e interface atualizada.</div>
            </div>
          </div>
        </div>
      </div>
    </div>
  </div>

  <div id="toastStack" class="toast-stack"></div>

  <script>
    const $ = (id) => document.getElementById(id);
    const MAX_LOG_NODES = 120;
    const ECO_TIMEOUT_MS = 60000;

    let authToken = sessionStorage.getItem("tg_x_token") || sessionStorage.getItem("tg_auth_token_bridge") || "";
    let scopeMode = "all";
    let destKind = "forum";
    let destMode = "create";
    let scanResult = null;
    let allDialogs = [];
    let topicsByChatCache = {};
    let gdMappingState = {};
    let ws = null;
    let driveCustomEdits = {};
    let orgPreviewItems = [];
    let orgCustomEdits = {};
    let ecoMode = false;
    let ecoLockedManual = false;
    let ecoCountdown = 60;
    let lastActivityTs = Date.now();

    function escHtml(str) {
      return String(str || "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;");
    }

    function fmtSize(b) {
      let v = Number(b || 0);
      const u = ["B", "KB", "MB", "GB", "TB"];
      let i = 0;
      while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
      return v.toFixed(i === 0 ? 0 : 2) + " " + u[i];
    }

    function stemName(fn) {
      return String(fn || "").replace(/\.[^/.]+$/, "");
    }

    function notify(msg, type = "ok") {
      const stack = $("toastStack");
      while (stack.childElementCount >= 3) stack.removeChild(stack.firstElementChild);
      const el = document.createElement("div");
      el.className = "toast" + (type === "error" ? " error" : "");
      el.textContent = msg;
      stack.appendChild(el);
      setTimeout(() => el.remove(), 3200);
    }

    // ======================== EDITOR DE FORMATAÇÃO NATIVA DO TELEGRAM ========================
    const TG_FORMATS = [
      { label: "B", title: "Negrito", open: "<b>", close: "</b>" },
      { label: "I", title: "Itálico", open: "<i>", close: "</i>" },
      { label: "U", title: "Sublinhado", open: "<u>", close: "</u>" },
      { label: "S", title: "Tachado", open: "<s>", close: "</s>" },
      { label: "</>", title: "Código", open: "<code>", close: "</code>" },
      { label: "Spoiler", title: "Spoiler", open: "<tg-spoiler>", close: "</tg-spoiler>" },
      { label: "❝", title: "Citação", open: "<blockquote>", close: "</blockquote>" },
      { label: "❝▾", title: "Citação Expansível", open: "<blockquote expandable>", close: "</blockquote>" },
    ];

    function initTelegramEditors() {
      document.querySelectorAll("textarea[data-tg-editor]").forEach((ta) => {
        if (ta.dataset.tgMounted) return;
        ta.dataset.tgMounted = "1";
        const bar = document.createElement("div");
        bar.className = "tg-toolbar";
        const btnGroup = document.createElement("div");
        btnGroup.className = "tg-toolbar-btns";
        TG_FORMATS.forEach((fmt) => {
          const b = document.createElement("button");
          b.type = "button";
          b.className = "tg-fmt-btn";
          b.textContent = fmt.label;
          b.title = fmt.title;
          b.onclick = () => {
            const start = ta.selectionStart, end = ta.selectionEnd, val = ta.value;
            const sel = val.slice(start, end) || "texto";
            const wrapped = `${fmt.open}${sel}${fmt.close}`;
            ta.value = val.slice(0, start) + wrapped + val.slice(end);
            ta.focus();
            ta.selectionStart = start;
            ta.selectionEnd = start + wrapped.length;
          };
          btnGroup.appendChild(b);
        });
        bar.appendChild(btnGroup);
        ta.parentNode.insertBefore(bar, ta);
      });
    }

    // ======================== MODO ECO 60s & TEMA ========================
    function setEcoMode(active, manual = false) {
      ecoMode = active;
      ecoLockedManual = manual && active;
      document.documentElement.setAttribute("data-eco", active ? "true" : "false");
      if (!active) { lastActivityTs = Date.now(); ecoCountdown = 60; }
      else $("sceneSvg").style.transform = "";
      updateEcoUI();
    }

    function updateEcoUI() {
      const text = ecoMode ? "Eco Ativo" : `Eco em ${ecoCountdown}s`;
      document.querySelectorAll(".eco-pill").forEach((b) => b.classList.toggle("eco-on", ecoMode));
      document.querySelectorAll(".eco-label").forEach((el) => (el.textContent = text));
    }

    function toggleEcoManual() {
      setEcoMode(!ecoMode, !ecoMode);
      notify(ecoMode ? "Modo Eco ativado" : "Efeitos dinâmicos restaurados");
    }
    $("gateEcoToggle").onclick = toggleEcoManual;
    $("topEcoToggle").onclick = toggleEcoManual;

    ["pointerdown", "keydown"].forEach((ev) =>
      window.addEventListener(ev, () => {
        if (ecoLockedManual) return;
        lastActivityTs = Date.now();
        if (ecoMode) setEcoMode(false, false);
      }, { passive: true })
    );

    setInterval(() => {
      if (document.hidden || ecoMode) return;
      const elapsed = Date.now() - lastActivityTs;
      const rem = Math.max(0, Math.ceil((ECO_TIMEOUT_MS - elapsed) / 1000));
      if (rem !== ecoCountdown) { ecoCountdown = rem; updateEcoUI(); }
      if (elapsed >= ECO_TIMEOUT_MS) setEcoMode(true, false);
    }, 1000);

    function applyTheme(theme) {
      document.documentElement.setAttribute("data-theme", theme);
      localStorage.setItem("tg_uploader_theme", theme);
      const label = theme === "dark" ? "Preto • Sakura" : "Branco • Azul";
      document.querySelectorAll(".theme-label").forEach((el) => (el.textContent = label));
    }

    function toggleTheme() {
      const cur = document.documentElement.getAttribute("data-theme") || "dark";
      applyTheme(cur === "dark" ? "light" : "dark");
    }
    applyTheme(localStorage.getItem("tg_uploader_theme") || "dark");
    $("gateThemeToggle").onclick = toggleTheme;
    $("topThemeToggle").onclick = toggleTheme;

    // Folhas / pétalas leves
    (function initLeafAnimation() {
      const canvas = $("leafCanvas");
      const ctx = canvas.getContext("2d", { alpha: true });
      let w = 0, h = 0, resizeTimer = null;
      function resize() { w = canvas.width = window.innerWidth; h = canvas.height = window.innerHeight; }
      resize();
      window.addEventListener("resize", () => { clearTimeout(resizeTimer); resizeTimer = setTimeout(resize, 180); }, { passive: true });
      const leaves = Array.from({ length: 14 }, () => ({
        x: Math.random() * w, y: Math.random() * h, size: 6.5 + Math.random() * 6.5,
        speedY: 0.7 + Math.random() * 0.9, speedX: 0.35 + Math.random() * 0.65,
        swayAmp: 0.45 + Math.random() * 0.75, swayPhase: Math.random() * Math.PI * 2,
        rot: Math.random() * Math.PI * 2, rotSpeed: (Math.random() - 0.5) * 0.035,
        shade: Math.floor(Math.random() * 3), alpha: 0.44 + Math.random() * 0.32,
      }));
      const darkPalette = ["#f9bed4", "#f497b6", "#e06d97"];
      const lightPalette = ["#4ea867", "#2e7d47", "#74c788"];
      let rafId = null, lastFrame = 0;
      function draw(now) {
        if (document.hidden) { rafId = null; return; }
        rafId = requestAnimationFrame(draw);
        const minInt = ecoMode ? 100 : 33;
        const dtMs = now - lastFrame;
        if (dtMs < minInt) return;
        lastFrame = now;
        const dtScale = Math.min(3.0, dtMs / 33);
        ctx.clearRect(0, 0, w, h);
        const isDark = (document.documentElement.getAttribute("data-theme") || "dark") === "dark";
        const pal = isDark ? darkPalette : lightPalette;
        const cnt = ecoMode ? 4 : 14;
        for (let i = 0; i < cnt; i++) {
          const lf = leaves[i];
          lf.swayPhase += 0.02 * dtScale;
          lf.y += lf.speedY * dtScale;
          lf.x += (lf.speedX + Math.sin(lf.swayPhase) * lf.swayAmp) * dtScale;
          lf.rot += lf.rotSpeed * dtScale;
          if (lf.y > h + 25 || lf.x > w + 35) { lf.x = Math.random() * w * 0.85 - 30; lf.y = -20; continue; }
          const s = lf.size;
          ctx.save(); ctx.translate(lf.x, lf.y); ctx.rotate(lf.rot);
          ctx.globalAlpha = ecoMode ? lf.alpha * 0.65 : lf.alpha;
          ctx.fillStyle = pal[lf.shade]; ctx.beginPath();
          if (isDark) {
            ctx.moveTo(0, -s); ctx.bezierCurveTo(s * 0.9, -s * 0.6, s * 0.8, s * 0.65, 0, s);
            ctx.bezierCurveTo(-s * 0.8, s * 0.65, -s * 0.9, -s * 0.6, 0, -s);
          } else {
            ctx.moveTo(0, -s * 1.1); ctx.quadraticCurveTo(s * 0.85, -s * 0.1, 0, s * 1.05);
            ctx.quadraticCurveTo(-s * 0.85, -s * 0.1, 0, -s * 1.1);
          }
          ctx.fill(); ctx.restore();
        }
      }
      document.addEventListener("visibilitychange", () => {
        if (document.hidden) { if (rafId) { cancelAnimationFrame(rafId); rafId = null; } }
        else if (!rafId) { lastFrame = performance.now(); rafId = requestAnimationFrame(draw); }
      });
      rafId = requestAnimationFrame(draw);
    })();

    // ======================== API & AUTENTICAÇÃO ========================
    async function api(url, opts = {}) {
      opts.headers = Object.assign(
        { "Content-Type": "application/json", "X-Auth-Token": authToken },
        opts.headers || {}
      );
      const r = await fetch(url, opts);
      if (r.status === 401) {
        $("gateView").classList.remove("hidden");
        $("appView").classList.add("hidden");
        throw new Error("Sessão bloqueada.");
      }
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(d.error || ("HTTP " + r.status));
      return d;
    }

    function applyAccountAvatarUI(acc) {
      const hasAcc = !!(acc && acc.nome);
      const avUrl = hasAcc && acc.has_avatar && acc.avatar_url ? acc.avatar_url : "";

      const brandEl = $("topBrandIcon");
      if (brandEl) {
        if (avUrl) {
          brandEl.innerHTML = `<img src="${escHtml(avUrl)}" class="brand-avatar-img" alt="Conta" />`;
        } else {
          brandEl.textContent = "✕";
        }
      }

      const xSeal = $("xSealBtn");
      if (xSeal) {
        if (avUrl) {
          xSeal.classList.add("has-avatar");
          xSeal.innerHTML = `<img src="${escHtml(avUrl)}" class="brand-avatar-img" alt="Conta" />`;
        } else {
          xSeal.classList.remove("has-avatar");
          xSeal.textContent = "✕";
        }
      }

      const gateAv = $("gateAccAvatar");
      if (gateAv) {
        if (avUrl) {
          gateAv.src = avUrl;
          gateAv.classList.remove("hidden");
        } else {
          gateAv.classList.add("hidden");
        }
      }

      if (hasAcc) {
        if ($("topAccountInfo")) $("topAccountInfo").textContent = `${acc.nome} (${acc.username})`;
        if ($("gateAccName")) $("gateAccName").textContent = `${acc.nome} (${acc.username})`;
        if ($("gateAccMeta")) {
          $("gateAccMeta").textContent = acc.is_premium
            ? "Telegram Premium • Limite 4 GB"
            : "Conta Padrão • Limite 2 GB";
        }
      }
    }

    async function verificarContaInicial() {
      try {
        const r = await fetch("/api/auth/status", {
          headers: authToken ? { "X-Auth-Token": authToken } : {},
        });
        const st = await r.json();
        if (st.api_id && $("regApiId")) $("regApiId").value = st.api_id;
        if (st.session_name && $("regSession")) $("regSession").value = st.session_name;
        if (st.authorized && st.account) {
          applyAccountAvatarUI(st.account);
          $("existingAccountBox").classList.remove("hidden");
          $("registerAccountBox").classList.add("hidden");
          $("btnKeepAccount").classList.remove("hidden");
        } else {
          applyAccountAvatarUI(null);
          $("existingAccountBox").classList.add("hidden");
          $("registerAccountBox").classList.remove("hidden");
          $("btnKeepAccount").classList.add("hidden");
        }
        return st;
      } catch {
        return null;
      }
    }

    $("btnSwitchAccount").onclick = () => {
      $("existingAccountBox").classList.add("hidden");
      $("registerAccountBox").classList.remove("hidden");
    };
    $("btnKeepAccount").onclick = () => {
      $("registerAccountBox").classList.add("hidden");
      $("existingAccountBox").classList.remove("hidden");
    };
    $("btnSendCode").onclick = async () => {
      $("gateMsg").textContent = "Enviando código pelo Telegram...";
      try {
        const r = await fetch("/api/auth/send_code", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            api_id: $("regApiId").value,
            api_hash: $("regApiHash").value,
            session_name: $("regSession").value,
            phone: $("regPhone").value,
          }),
        });
        const d = await r.json();
        if (!r.ok) throw new Error(d.error || "Erro ao enviar código");
        if (d.already_authorized) {
          $("gateMsg").textContent = "Sessão já autenticada!";
          await verificarContaInicial();
        } else {
          $("stepCode").classList.remove("hidden");
          $("gateMsg").textContent = "Código enviado! Confira seu Telegram.";
        }
      } catch (e) { $("gateMsg").textContent = "Erro: " + e.message; }
    };
    $("btnVerifyCode").onclick = async () => {
      $("gateMsg").textContent = "Validando código...";
      try {
        const r = await fetch("/api/auth/verify_code", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ code: $("regCode").value }),
        });
        const d = await r.json();
        if (!r.ok) throw new Error(d.error || "Código inválido");
        if (d.need_password) {
          $("stepPassword").classList.remove("hidden");
          $("gateMsg").textContent = "Digite sua senha 2FA do Telegram.";
        } else {
          $("gateMsg").textContent = "Conta conectada!";
          await verificarContaInicial();
        }
      } catch (e) { $("gateMsg").textContent = "Erro: " + e.message; }
    };
    $("btnVerifyPwd").onclick = async () => {
      $("gateMsg").textContent = "Validando 2FA...";
      try {
        const r = await fetch("/api/auth/verify_password", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ password: $("regPassword").value }),
        });
        const d = await r.json();
        if (!r.ok) throw new Error(d.error || "Senha incorreta");
        $("gateMsg").textContent = "Conta autenticada!";
        await verificarContaInicial();
      } catch (e) { $("gateMsg").textContent = "Erro: " + e.message; }
    };

    async function bloquearConta() {
      await fetch("/api/auth/logout", {
        method: "POST",
        headers: authToken ? { "X-Auth-Token": authToken } : {},
      }).catch(() => {});
      authToken = "";
      sessionStorage.removeItem("tg_x_token");
      sessionStorage.removeItem("tg_auth_token_bridge");
      if (ws) { try { ws.close(); } catch {} }
      $("appView").classList.add("hidden");
      $("gateView").classList.remove("hidden");
      await verificarContaInicial();
    }

    $("xSealBtn").onclick = () => { $("gateSymbol").value = "✕"; $("xSealBtn").classList.add("active"); };
    $("btnUnlock").onclick = async () => {
      $("gateMsg").textContent = "";
      try {
        const r = await fetch("/api/auth/unlock", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ symbol: $("gateSymbol").value || "x" }),
        });
        const d = await r.json();
        if (!r.ok) throw new Error(d.error || "Falha ao desbloquear");
        authToken = d.token;
        sessionStorage.setItem("tg_x_token", authToken);
        $("gateView").classList.add("hidden");
        $("appView").classList.remove("hidden");
        await carregarTudo();
      } catch (e) {
        $("gateMsg").textContent = e.message;
      }
    };

    function switchMainTab(tab) {
      $("mainTabDrive").classList.toggle("active", tab === "drive");
      $("mainTabOrg").classList.toggle("active", tab === "org");
      $("panelDrive").classList.toggle("hidden", tab !== "drive");
      $("panelOrg").classList.toggle("hidden", tab !== "org");
    }

    // ======================== GOOGLE DRIVE ========================
    async function carregarStatusDrive() {
      const st = await api("/api/gdrive/status");
      const badge = $("authModeBadge");
      const userSpan = $("oauthUserSpan");
      const btnDisc = $("btnDisconnectOAuth");
      if (st.mode === "oauth") {
        badge.textContent = "Drive: OAuth2 Conectado";
        badge.className = "badge accent";
        userSpan.textContent = st.user && st.user.email ? `Conta Google: ${st.user.email}` : "Conta Google conectada";
        btnDisc.classList.remove("hidden");
      } else if (st.mode === "api_key") {
        badge.textContent = "Drive: API Key Ativa";
        badge.className = "badge accent";
        userSpan.textContent = "Pastas públicas (paginação completa)";
        btnDisc.classList.add("hidden");
      } else {
        badge.textContent = "Drive: Modo Público";
        badge.className = "badge";
        userSpan.textContent = "Links públicos (sem login Google)";
        btnDisc.classList.add("hidden");
      }
      if (st.client_id) $("gdClientId").value = st.client_id;
      if (st.redirect_uri) $("gdRedirectUri").value = st.redirect_uri;
      if (st.telegram_account) applyAccountAvatarUI(st.telegram_account);
      if (st.queue) renderDriveQueue(st.queue);
      if (st.last_scan && !scanResult) {
        scanResult = st.last_scan;
        renderScanSummary();
        renderSubfolders();
        initMappingStateFromScan();
        renderDriveEditor();
      }
    }

    async function salvarConfigDrive() {
      try {
        await api("/api/gdrive/config", {
          method: "POST",
          body: JSON.stringify({
            credentials_json: $("credsJson").value.trim(),
            client_id: $("gdClientId").value.trim(),
            client_secret: $("gdClientSecret").value.trim(),
            api_key: $("gdApiKey").value.trim(),
          }),
        });
        $("credsJson").value = "";
        notify("Credenciais do Google Drive salvas!");
        await carregarStatusDrive();
      } catch (e) { notify(e.message, "error"); }
    }

    async function iniciarOAuthDrive() {
      try {
        if ($("credsJson").value.trim() || $("gdClientId").value.trim()) await salvarConfigDrive();
        const d = await api("/api/gdrive/oauth/start", { method: "POST", body: "{}" });
        window.open(d.auth_url, "gdrive_oauth", "width=540,height=680");
        notify("Janela de login Google aberta!");
      } catch (e) { notify(e.message, "error"); }
    }

    async function desconectarOAuthDrive() {
      try {
        await api("/api/gdrive/oauth/disconnect", { method: "POST", body: "{}" });
        notify("Conta Google desconectada.");
        await carregarStatusDrive();
      } catch (e) { notify(e.message, "error"); }
    }

    window.addEventListener("message", (ev) => {
      if (ev.data === "gdrive_oauth_ok") {
        notify("Conta Google Drive conectada!");
        carregarStatusDrive();
      }
    });

    async function escanearDrive() {
      const link = $("driveLink").value.trim();
      if (!link) return notify("Cole o link da pasta raiz do Google Drive.", "error");
      const btn = $("btnScan");
      btn.disabled = true;
      btn.textContent = "Escaneando...";
      try {
        scanResult = await api("/api/gdrive/scan", {
          method: "POST",
          body: JSON.stringify({ drive_link: link }),
        });
        driveCustomEdits = {};
        gdMappingState = {};
        renderScanSummary();
        renderSubfolders();
        initMappingStateFromScan();
        renderDriveEditor();
        if (!$("newDestName").value.trim()) $("newDestName").placeholder = scanResult.root_name || "Nome automático";
        notify(`Drive '${scanResult.root_name}' escaneado (${scanResult.total_files} itens)!`);
      } catch (e) {
        notify(e.message, "error");
        appendLog("Erro ao escanear Drive: " + e.message, "error");
      } finally {
        btn.disabled = false;
        btn.textContent = "Conectar & Escanear Drive";
      }
    }

    function renderScanSummary() {
      const box = $("scanSummary");
      if (!scanResult) { box.classList.add("hidden"); return; }
      box.classList.remove("hidden");
      box.innerHTML =
        `<span class="badge accent">${escHtml(scanResult.root_name)}</span>` +
        `<span class="badge">${scanResult.subfolders.length} subpasta(s)</span>` +
        `<span class="badge">${scanResult.total_files} arquivo(s)</span>` +
        `<span class="badge">${scanResult.total_videos} vídeo(s)</span>` +
        `<span class="badge">${scanResult.total_pdfs} PDF(s)</span>` +
        (scanResult.total_texts ? `<span class="badge">${scanResult.total_texts} texto(s)</span>` : "") +
        (scanResult.total_bytes ? `<span class="badge">${fmtSize(scanResult.total_bytes)}</span>` : "");
    }

    function renderSubfolders() {
      const sel = $("subfolderSelect");
      const q = ($("subfolderFilter").value || "").trim().toLowerCase();
      sel.innerHTML = "";
      if (!scanResult) return;
      if (scanResult.root_direct_files > 0 && (!q || "raiz".includes(q))) {
        const o = document.createElement("option");
        o.value = "__root__";
        o.textContent = `[Arquivos soltos na Raiz] (${scanResult.root_direct_files} arq.)`;
        sel.appendChild(o);
      }
      (scanResult.subfolders || []).forEach((sf) => {
        if (q && !sf.rel_path.toLowerCase().includes(q)) return;
        const indent = sf.depth > 1 ? ("　".repeat(sf.depth - 1) + "↳ ") : "";
        const o = document.createElement("option");
        o.value = sf.id;
        o.dataset.name = sf.name;
        o.textContent = `${indent}${sf.rel_path} (${sf.recursive_files} arq • ${sf.videos} víd • ${sf.pdfs} PDF)`;
        sel.appendChild(o);
      });
      if (sel.options.length > 0 && sel.selectedIndex < 0) sel.selectedIndex = 0;
      onSubfolderChange();
    }

    function onSubfolderChange() {
      const sel = $("subfolderSelect");
      const opt = sel.options[sel.selectedIndex];
      if (opt && opt.dataset.name) {
        $("newTopicName").placeholder = opt.dataset.name;
        if (scopeMode === "subfolder") $("newDestName").placeholder = opt.dataset.name;
      }
      renderDriveEditor();
    }

    function setScope(s) {
      scopeMode = s;
      $("subfolderBox").classList.toggle("hidden", s !== "subfolder");
      const dkSel = $("gdDestKindSelect");
      if (s === "all") {
        dkSel.innerHTML = `
          <option value="forum">Supergrupo com Tópicos (cada subpasta = 1 tópico)</option>
          <option value="channel">Canal (todo o Drive em sequência)</option>
        `;
        setDestKind(destKind === "channel" ? "channel" : "forum");
      } else {
        dkSel.innerHTML = `
          <option value="topic">Tópico em Supergrupo (novo ou existente)</option>
          <option value="channel">Canal (novo ou existente)</option>
        `;
        setDestKind(destKind === "channel" ? "channel" : "topic");
      }
      dkSel.value = destKind;
      renderDriveEditor();
    }

    function setDestKind(k) {
      destKind = k;
      $("forumLayoutBox").classList.toggle("hidden", k === "channel");
      $("topicConfigBox").classList.toggle("hidden", !(scopeMode === "subfolder" && k === "topic"));
      renderDialogsDropdown();
    }

    function setDestMode(m) {
      destMode = m;
      $("createDestBox").classList.toggle("hidden", m !== "create");
      $("existingDestBox").classList.toggle("hidden", m !== "existing");
      toggleTopicMode();
      updateMappingPanelVisibility();
      if (m === "existing") onExistingChatChange();
    }

    function toggleTopicMode() {
      const tm = $("topicModeSelect").value;
      $("newTopicNameBox").classList.toggle("hidden", tm !== "create");
      $("existingTopicBox").classList.toggle("hidden", tm !== "existing" || destMode !== "existing");
    }

    function toggleLocalDir() {
      const only = $("onlyDownload").checked;
      const keep = $("keepLocalCopy").checked;
      $("localDirBox").classList.toggle("hidden", !(only || keep));
      $("destCard").style.opacity = only ? "0.45" : "1";
      updateMappingPanelVisibility();
    }

    // ======================== TABELA DE MAPEAMENTO (DESTINO EXISTENTE) ========================
    function getMappingSourceList() {
      if (!scanResult) return [];
      const rows = [];
      if (scanResult.root_direct_files > 0) {
        rows.push({
          id: "__root__",
          name: scanResult.root_name || "Raiz",
          rel_path: `[Raiz] ${scanResult.root_name || "Arquivos soltos"}`,
          depth: 0,
          files: scanResult.root_direct_files,
          videos: 0,
          pdfs: 0,
          bytes: 0,
        });
      }
      (scanResult.subfolders || []).forEach((sf) => {
        rows.push({
          id: sf.id,
          name: sf.name,
          rel_path: sf.rel_path,
          depth: sf.depth || 1,
          files: sf.recursive_files || 0,
          videos: sf.videos || 0,
          pdfs: sf.pdfs || 0,
          bytes: sf.total_bytes || 0,
        });
      });
      return rows;
    }

    function getDialogMeta(chatId) {
      return allDialogs.find((d) => String(d.id) === String(chatId)) || null;
    }

    async function ensureTopicsForChat(chatId) {
      const key = String(chatId || "");
      if (!key) return [];
      const meta = getDialogMeta(key);
      if (meta && meta.type === "Canal") {
        topicsByChatCache[key] = [];
        return [];
      }
      if (Array.isArray(topicsByChatCache[key])) return topicsByChatCache[key];
      topicsByChatCache[key] = null;
      try {
        const d = await api("/api/organize/topics?source_id=" + encodeURIComponent(key));
        topicsByChatCache[key] = d.topics || [];
      } catch {
        topicsByChatCache[key] = [];
      }
      if (destMode === "existing") renderMappingTable();
      return topicsByChatCache[key];
    }

    function initMappingStateFromScan() {
      const defChatId = $("existingChatSelect").value || (allDialogs[0] ? String(allDialogs[0].id) : "");
      const defMeta = getDialogMeta(defChatId);
      const defIsChannel = defMeta && defMeta.type === "Canal";
      getMappingSourceList().forEach((sf) => {
        if (!gdMappingState[sf.id]) {
          gdMappingState[sf.id] = {
            enabled: sf.depth <= 1,
            dest_chat_id: defChatId,
            dest_kind: defIsChannel ? "channel" : "topic",
            topic_mode: "create",
            target_topic_id: "",
            new_topic_name: sf.name,
          };
        } else if (!gdMappingState[sf.id].dest_chat_id && defChatId) {
          gdMappingState[sf.id].dest_chat_id = defChatId;
          gdMappingState[sf.id].dest_kind = defIsChannel ? "channel" : "topic";
        }
      });
      if (defChatId && !defIsChannel) ensureTopicsForChat(defChatId);
      updateMappingPanelVisibility();
    }

    function updateMappingPanelVisibility() {
      const panel = $("gdMappingPanel");
      if (!panel) return;
      const show = destMode === "existing" && !$("onlyDownload").checked;
      panel.classList.toggle("hidden", !show);
      if (show) {
        initMappingStateFromScan();
        renderMappingTable();
      }
    }

    function renderMappingTable() {
      const tbody = $("gdMapTableBody");
      if (!tbody) return;
      const rows = getMappingSourceList();
      const enabledCount = rows.filter((r) => gdMappingState[r.id] && gdMappingState[r.id].enabled).length;
      if ($("gdMapCountBadge")) {
        $("gdMapCountBadge").textContent = `${enabledCount} de ${rows.length} subpasta(s) selecionada(s)`;
      }
      if (!rows.length) {
        tbody.innerHTML = `<tr><td colspan="4" style="color:var(--text-muted);text-align:center;padding:22px;">Escaneie o link da raiz do Google Drive acima para escolher quais subpastas vão para cada tópico ou canal existente.</td></tr>`;
        return;
      }
      const q = ($("gdMapSearch").value || "").trim().toLowerCase();
      const filtered = q ? rows.filter((r) => (r.rel_path + " " + r.name).toLowerCase().includes(q)) : rows;
      tbody.innerHTML = "";
      filtered.forEach((r) => {
        const st = gdMappingState[r.id] || {
          enabled: false,
          dest_chat_id: $("existingChatSelect").value || "",
          dest_kind: "topic",
          topic_mode: "create",
          target_topic_id: "",
          new_topic_name: r.name,
        };
        gdMappingState[r.id] = st;
        const meta = getDialogMeta(st.dest_chat_id);
        const isChannel = meta ? meta.type === "Canal" : st.dest_kind === "channel";
        st.dest_kind = isChannel ? "channel" : "topic";

        const tr = document.createElement("tr");
        tr.className = st.enabled ? "row-active" : "row-disabled";

        const indent = r.depth > 1 ? ("&nbsp;&nbsp;".repeat(r.depth - 1) + "↳ ") : "📁 ";
        const dialogOpts = allDialogs.map((d) =>
          `<option value="${escHtml(d.id)}" ${String(d.id) === String(st.dest_chat_id) ? "selected" : ""}>[${escHtml(d.type)}] ${escHtml(d.name)}</option>`
        ).join("");

        let topicCellHtml = "";
        if (isChannel) {
          topicCellHtml = `<span class="badge accent">📢 Canal (envio direto)</span>`;
        } else {
          const cachedTopics = topicsByChatCache[String(st.dest_chat_id)];
          if (cachedTopics === undefined && st.dest_chat_id) ensureTopicsForChat(st.dest_chat_id);
          const topicOpts = [
            `<option value="__create__" ${st.topic_mode === "create" ? "selected" : ""}>➕ Criar novo tópico</option>`,
          ];
          if (cachedTopics === null) {
            topicOpts.push(`<option value="" disabled>Carregando tópicos...</option>`);
          } else {
            (cachedTopics || []).forEach((t) => {
              const sel = st.topic_mode === "existing" && String(st.target_topic_id) === String(t.id);
              topicOpts.push(`<option value="${escHtml(t.id)}" ${sel ? "selected" : ""}>🧵 ${escHtml(t.title)} (ID ${t.id})</option>`);
            });
          }
          topicCellHtml = `
            <div class="gd-map-cell-stack">
              <select data-mf="topic">${topicOpts.join("")}</select>
              ${st.topic_mode === "create" ? `<input type="text" data-mf="new_topic_name" value="${escHtml(st.new_topic_name || r.name)}" placeholder="Nome do novo tópico" />` : ""}
            </div>
          `;
        }

        tr.innerHTML = `
          <td style="text-align:center;">
            <input type="checkbox" data-mf="enabled" ${st.enabled ? "checked" : ""} />
          </td>
          <td>
            <div class="gd-map-origin-name">${indent}${escHtml(r.rel_path)}</div>
            <div class="gd-map-origin-meta">${r.files} arq.${r.videos ? ` • ${r.videos} víd.` : ""}${r.pdfs ? ` • ${r.pdfs} PDF` : ""}${r.bytes ? ` • ${fmtSize(r.bytes)}` : ""}</div>
          </td>
          <td>
            <select data-mf="chat">${dialogOpts || '<option value="">Atualize os grupos/canais</option>'}</select>
          </td>
          <td>${topicCellHtml}</td>
        `;

        tr.querySelector("[data-mf='enabled']").onchange = (e) => {
          st.enabled = e.target.checked;
          renderMappingTable();
        };
        tr.querySelector("[data-mf='chat']").onchange = async (e) => {
          st.dest_chat_id = e.target.value;
          const dm = getDialogMeta(st.dest_chat_id);
          st.dest_kind = dm && dm.type === "Canal" ? "channel" : "topic";
          st.target_topic_id = "";
          if (st.dest_kind !== "channel") await ensureTopicsForChat(st.dest_chat_id);
          renderMappingTable();
        };
        const tSel = tr.querySelector("[data-mf='topic']");
        if (tSel) {
          tSel.onchange = (e) => {
            if (e.target.value === "__create__") {
              st.topic_mode = "create";
              st.target_topic_id = "";
            } else {
              st.topic_mode = "existing";
              st.target_topic_id = e.target.value;
            }
            renderMappingTable();
          };
        }
        const nInp = tr.querySelector("[data-mf='new_topic_name']");
        if (nInp) {
          nInp.oninput = (e) => { st.new_topic_name = e.target.value; };
        }
        tbody.appendChild(tr);
      });
    }

    function toggleAllMappingRows() {
      const rows = getMappingSourceList();
      const anyOff = rows.some((r) => !(gdMappingState[r.id] && gdMappingState[r.id].enabled));
      rows.forEach((r) => {
        if (!gdMappingState[r.id]) initMappingStateFromScan();
        gdMappingState[r.id].enabled = anyOff;
      });
      renderMappingTable();
    }

    async function applyMainDestToAllMappings() {
      const cid = $("existingChatSelect").value;
      if (!cid) return notify("Selecione primeiro um Supergrupo ou Canal existente acima.", "error");
      const meta = getDialogMeta(cid);
      const isCh = meta && meta.type === "Canal";
      if (!isCh) await ensureTopicsForChat(cid);
      getMappingSourceList().forEach((r) => {
        if (!gdMappingState[r.id]) initMappingStateFromScan();
        gdMappingState[r.id].dest_chat_id = cid;
        gdMappingState[r.id].dest_kind = isCh ? "channel" : "topic";
      });
      renderMappingTable();
      notify("Destino principal aplicado em todas as subpastas da tabela!");
    }

    function setAllMappingsCreateTopic() {
      getMappingSourceList().forEach((r) => {
        if (!gdMappingState[r.id]) initMappingStateFromScan();
        if (gdMappingState[r.id].dest_kind !== "channel") {
          gdMappingState[r.id].topic_mode = "create";
          gdMappingState[r.id].target_topic_id = "";
          gdMappingState[r.id].new_topic_name = r.name;
        }
      });
      renderMappingTable();
      notify("Todas as subpastas de Supergrupo configuradas para criar tópico próprio!");
    }

    function collectActiveMappings() {
      if (destMode !== "existing" || $("onlyDownload").checked) return [];
      const rows = getMappingSourceList();
      const out = [];
      rows.forEach((r) => {
        const st = gdMappingState[r.id];
        if (!st || !st.enabled || !st.dest_chat_id) return;
        out.push({
          enabled: true,
          subfolder_id: r.id,
          subfolder_name: r.name,
          subfolder_rel_path: r.rel_path,
          dest_chat_id: Number(st.dest_chat_id),
          dest_kind: st.dest_kind === "channel" ? "channel" : "topic",
          topic_mode: st.dest_kind === "channel" ? "none" : (st.topic_mode || "create"),
          target_topic_id: st.topic_mode === "existing" && st.target_topic_id ? Number(st.target_topic_id) : null,
          new_topic_name: (st.new_topic_name || r.name).trim(),
        });
      });
      return out;
    }

    function getDriveFilteredFiles() {
      if (!scanResult || !Array.isArray(scanResult.files)) return [];
      let list = scanResult.files.slice();
      if (scopeMode === "subfolder") {
        const subId = $("subfolderSelect").value;
        if (subId === "__root__") list = list.filter((a) => !a.top_folder);
        else if (subId) list = list.filter((a) => Array.isArray(a.folder_ids) && a.folder_ids.includes(subId));
      }
      const ff = $("fileFilter").value;
      const keepTxt = $("gdSendTxtAsMsg").checked || $("gdMergeTxtMedia").checked;
      if (ff === "video_pdf") list = list.filter((a) => a.is_video || a.is_pdf || (keepTxt && a.is_text));
      else if (ff === "video") list = list.filter((a) => a.is_video || (keepTxt && a.is_text));
      else if (ff === "pdf") list = list.filter((a) => a.is_pdf || (keepTxt && a.is_text));
      return list;
    }

    function renderDriveEditor() {
      const box = $("driveEditorList");
      const list = getDriveFilteredFiles();
      $("driveEditorCount").textContent = `${list.length} item(ns)`;
      if (!list.length) {
        box.innerHTML = `<div style="font-size:12px;color:var(--text-muted);padding:8px;">Nenhum arquivo listado. Escaneie o link do Google Drive acima.</div>`;
        return;
      }
      const q = ($("gdEditorSearch").value || "").trim().toLowerCase();
      const filtered = q ? list.filter((a) => (a.rel_path + " " + a.name).toLowerCase().includes(q)) : list;
      box.innerHTML = "";
      filtered.slice(0, 120).forEach((a) => {
        const ov = driveCustomEdits[a.id] || { enabled: true, text: "", mode: "inherit" };
        const badge = a.is_video ? "VÍDEO" : (a.is_pdf ? "PDF" : (a.is_text ? "MSG .txt" : "ARQ"));
        const div = document.createElement("div");
        div.className = "gd-editor-item" + ((ov.text || "").trim() ? " edited" : "");
        div.innerHTML = `
          <div class="gd-editor-head">
            <div class="row" style="gap:8px;">
              <input type="checkbox" ${ov.enabled !== false ? "checked" : ""} onchange="setDriveItemField('${escHtml(a.id)}','enabled',this.checked)" style="width:auto;" />
              <span class="badge ${a.is_video || a.is_text ? "accent" : ""}">${badge}</span>
              <strong style="font-size:12.5px;">${escHtml(a.name)}</strong>
              <span style="font-size:11px;color:var(--text-muted);">(${escHtml(a.sub_folder || "Raiz")})</span>
            </div>
            <select style="width:auto;padding:4px 8px;font-size:11px;" onchange="setDriveItemField('${escHtml(a.id)}','mode',this.value)">
              <option value="inherit" ${ov.mode === "inherit" ? "selected" : ""}>Herdar global</option>
              <option value="caption" ${ov.mode === "caption" ? "selected" : ""}>Na legenda do .mp4/arq</option>
              <option value="separate_before" ${ov.mode === "separate_before" ? "selected" : ""}>Mensagem separada</option>
              <option value="both" ${ov.mode === "both" ? "selected" : ""}>Mensagem + nome na legenda</option>
            </select>
          </div>
          <textarea placeholder="Texto/legenda personalizada para ${escHtml(stemName(a.name))} (vazio = modelo/preset com respectivo nome)" oninput="setDriveItemField('${escHtml(a.id)}','text',this.value)">${escHtml(ov.text || "")}</textarea>
        `;
        box.appendChild(div);
      });
    }

    function setDriveItemField(fid, field, val) {
      if (!driveCustomEdits[fid]) driveCustomEdits[fid] = { enabled: true, text: "", mode: "inherit" };
      driveCustomEdits[fid][field] = val;
    }

    function aplicarModeloDrive() {
      const tpl = $("gdCustomTemplate").value.trim() || "{icon} **{nome}**";
      const list = getDriveFilteredFiles();
      list.forEach((a, i) => {
        const icon = a.is_video ? "🎬" : (a.is_pdf ? "📄" : (a.is_text ? "💬" : "📎"));
        const rendered = tpl
          .replaceAll("{icon}", icon)
          .replaceAll("{nome}", stemName(a.name))
          .replaceAll("{arquivo}", a.name)
          .replaceAll("{pasta}", a.sub_folder || "Raiz")
          .replaceAll("{indice}", String(i + 1).padStart(2, "0"))
          .replaceAll("{tamanho}", a.size ? fmtSize(a.size) : "");
        if (!driveCustomEdits[a.id]) driveCustomEdits[a.id] = { enabled: true, text: "", mode: "inherit" };
        if (!a.is_text || !driveCustomEdits[a.id].text) driveCustomEdits[a.id].text = rendered;
      });
      renderDriveEditor();
      notify(`Modelo aplicado em ${list.length} item(ns)!`);
    }

    async function carregarTextosDrive() {
      const list = getDriveFilteredFiles().filter((a) => a.is_text);
      if (!list.length) return notify("Nenhum arquivo .txt/.md encontrado no escopo.", "error");
      const btn = $("btnLoadDriveTxts");
      btn.disabled = true;
      btn.textContent = "Lendo .txt...";
      try {
        const d = await api("/api/gdrive/read_text", {
          method: "POST",
          body: JSON.stringify({ file_ids: list.map((a) => a.id) }),
        });
        Object.entries(d.texts || {}).forEach(([fid, txt]) => {
          if (!driveCustomEdits[fid]) driveCustomEdits[fid] = { enabled: true, text: "", mode: "inherit" };
          driveCustomEdits[fid].text = txt;
        });
        renderDriveEditor();
        notify(`${Object.keys(d.texts || {}).length} arquivo(s) .txt/.md carregado(s) para edição!`);
      } catch (e) { notify(e.message, "error"); }
      finally { btn.disabled = false; btn.textContent = "Carregar Textos .txt/.md"; }
    }

    async function carregarDialogs() {
      try {
        const d = await api("/api/dialogs");
        allDialogs = d.dialogs || [];
        renderDialogsDropdown();
      } catch (e) { appendLog("Erro ao carregar grupos/canais: " + e.message, "warn"); }
    }

    function renderDialogsDropdown() {
      const sel = $("existingChatSelect");
      const prev = sel.value;
      sel.innerHTML = "";
      const wantCh = destKind === "channel";
      const filtered = allDialogs.filter((x) => wantCh ? x.type === "Canal" : x.type !== "Canal");
      (filtered.length ? filtered : allDialogs).forEach((x) => {
        const o = document.createElement("option");
        o.value = x.id;
        o.textContent = `[${x.type}] ${x.name}`;
        sel.appendChild(o);
      });
      if (prev) sel.value = prev;
      if (destMode === "existing") {
        onExistingChatChange();
        initMappingStateFromScan();
        renderMappingTable();
      }

      const orgSel = $("orgSourceSelect");
      const prevOrg = orgSel.value;
      orgSel.innerHTML = "";
      allDialogs.forEach((x) => {
        const o = document.createElement("option");
        o.value = x.id;
        o.textContent = `[${x.type}] ${x.name}`;
        orgSel.appendChild(o);
      });
      if (prevOrg) orgSel.value = prevOrg;
      if (allDialogs.length && !prevOrg) carregarTopicosOrigemOrg();
    }

    async function onExistingChatChange() {
      if (!(scopeMode === "subfolder" && destKind === "topic" && destMode === "existing")) return;
      const cid = $("existingChatSelect").value;
      const tsel = $("existingTopicSelect");
      tsel.innerHTML = "<option value=''>Carregando tópicos...</option>";
      if (!cid) return;
      try {
        const d = await api("/api/organize/topics?source_id=" + encodeURIComponent(cid));
        tsel.innerHTML = "";
        (d.topics || []).forEach((t) => {
          const o = document.createElement("option");
          o.value = t.id;
          o.textContent = `${t.title} (ID ${t.id})`;
          tsel.appendChild(o);
        });
        if (!tsel.options.length) tsel.innerHTML = "<option value='1'>Geral (ID 1)</option>";
      } catch { tsel.innerHTML = "<option value='1'>Geral (ID 1)</option>"; }
    }

    async function carregarPresets() {
      try {
        const d = await api("/api/presets");
        const sel = $("presetSelect");
        sel.innerHTML = "";
        (d.presets || []).forEach((p) => {
          const o = document.createElement("option");
          o.value = p.id;
          o.textContent = p.nome || p.id;
          if (p.id === d.active_preset_id) o.selected = true;
          sel.appendChild(o);
        });
      } catch {}
    }

    function montarPayloadDrive() {
      const driveLink = $("driveLink").value.trim();
      if (!driveLink) { notify("Informe o link da pasta raiz do Google Drive.", "error"); return null; }
      const subSel = $("subfolderSelect").value;
      if (scopeMode === "subfolder" && !subSel) { notify("Escaneie o Drive e selecione uma subpasta.", "error"); return null; }
      const subOpt = $("subfolderSelect").options[$("subfolderSelect").selectedIndex];
      const mappings = collectActiveMappings();
      if (destMode === "existing" && !$("onlyDownload").checked && getMappingSourceList().length > 0 && !mappings.length) {
        notify("Marque ao menos uma subpasta de origem na Tabela de Mapeamento.", "error");
        return null;
      }
      return {
        drive_link: driveLink,
        scope: mappings.length ? "all" : scopeMode,
        subfolder_id: !mappings.length && scopeMode === "subfolder" ? subSel : "",
        subfolder_name: !mappings.length && scopeMode === "subfolder" && subOpt ? (subOpt.dataset.name || subOpt.textContent) : "",
        subfolder_mappings: mappings,
        dest_kind: destKind,
        dest_mode: destMode,
        new_dest_name: $("newDestName").value.trim(),
        forum_layout: $("forumLayout").value,
        target_chat_id: destMode === "existing" ? $("existingChatSelect").value : null,
        topic_mode: $("topicModeSelect").value,
        new_topic_name: $("newTopicName").value.trim(),
        target_topic_id: $("existingTopicSelect").value || null,
        file_filter: $("fileFilter").value,
        keep_local_copy: $("keepLocalCopy").checked,
        only_download: $("onlyDownload").checked,
        local_save_dir: $("localSaveDir").value.trim(),
        preset_id: $("presetSelect").value,
        speed_profile: $("speedProfile").value,
        use_bots: $("useBots").checked,
        enable_tables: $("enableTables").checked,
        use_progress_db: $("useProgressDb").checked,
        caption_mode: $("gdCaptionMode").value,
        include_filename: $("gdIncludeFilename").checked,
        send_txt_as_message: $("gdSendTxtAsMsg").checked,
        merge_txt_into_media: $("gdMergeTxtMedia").checked,
        mark_subfolder_before: $("gdMarkSubfolder").checked,
        include_subfolder_hashtag: $("gdSubfolderHashtag").checked,
        subfolder_marker_template: $("gdSubfolderMarkerTpl").value.trim() || "📂 **{subpasta}**",
        subfolder_marker_format: $("gdSubfolderMarkerFmt").value,
        custom_template: $("gdCustomTemplate").value.trim(),
        custom_footer: $("gdCustomFooter").value.trim(),
        custom_block_format: $("gdBlockFormat").value,
        intro_message: $("gdIntroMessage").value.trim(),
        custom_items: driveCustomEdits,
      };
    }

    async function iniciarEnvioDrive() {
      const payload = montarPayloadDrive();
      if (!payload) return;
      try {
        await api("/api/gdrive/start", { method: "POST", body: JSON.stringify(payload) });
        notify("Download & envio do Google Drive iniciado!");
      } catch (e) { notify(e.message, "error"); }
    }

    function renderDriveQueue(q) {
      const box = $("gdQueueList");
      const items = (q && q.items) || [];
      const pend = items.filter((x) => x.status === "pending").length;
      $("gdQueueBadge").textContent = `${items.length} item(ns) • ${pend} pendente(s)`;
      if (!items.length) {
        box.innerHTML = `<div style="font-size:12px;color:var(--text-muted);padding:8px;">Nenhum item na fila.</div>`;
        return;
      }
      const stLabel = { pending: "Aguardando", running: "Enviando...", done: "Concluído", error: "Erro", cancelled: "Cancelado" };
      box.innerHTML = "";
      items.forEach((it, idx) => {
        const div = document.createElement("div");
        div.className = "gd-queue-item " + (it.status || "");
        div.innerHTML = `
          <div class="row" style="gap:8px;flex:1;min-width:200px;">
            <span class="order-idx">${String(idx + 1).padStart(2, "0")}.</span>
            <div>
              <strong style="font-size:12.5px;">${escHtml(it.label)}</strong>
              <div style="font-size:11px;color:var(--text-muted);">${escHtml(it.dest_summary)}${it.error ? " • " + escHtml(it.error) : ""}</div>
            </div>
          </div>
          <div class="row" style="gap:5px;">
            <span class="gd-queue-status ${escHtml(it.status)}">${stLabel[it.status] || it.status}</span>
            ${it.status === "pending" ? `<button class="btn btn-sm" type="button" onclick="moverFilaDrive('${escHtml(it.id)}',-1)">↑</button><button class="btn btn-sm" type="button" onclick="moverFilaDrive('${escHtml(it.id)}',1)">↓</button>` : ""}
            ${it.status !== "running" ? `<button class="btn btn-danger btn-sm" type="button" onclick="removerFilaDrive('${escHtml(it.id)}')">✕</button>` : ""}
          </div>
        `;
        box.appendChild(div);
      });
    }

    async function adicionarNaFilaDrive() {
      const payload = montarPayloadDrive();
      if (!payload) return;
      try {
        const res = await api("/api/gdrive/queue/add", { method: "POST", body: JSON.stringify(payload) });
        renderDriveQueue(res);
        notify("Adicionado à fila do Google Drive!");
      } catch (e) { notify(e.message, "error"); }
    }

    async function moverFilaDrive(id, delta) {
      try { renderDriveQueue(await api("/api/gdrive/queue/move", { method: "POST", body: JSON.stringify({ id, delta }) })); }
      catch (e) { notify(e.message, "error"); }
    }

    async function removerFilaDrive(id) {
      try { renderDriveQueue(await api(`/api/gdrive/queue/${encodeURIComponent(id)}`, { method: "DELETE" })); }
      catch (e) { notify(e.message, "error"); }
    }

    async function limparFilaDrive(onlyFinished) {
      try { renderDriveQueue(await api("/api/gdrive/queue/clear", { method: "POST", body: JSON.stringify({ only_finished: onlyFinished }) })); }
      catch (e) { notify(e.message, "error"); }
    }

    async function executarFilaDrive() {
      try {
        await api("/api/gdrive/queue/start", { method: "POST", body: "{}" });
        notify("Execução da fila do Google Drive iniciada!");
      } catch (e) { notify(e.message, "error"); }
    }

    // ======================== ABA ORGANIZAR (COM EDITOR) ========================
    async function carregarTopicosOrigemOrg() {
      const cid = $("orgSourceSelect").value;
      const tsel = $("orgTopicSelect");
      tsel.innerHTML = '<option value="">Origem completa (todos os tópicos)</option>';
      if (!cid) return;
      try {
        const d = await api("/api/organize/topics?source_id=" + encodeURIComponent(cid));
        (d.topics || []).forEach((t) => {
          const o = document.createElement("option");
          o.value = t.id;
          o.textContent = `${t.title} (ID ${t.id})`;
          tsel.appendChild(o);
        });
      } catch {}
    }

    async function carregarPreviewOrganizar() {
      const cid = $("orgSourceSelect").value;
      if (!cid) return notify("Selecione uma origem no Telegram.", "error");
      const tid = $("orgTopicSelect").value;
      const incTxt = $("orgIncludeText").checked ? "1" : "0";
      const btn = $("btnOrgPreview");
      btn.disabled = true;
      btn.textContent = "Lendo origem...";
      try {
        const d = await api(`/api/organize/preview_items?source_id=${encodeURIComponent(cid)}&topic_id=${encodeURIComponent(tid)}&include_text=${incTxt}`);
        orgPreviewItems = d.items || [];
        orgCustomEdits = {};
        orgPreviewItems.forEach((it) => {
          orgCustomEdits[String(it.msg_id)] = {
            enabled: true,
            text: it.caption_orig || (it.is_text ? it.name : ""),
            mode: "inherit",
          };
        });
        const vids = orgPreviewItems.filter((x) => x.is_video).length;
        const pdfs = orgPreviewItems.filter((x) => x.is_pdf).length;
        const msgs = orgPreviewItems.filter((x) => x.is_text).length;
        const st = $("orgPreviewStats");
        st.classList.remove("hidden");
        st.innerHTML =
          `<span class="badge accent">${escHtml(d.source_title)}</span>` +
          `<span class="badge">${vids} vídeo(s)</span>` +
          `<span class="badge">${pdfs} PDF(s)</span>` +
          `<span class="badge">${msgs} mensagem(ns)</span>`;
        renderOrgEditor();
        notify(`${orgPreviewItems.length} item(ns) carregado(s) para edição!`);
      } catch (e) { notify(e.message, "error"); }
      finally { btn.disabled = false; btn.textContent = "Carregar Aulas & Mensagens"; }
    }

    function renderOrgEditor() {
      const box = $("orgEditorList");
      $("orgEditorCount").textContent = `${orgPreviewItems.length} item(ns)`;
      if (!orgPreviewItems.length) {
        box.innerHTML = `<div style="font-size:12px;color:var(--text-muted);padding:8px;">Nenhum item carregado.</div>`;
        return;
      }
      const q = ($("orgEditorSearch").value || "").trim().toLowerCase();
      const filtered = q
        ? orgPreviewItems.filter((it) => (it.name + " " + (it.file_name || "") + " " + (it.caption_orig || "")).toLowerCase().includes(q))
        : orgPreviewItems;
      box.innerHTML = "";
      filtered.slice(0, 120).forEach((it) => {
        const key = String(it.msg_id);
        const ov = orgCustomEdits[key] || { enabled: true, text: "", mode: "inherit" };
        const badge = it.is_video ? "VÍDEO" : (it.is_text ? "MSG" : "PDF");
        const div = document.createElement("div");
        div.className = "gd-editor-item" + ((ov.text || "").trim() ? " edited" : "");
        div.innerHTML = `
          <div class="gd-editor-head">
            <div class="row" style="gap:8px;">
              <input type="checkbox" ${ov.enabled !== false ? "checked" : ""} onchange="setOrgItemField('${key}','enabled',this.checked)" style="width:auto;" />
              <span class="badge ${it.is_video || it.is_text ? "accent" : ""}">${badge}</span>
              <strong style="font-size:12.5px;">${escHtml(it.file_name || it.name)}</strong>
              <span style="font-size:11px;color:var(--text-muted);">(${escHtml(it.module_title)} • #${it.msg_id})</span>
            </div>
            ${it.is_text ? "" : `
            <select style="width:auto;padding:4px 8px;font-size:11px;" onchange="setOrgItemField('${key}','mode',this.value)">
              <option value="inherit" ${ov.mode === "inherit" ? "selected" : ""}>Herdar global</option>
              <option value="caption" ${ov.mode === "caption" ? "selected" : ""}>Na legenda do .mp4/arq</option>
              <option value="separate_before" ${ov.mode === "separate_before" ? "selected" : ""}>Mensagem separada</option>
              <option value="both" ${ov.mode === "both" ? "selected" : ""}>Mensagem + nome na legenda</option>
            </select>`}
          </div>
          <textarea placeholder="Edite o texto/legenda antes de encaminhar..." oninput="setOrgItemField('${key}','text',this.value)">${escHtml(ov.text || "")}</textarea>
        `;
        box.appendChild(div);
      });
    }

    function setOrgItemField(key, field, val) {
      if (!orgCustomEdits[key]) orgCustomEdits[key] = { enabled: true, text: "", mode: "inherit" };
      orgCustomEdits[key][field] = val;
    }

    function aplicarModeloOrg() {
      const tpl = $("orgCustomTemplate").value.trim() || "{icon} **{nome}**";
      orgPreviewItems.forEach((it, i) => {
        if (it.is_text) return;
        const key = String(it.msg_id);
        const icon = it.is_video ? "🎬" : "📄";
        const rendered = tpl
          .replaceAll("{icon}", icon)
          .replaceAll("{nome}", stemName(it.file_name || it.name))
          .replaceAll("{arquivo}", it.file_name || it.name)
          .replaceAll("{pasta}", it.module_title || "")
          .replaceAll("{indice}", String(i + 1).padStart(2, "0"));
        if (!orgCustomEdits[key]) orgCustomEdits[key] = { enabled: true, text: "", mode: "inherit" };
        orgCustomEdits[key].text = rendered;
      });
      renderOrgEditor();
      notify("Modelo aplicado nos vídeos e PDFs!");
    }

    function toggleOrgVideoCover() {
      $("orgVideoCoverBox").classList.toggle("hidden", !$("orgUseVideoCover").checked);
    }

    function clearOrgVideoCover() {
      $("orgVideoCoverPath").value = "";
      $("orgVideoCoverFile").value = "";
      $("orgVideoCoverUploadMsg").textContent = "";
      $("orgVideoCoverPreview").classList.add("hidden");
    }

    async function uploadOrgVideoCover(inputEl) {
      const f = inputEl.files && inputEl.files[0];
      if (!f) return;
      const btn = $("btnPickOrgVideoCover");
      const msg = $("orgVideoCoverUploadMsg");
      btn.disabled = true;
      msg.textContent = "Processando capa em Full HD...";
      try {
        const fd = new FormData();
        fd.append("file", f);
        const r = await fetch("/api/organize/upload_cover", {
          method: "POST",
          headers: authToken ? { Authorization: "Bearer " + authToken } : {},
          body: fd,
        });
        const data = await r.json();
        if (!r.ok || data.error) throw new Error(data.error || "Falha ao enviar capa");
        $("orgVideoCoverPath").value = data.path;
        $("orgVideoCoverImg").src = URL.createObjectURL(f);
        $("orgVideoCoverName").textContent = data.name || f.name;
        $("orgVideoCoverMeta").textContent = `${data.width}×${data.height} px • ${data.size_kb} KB • JPEG Q98 4:4:4`;
        $("orgVideoCoverPreview").classList.remove("hidden");
        msg.textContent = "Capa HD pronta ✓";
        notify("Nova capa HD preparada (sem download de vídeo)!");
      } catch (e) {
        msg.textContent = "";
        notify(e.message, "error");
      } finally {
        btn.disabled = false;
      }
    }

    function toggleOrgPdfCover() {
      $("orgPdfCoverBox").classList.toggle("hidden", !$("orgUsePdfCover").checked);
    }

    function clearOrgPdfCover() {
      $("orgPdfCoverPath").value = "";
      $("orgPdfCoverFile").value = "";
      $("orgPdfCoverUploadMsg").textContent = "";
      $("orgPdfCoverPreview").classList.add("hidden");
    }

    async function uploadOrgPdfCover(inputEl) {
      const f = inputEl.files && inputEl.files[0];
      if (!f) return;
      const btn = $("btnPickOrgPdfCover");
      const msg = $("orgPdfCoverUploadMsg");
      btn.disabled = true;
      msg.textContent = "Recortando em quadrado 1:1 (320×320 Q98)...";
      try {
        const fd = new FormData();
        fd.append("file", f);
        const r = await fetch("/api/organize/upload_cover?square=1", {
          method: "POST",
          headers: authToken ? { Authorization: "Bearer " + authToken } : {},
          body: fd,
        });
        const data = await r.json();
        if (!r.ok || data.error) throw new Error(data.error || "Falha ao enviar capa de PDF");
        $("orgPdfCoverPath").value = data.path;
        $("orgPdfCoverImg").src = URL.createObjectURL(f);
        $("orgPdfCoverName").textContent = data.name || f.name;
        $("orgPdfCoverMeta").textContent = `${data.width}×${data.height} px (1:1) • ${data.size_kb} KB • JPEG Q98 4:4:4`;
        $("orgPdfCoverPreview").classList.remove("hidden");
        msg.textContent = "Capa quadrada 1:1 pronta ✓";
        notify("Capa quadrada 1:1 para PDFs preparada em máxima qualidade!");
      } catch (e) {
        msg.textContent = "";
        notify(e.message, "error");
      } finally {
        btn.disabled = false;
      }
    }

    async function iniciarOrganizarPersonalizado() {
      const cid = $("orgSourceSelect").value;
      if (!cid) return notify("Selecione uma origem no Telegram.", "error");
      if ($("orgUseVideoCover").checked && !$("orgVideoCoverPath").value.trim()) {
        return notify("Escolha uma imagem ou informe o caminho local da nova capa dos vídeos.", "error");
      }
      if ($("orgUsePdfCover").checked && !$("orgPdfCoverPath").value.trim()) {
        return notify("Escolha uma imagem ou informe o caminho local da capa quadrada dos PDFs.", "error");
      }
      const tid = $("orgTopicSelect").value;
      try {
        await api("/api/organize/start", {
          method: "POST",
          body: JSON.stringify({
            source_id: Number(cid),
            topic_id: tid ? Number(tid) : null,
            scope_mode: tid ? "topic" : "all",
            dest_kind: $("orgDestKind").value,
            new_channel_name: $("orgDestName").value.trim(),
            include_text_messages: $("orgIncludeText").checked,
            caption_mode: $("orgCaptionMode").value,
            include_filename: $("orgIncludeFilename").checked,
            pair_materials: $("orgPairMaterials").checked,
            custom_template: $("orgCustomTemplate").value.trim(),
            custom_footer: $("orgCustomFooter").value.trim(),
            custom_block_format: $("orgBlockFormat").value,
            intro_message: $("orgIntroMessage").value.trim(),
            custom_items: orgCustomEdits,
            video_cover: {
              enabled: $("orgUseVideoCover").checked,
              path: $("orgVideoCoverPath").value.trim(),
            },
            pdf_cover: {
              enabled: $("orgUsePdfCover").checked,
              path: $("orgPdfCoverPath").value.trim(),
            },
            org_style: {
              strip_hashtags: $("orgCleanAll").checked,
              strip_meta: $("orgCleanAll").checked,
              send_lesson_tag: false,
              video_icon: $("orgGdVideoIcon").value,
              pdf_icon: $("orgGdPdfIcon").value,
              separator: $("orgGdSeparator").value,
              video_caption_mode: $("orgCustomTemplate").value.trim() ? "keep_clean" : "template",
              video_caption_template: "{icon} {sep} {nome}",
              video_caption_block_format: $("orgBlockFormat").value || "blockquote",
              pdf_caption_mode: $("orgPdfEmptyCaption").checked ? "empty" : "template",
              pdf_caption_template: "{icon} {sep} {nome}",
              pdf_caption_block_format: $("orgBlockFormat").value || "none",
            },
          }),
        });
        notify("Organização personalizada iniciada!");
      } catch (e) { notify(e.message, "error"); }
    }

    async function pararTarefa() {
      try {
        await api("/api/upload/stop", { method: "POST", body: "{}" });
        notify("Operação encerrada!");
      } catch (e) { notify(e.message, "error"); }
    }

    // ======================== WEBSOCKET & MONITOR ========================
    function appendLog(msg, level = "info") {
      const box = $("consoleLog");
      const div = document.createElement("div");
      div.className = "log-line " + level;
      div.textContent = `[${new Date().toLocaleTimeString()}] ${msg}`;
      box.appendChild(div);
      while (box.childElementCount > MAX_LOG_NODES) box.removeChild(box.firstElementChild);
      box.scrollTop = box.scrollHeight;
    }

    function applyStatus(st) {
      const busy = !!st.running;
      $("btnStart").disabled = busy;
      $("btnStartOrg").disabled = busy;
      if ($("btnRunQueue")) $("btnRunQueue").disabled = busy;
      $("btnStop").disabled = !busy;
      $("btnStopOrg").disabled = !busy;
      $("statPhase").textContent = st.phase || "Aguardando";
      $("statSpeed").textContent = `${Number(st.speed_mb || 0).toFixed(2)} MB/s`;
      $("statCounts").textContent = `${(st.done || 0) + (st.skipped || 0)} / ${st.total || 0} (falhas: ${st.failed || 0})`;
      $("statCurrentFile").textContent = st.current_file || "Pronto para iniciar";
      $("progressBar").style.width = `${st.file_pct || 0}%`;
    }

    function connectWS() {
      if (!authToken) return;
      if (ws) { try { ws.close(); } catch {} }
      const proto = location.protocol === "https:" ? "wss" : "ws";
      ws = new WebSocket(`${proto}://${location.host}/ws?token=${encodeURIComponent(authToken)}`);
      ws.onmessage = (ev) => {
        const packet = JSON.parse(ev.data);
        if (packet.type === "status") applyStatus(packet.data);
        else if (packet.type === "log") appendLog(packet.data.msg, packet.data.level);
        else if (packet.type === "gdrive_queue") renderDriveQueue(packet.data);
        else if (packet.type === "dialogs_refresh") carregarDialogs();
        else if (packet.type === "logs_init") {
          $("consoleLog").innerHTML = "";
          packet.data.slice(-MAX_LOG_NODES).forEach((l) => appendLog(l.msg, l.level));
        }
      };
      ws.onclose = () => { setTimeout(() => { if (authToken) connectWS(); }, 2500); };
    }

    async function carregarTudo() {
      const authSt = await verificarContaInicial();
      if (!authToken || (authSt && !authSt.unlocked)) {
        $("gateView").classList.remove("hidden");
        $("appView").classList.add("hidden");
        return;
      }
      $("gateView").classList.add("hidden");
      $("appView").classList.remove("hidden");
      try {
        await Promise.all([carregarStatusDrive(), carregarDialogs(), carregarPresets()]);
        connectWS();
      } catch {}
    }

    // ======================== ATUALIZAÇÃO & TUTORIAL LOCAL ========================

    let lastVersionInfo = null;

    function renderVersionUI(info) {
      if (!info) return;
      lastVersionInfo = info;
      const cur = info.current_version || "2.5.0";
      const lat = info.latest_version || cur;
      const hasUpd = !!info.update_available;
      const dismissed = !!info.is_dismissed;

      document.querySelectorAll(".version-pill").forEach((pill) => {
        const lbl = pill.querySelector(".version-label");
        if (lbl) lbl.textContent = hasUpd ? `v${cur} → v${lat}` : `v${cur}`;
        pill.classList.toggle("has-update", hasUpd);
      });

      const banner = $("updateBanner");
      if (banner) {
        if (hasUpd && !dismissed) {
          banner.classList.remove("hidden");
          $("updateBannerTitle").textContent = `Nova versão disponível: v${lat} (você está na v${cur})`;
          const firstNote = (info.notes && info.notes[0]) ? info.notes[0] : "Atualize o seu script local para receber as novidades e melhorias.";
          $("updateBannerSub").textContent = firstNote;
          const dl = $("updateBannerDownload");
          const url = info.download_url || info.release_url || "";
          if (dl) {
            if (url) { dl.href = url; dl.classList.remove("hidden"); }
            else { dl.classList.add("hidden"); }
          }
        } else {
          banner.classList.add("hidden");
        }
      }

      if ($("updCurrentVer")) $("updCurrentVer").textContent = `v${cur}`;
      if ($("updCurrentDate")) $("updCurrentDate").textContent = info.release_date ? `Lançamento: ${info.release_date}` : "";
      if ($("updLatestVer")) $("updLatestVer").textContent = `v${lat}`;
      if ($("updCheckUrlInput") && document.activeElement !== $("updCheckUrlInput")) {
        $("updCheckUrlInput").value = info.check_url || "";
      }

      const stEl = $("updStatusText");
      if (stEl) {
        if (info.error) stEl.textContent = info.error;
        else if (hasUpd) stEl.textContent = `Nova atualização disponível${info.latest_release_date ? " (" + info.latest_release_date + ")" : ""}!`;
        else if (!info.configured) stEl.textContent = "Configure um repositório GitHub ou version.json abaixo para checagem automática.";
        else stEl.textContent = "Seu script local está atualizado ✓";
      }

      const dlBtn = $("updModalDownloadBtn");
      if (dlBtn) {
        if (info.download_url) { dlBtn.href = info.download_url; dlBtn.classList.remove("hidden"); }
        else dlBtn.classList.add("hidden");
      }
      const relBtn = $("updModalReleaseBtn");
      if (relBtn) {
        if (info.release_url) { relBtn.href = info.release_url; relBtn.classList.remove("hidden"); }
        else relBtn.classList.add("hidden");
      }

      const notes = (hasUpd && info.notes && info.notes.length) ? info.notes : (info.current_notes || []);
      const notesTitle = $("updNotesTitle");
      if (notesTitle) notesTitle.textContent = hasUpd ? `Novidades da v${lat}` : `Recursos da sua versão atual (v${cur})`;
      const notesList = $("updNotesList");
      if (notesList) {
        notesList.innerHTML = notes.map((n) => `<li>${escHtml(n)}</li>`).join("") || "<li>Sem notas adicionais.</li>";
      }
    }

    async function checkAppVersion(force = false) {
      const btn = $("btnCheckUpdateNow");
      if (btn && force) { btn.disabled = true; btn.textContent = "Verificando..."; }
      try {
        const r = await fetch(`/api/version/check?force=${force ? "1" : "0"}`);
        if (!r.ok) return;
        const data = await r.json();
        renderVersionUI(data);
        if (force) {
          if (data.error) notify(data.error, "error");
          else if (data.update_available) notify(`Nova versão v${data.latest_version} disponível!`);
          else if (!data.configured) notify("Informe o link do repositório GitHub ou version.json para checar online.");
          else notify(`Script local atualizado (v${data.current_version})!`);
        }
      } catch (e) {
        if (force) notify("Falha ao verificar atualizações.", "error");
      } finally {
        if (btn && force) { btn.disabled = false; btn.textContent = "🔄 Verificar Agora"; }
      }
    }

    function openUpdateModal() {
      const m = $("updateModal");
      if (!m) return;
      m.classList.remove("hidden");
      if (!lastVersionInfo) checkAppVersion(false);
    }

    function closeUpdateModal() {
      const m = $("updateModal");
      if (m) m.classList.add("hidden");
    }

    async function dismissUpdateBanner() {
      const b = $("updateBanner");
      if (b) b.classList.add("hidden");
      if (lastVersionInfo && lastVersionInfo.latest_version && authToken) {
        try {
          await api("/api/version/config", {
            method: "POST",
            body: JSON.stringify({ dismissed_version: lastVersionInfo.latest_version }),
          });
        } catch {}
      }
    }

    async function saveUpdateCheckUrl() {
      if (!authToken) {
        notify("Desbloqueie o painel primeiro para salvar a URL de atualização.", "error");
        return;
      }
      const url = ($("updCheckUrlInput").value || "").trim();
      const btn = $("btnSaveUpdateUrl");
      if (btn) { btn.disabled = true; btn.textContent = "Salvando..."; }
      try {
        const res = await api("/api/version/config", {
          method: "POST",
          body: JSON.stringify({ check_url: url, dismissed_version: "", check_now: true }),
        });
        if (res.version) renderVersionUI(res.version);
        if (res.version && res.version.error) notify(res.version.error, "error");
        else if (res.version && res.version.update_available) notify(`Nova versão v${res.version.latest_version} encontrada!`);
        else notify("Configuração de atualização salva!");
      } catch (e) {
        notify(e.message, "error");
      } finally {
        if (btn) { btn.disabled = false; btn.textContent = "Salvar & Checar"; }
      }
    }

    async function copyTutorialCmd(cmd) {
      try {
        await navigator.clipboard.writeText(cmd);
        notify(`Comando copiado: ${cmd}`);
      } catch {
        const ta = document.createElement("textarea");
        ta.value = cmd;
        document.body.appendChild(ta);
        ta.select();
        document.execCommand("copy");
        ta.remove();
        notify(`Comando copiado: ${cmd}`);
      }
    }

    initTelegramEditors();
    updateEcoUI();
    carregarTudo();
    checkAppVersion(false);
  </script>
</body>
</html>

"""


async def handle_gdrive_page(request: web.Request):
    gd_path = STATIC_DIR / "gdrive.html"
    if gd_path.is_file():
        return web.FileResponse(gd_path, headers={"Cache-Control": "no-store"})
    return web.Response(
        text=GDRIVE_PAGE_HTML,
        content_type="text/html",
        charset="utf-8",
        headers={"Cache-Control": "no-store"},
    )


@exigir_auth
async def handle_gdrive_status(request: web.Request):
    gcfg = _gdrive_obter_config(state.cfg)
    gdrive = GoogleDriveClient(state.cfg)
    modo = gdrive.modo_atual()
    user_info = None
    if modo == "oauth":
        try:
            async with aiohttp.ClientSession() as session:
                user_info = await gdrive.obter_usuario_oauth(session)
        except Exception:
            user_info = None

    last_scan_resumo = None
    if state.gdrive_last_scan:
        sc = state.gdrive_last_scan
        last_scan_resumo = {
            "root_id": sc["root_id"],
            "root_name": sc["root_name"],
            "auth_mode": sc["auth_mode"],
            "total_files": sc["total_files"],
            "total_bytes": sc["total_bytes"],
            "total_videos": sc["total_videos"],
            "total_pdfs": sc["total_pdfs"],
            "total_texts": sc.get("total_texts", 0),
            "root_direct_files": sc["root_direct_files"],
            "subfolders": sc["subfolders"],
            "files": [
                {
                    "id": a["id"],
                    "name": a["name"],
                    "rel_path": a["rel_path"],
                    "ext": a["ext"],
                    "size": a["size"],
                    "is_video": a["is_video"],
                    "is_pdf": a["is_pdf"],
                    "is_text": a.get("is_text", False),
                    "folder_ids": a["folder_ids"],
                    "top_folder": a["top_folder"],
                    "parent_folder": a.get("parent_folder") or a["sub_folder"],
                    "sub_folder": a["sub_folder"],
                }
                for a in (sc.get("all_files") or [])
            ],
        }

    return web.json_response(
        {
            "mode": modo,
            "has_oauth_client": bool(gcfg.get("client_id") and gcfg.get("client_secret")),
            "client_id": gcfg.get("client_id") or "",
            "has_api_key": bool((gcfg.get("api_key") or "").strip()),
            "redirect_uri": gcfg.get("redirect_uri")
            or "http://127.0.0.1:8080/api/gdrive/oauth/callback",
            "user": user_info,
            "telegram_account": state.account_info,
            "last_scan": last_scan_resumo,
            "queue": _resumo_fila_gdrive(),
        }
    )


@exigir_auth
async def handle_gdrive_config(request: web.Request):
    try:
        body = await request.json()
        gcfg = dict(state.cfg.get("gdrive") or {})

        creds_raw = str(body.get("credentials_json") or "").strip()
        if creds_raw:
            parsed = json.loads(creds_raw)
            cid, csec, ruri = _gdrive_extrair_credenciais_json(parsed)
            if not cid or not csec:
                return web.json_response(
                    {"error": "credentials.json inválido: client_id ou client_secret ausente."},
                    status=400,
                )
            gcfg["client_id"] = cid
            gcfg["client_secret"] = csec
            if ruri:
                gcfg["redirect_uri"] = ruri

        if body.get("client_id"):
            gcfg["client_id"] = str(body["client_id"]).strip()
        if body.get("client_secret"):
            gcfg["client_secret"] = str(body["client_secret"]).strip()
        if "api_key" in body and body["api_key"] != "":
            gcfg["api_key"] = str(body["api_key"]).strip()
        if body.get("clear_api_key"):
            gcfg["api_key"] = ""
        if not gcfg.get("redirect_uri"):
            gcfg["redirect_uri"] = "http://127.0.0.1:8080/api/gdrive/oauth/callback"

        state.cfg["gdrive"] = gcfg
        salvar_config(state.cfg)
        return web.json_response({"ok": True})
    except Exception as e:
        return web.json_response({"error": str(e)}, status=400)


@exigir_auth
async def handle_gdrive_oauth_start(request: web.Request):
    gcfg = _gdrive_obter_config(state.cfg)
    cid = (gcfg.get("client_id") or "").strip()
    csec = (gcfg.get("client_secret") or "").strip()
    if not cid or not csec:
        return web.json_response(
            {
                "error": "Configure Client ID e Client Secret (ou cole o credentials.json) antes de conectar sua conta Google."
            },
            status=400,
        )
    redirect_uri = f"{request.scheme}://{request.host}/api/gdrive/oauth/callback"
    gcfg["redirect_uri"] = redirect_uri
    state.cfg["gdrive"] = gcfg
    salvar_config(state.cfg)

    csrf_state = secrets.token_urlsafe(24)
    agora = time.time()
    # Limpa estados expirados (> 15 min)
    state.gdrive_oauth_states = {
        k: v for k, v in state.gdrive_oauth_states.items() if agora - v < 900
    }
    state.gdrive_oauth_states[csrf_state] = agora

    auth_params = {
        "client_id": cid,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": GDRIVE_SCOPES,
        "access_type": "offline",
        "prompt": "consent",
        "state": csrf_state,
    }
    auth_url = "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(auth_params)
    return web.json_response({"auth_url": auth_url, "redirect_uri": redirect_uri})


async def handle_gdrive_oauth_callback(request: web.Request):
    err = request.query.get("error")
    if err:
        return web.Response(
            text=f"<h3>Autorização Google cancelada: {_html.escape(err)}</h3>",
            content_type="text/html",
            charset="utf-8",
            status=400,
        )
    code = request.query.get("code", "").strip()
    st_val = request.query.get("state", "").strip()
    if not code or not st_val or st_val not in state.gdrive_oauth_states:
        return web.Response(
            text="<h3>Estado OAuth2 inválido ou expirado. Tente conectar novamente pelo painel.</h3>",
            content_type="text/html",
            charset="utf-8",
            status=400,
        )
    state.gdrive_oauth_states.pop(st_val, None)

    gcfg = _gdrive_obter_config(state.cfg)
    payload = {
        "code": code,
        "client_id": (gcfg.get("client_id") or "").strip(),
        "client_secret": (gcfg.get("client_secret") or "").strip(),
        "redirect_uri": gcfg.get("redirect_uri")
        or f"{request.scheme}://{request.host}/api/gdrive/oauth/callback",
        "grant_type": "authorization_code",
    }
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(
                GoogleDriveClient.TOKEN_URL,
                data=payload,
                timeout=aiohttp.ClientTimeout(total=30),
            ) as resp:
                data = await resp.json(content_type=None)
                if resp.status != 200 or not data.get("access_token"):
                    msg_e = data.get("error_description") or data.get("error") or f"HTTP {resp.status}"
                    raise RuntimeError(msg_e)
                tok_antigo = _gdrive_carregar_token()
                novo_tok = {
                    "access_token": data["access_token"],
                    "refresh_token": data.get("refresh_token") or tok_antigo.get("refresh_token") or "",
                    "expires_at": time.time() + int(data.get("expires_in", 3600)),
                    "scope": data.get("scope", GDRIVE_SCOPES),
                }
                _gdrive_salvar_token(novo_tok)
                state.log("Conta Google Drive conectada via OAuth2 com sucesso!", "ok")
    except Exception as e:
        return web.Response(
            text=f"<h3>Erro ao concluir login Google Drive: {_html.escape(str(e))}</h3>",
            content_type="text/html",
            charset="utf-8",
            status=400,
        )

    return web.Response(
        text=(
            "<!DOCTYPE html><html><body style='background:#0b1020;color:#e6edf8;font-family:sans-serif;text-align:center;padding:40px;'>"
            "<h2>✅ Google Drive conectado!</h2>"
            "<p>Você já pode fechar esta janela e voltar ao painel.</p>"
            "<script>try{if(window.opener)window.opener.postMessage('gdrive_oauth_ok','*');}catch(e){} setTimeout(()=>window.close(),1200);</script>"
            "</body></html>"
        ),
        content_type="text/html",
        charset="utf-8",
    )


@exigir_auth
async def handle_gdrive_oauth_disconnect(request: web.Request):
    _gdrive_remover_token()
    state.gdrive_last_scan = None
    return web.json_response({"ok": True})


@exigir_auth
async def handle_gdrive_scan(request: web.Request):
    try:
        body = await request.json()
        drive_link = str(body.get("drive_link") or "").strip()
        root_id, resource_key = extrair_gdrive_id_e_chave(drive_link)
        gdrive = GoogleDriveClient(state.cfg)
        scan_data = await gdrive.escanear_arvore(
            root_id, resource_key=resource_key, log_fn=state.log
        )
        state.gdrive_last_scan = scan_data
        return web.json_response(
            {
                "root_id": scan_data["root_id"],
                "root_name": scan_data["root_name"],
                "auth_mode": scan_data["auth_mode"],
                "total_files": scan_data["total_files"],
                "total_bytes": scan_data["total_bytes"],
                "total_videos": scan_data["total_videos"],
                "total_pdfs": scan_data["total_pdfs"],
                "total_texts": scan_data.get("total_texts", 0),
                "root_direct_files": scan_data["root_direct_files"],
                "subfolders": scan_data["subfolders"],
                "files": [
                    {
                        "id": a["id"],
                        "name": a["name"],
                        "rel_path": a["rel_path"],
                        "ext": a["ext"],
                        "size": a["size"],
                        "is_video": a["is_video"],
                        "is_pdf": a["is_pdf"],
                        "is_text": a.get("is_text", False),
                        "folder_ids": a["folder_ids"],
                        "top_folder": a["top_folder"],
                        "parent_folder": a.get("parent_folder") or a["sub_folder"],
                        "sub_folder": a["sub_folder"],
                    }
                    for a in (scan_data.get("all_files") or [])
                ],
            }
        )
    except Exception as e:
        logging.exception("Erro ao escanear Google Drive")
        return web.json_response({"error": str(e)}, status=400)


@exigir_auth
async def handle_gdrive_read_text(request: web.Request):
    """Lê o conteúdo de arquivos .txt/.md do Drive escaneado para o usuário editar antes de enviar."""
    try:
        body = await request.json()
        want_ids = {str(x) for x in (body.get("file_ids") or [])}
        sc = state.gdrive_last_scan
        if not sc:
            return web.json_response({"error": "Escaneie a pasta do Google Drive primeiro."}, status=400)
        gdrive = GoogleDriveClient(state.cfg)
        alvos = [
            a
            for a in (sc.get("all_files") or [])
            if a.get("is_text") and (not want_ids or a["id"] in want_ids)
        ][:30]
        textos: Dict[str, str] = {}
        dl_timeout = aiohttp.ClientTimeout(total=None, sock_connect=20, sock_read=60)
        async with aiohttp.ClientSession(timeout=dl_timeout) as session:
            for a in alvos:
                try:
                    textos[a["id"]] = await gdrive.ler_texto_arquivo(session, a)
                except Exception as e_r:
                    textos[a["id"]] = f"[Erro ao ler {a['name']}: {e_r}]"
        return web.json_response({"texts": textos})
    except Exception as e:
        return web.json_response({"error": str(e)}, status=400)


@exigir_auth
async def handle_organize_preview_items(request: web.Request):
    """Retorna os itens (vídeos .mp4, PDFs e mensagens de texto) na ordem real para edição antes de encaminhar."""
    try:
        src_id = int(request.query.get("source_id", "0"))
        topic_raw = request.query.get("topic_id")
        topic_id = (
            int(topic_raw)
            if (
                topic_raw
                and str(topic_raw).strip().lower() not in {"", "all", "none", "null"}
            )
            else None
        )
        include_text = str(request.query.get("include_text", "1")).strip().lower() in {
            "1",
            "true",
            "yes",
            "sim",
        }
        client = await state.garantir_user_client()
        source_chat, modulos, ignorados = await coletar_modulos_origem(
            client,
            src_id,
            topic_id=topic_id,
            only_pdf_mp4=True,
            include_text_messages=include_text,
        )
        itens_flat = []
        for m in modulos:
            for it in m["items"]:
                itens_flat.append(
                    {
                        "msg_id": it["msg_id"],
                        "module_key": m["key"],
                        "module_title": m["title"],
                        "name": it["name"],
                        "file_name": it.get("file_name") or "",
                        "is_video": bool(it.get("is_video")),
                        "is_pdf": bool(it.get("is_pdf")),
                        "is_text": bool(it.get("is_text")),
                        "kind": it.get("kind") or "",
                        "caption_orig": it.get("caption_orig") or "",
                    }
                )
        return web.json_response(
            {
                "source_title": getattr(source_chat, "title", str(src_id)),
                "modules_count": len(modulos),
                "total_items": len(itens_flat),
                "ignored": ignorados,
                "items": itens_flat,
            }
        )
    except Exception as e:
        logging.exception("Erro em handle_organize_preview_items")
        return web.json_response({"error": str(e)}, status=400)


@exigir_auth
async def handle_gdrive_start(request: web.Request):
    if state.upload_task and not state.upload_task.done():
        return web.json_response(
            {"error": "Já existe uma tarefa em andamento."}, status=409
        )
    params = await request.json()
    try:
        extrair_gdrive_id_e_chave(str(params.get("drive_link") or ""))
    except Exception as e:
        return web.json_response({"error": str(e)}, status=400)

    state.cancel_event.clear()
    state.active_run_id += 1
    run_id = state.active_run_id
    state.upload_task = asyncio.create_task(executar_tarefa_gdrive(params, run_id))
    return web.json_response({"started": True, "run_id": run_id})


async def handle_account_avatar(request: web.Request):
    """Serve a foto de perfil em cache da conta Telegram conectada para uso como ícone na entrada e na topbar."""
    av = state._avatar_path
    if (not av or not av.is_file()) and state.account_info and state.account_info.get("id"):
        cand = SESSIONS_DIR / f"avatar_{state.account_info['id']}.jpg"
        if cand.is_file():
            av = cand
            state._avatar_path = cand
    if av and av.is_file():
        return web.FileResponse(av, headers={"Cache-Control": "no-store"})
    return web.Response(status=404, text="No avatar")


@exigir_auth
async def handle_gdrive_queue_get(request: web.Request):
    return web.json_response(_resumo_fila_gdrive())


@exigir_auth
async def handle_gdrive_queue_add(request: web.Request):
    try:
        params = await request.json()
        link = str(params.get("drive_link") or "").strip()
        root_id, _ = extrair_gdrive_id_e_chave(link)
        scope = str(params.get("scope") or "all").strip().lower()
        sub_name = str(params.get("subfolder_name") or "").strip()
        if not sub_name and scope == "subfolder" and state.gdrive_last_scan:
            sub_id = str(params.get("subfolder_id") or "")
            for sf in state.gdrive_last_scan.get("subfolders") or []:
                if sf["id"] == sub_id:
                    sub_name = sf["rel_path"]
                    break
        root_label = (
            state.gdrive_last_scan["root_name"]
            if (state.gdrive_last_scan and state.gdrive_last_scan.get("root_id") == root_id)
            else f"Drive {root_id[:10]}"
        )
        origem_lbl = sub_name if (scope == "subfolder" and sub_name) else f"{root_label} (Todo o Drive)"
        dest_kind = str(params.get("dest_kind") or "forum").strip().lower()
        dest_mode = str(params.get("dest_mode") or "create").strip().lower()
        only_dl = bool(params.get("only_download", False))
        raw_maps = params.get("subfolder_mappings") or []
        active_maps = [m for m in raw_maps if isinstance(m, dict) and m.get("enabled", True) is not False]
        if only_dl:
            dest_summary = "Apenas Download Local"
        elif dest_mode == "existing" and active_maps:
            origem_lbl = root_label
            dest_summary = f"Tabela de Mapeamento ({len(active_maps)} subpasta(s) → tópicos/canais)"
        else:
            dk_txt = {"forum": "Supergrupo Fórum", "topic": "Tópico", "channel": "Canal"}.get(dest_kind, dest_kind)
            nome_d = str(params.get("new_dest_name") or "").strip()
            dest_summary = f"{dk_txt} ({'Novo' if dest_mode == 'create' else 'Existente'}{': ' + nome_d if nome_d else ''})"

        item = {
            "id": f"gdq_{secrets.token_hex(4)}",
            "label": str(params.get("queue_label") or f"{origem_lbl} → {dest_summary}")[:140],
            "drive_link": link,
            "scope": scope,
            "subfolder_name": sub_name,
            "dest_summary": dest_summary,
            "status": "pending",
            "error": "",
            "added_at": time.time(),
            "params": params,
        }
        state.gdrive_queue.append(item)
        res = _resumo_fila_gdrive()
        state.emit("gdrive_queue", res, force=True)
        state.log(f"Adicionado à fila do Google Drive: {item['label']}", "info")
        return web.json_response(res)
    except Exception as e:
        return web.json_response({"error": str(e)}, status=400)


@exigir_auth
async def handle_gdrive_queue_move(request: web.Request):
    body = await request.json()
    qid = str(body.get("id") or "")
    delta = int(body.get("delta") or 0)
    idx = next((i for i, x in enumerate(state.gdrive_queue) if x["id"] == qid), -1)
    dest = idx + delta
    if idx >= 0 and 0 <= dest < len(state.gdrive_queue):
        if state.gdrive_queue[idx]["status"] != "running" and state.gdrive_queue[dest]["status"] != "running":
            state.gdrive_queue[idx], state.gdrive_queue[dest] = (
                state.gdrive_queue[dest],
                state.gdrive_queue[idx],
            )
    res = _resumo_fila_gdrive()
    state.emit("gdrive_queue", res, force=True)
    return web.json_response(res)


@exigir_auth
async def handle_gdrive_queue_delete(request: web.Request):
    qid = request.match_info["qid"]
    state.gdrive_queue = [
        x for x in state.gdrive_queue if not (x["id"] == qid and x["status"] != "running")
    ]
    res = _resumo_fila_gdrive()
    state.emit("gdrive_queue", res, force=True)
    return web.json_response(res)


@exigir_auth
async def handle_gdrive_queue_clear(request: web.Request):
    body = await request.json() if request.can_read_body else {}
    only_done = bool((body or {}).get("only_finished", False))
    if only_done:
        state.gdrive_queue = [
            x for x in state.gdrive_queue if x["status"] in ("pending", "running")
        ]
    else:
        state.gdrive_queue = [x for x in state.gdrive_queue if x["status"] == "running"]
    res = _resumo_fila_gdrive()
    state.emit("gdrive_queue", res, force=True)
    return web.json_response(res)


@exigir_auth
async def handle_gdrive_queue_start(request: web.Request):
    if state.upload_task and not state.upload_task.done():
        return web.json_response(
            {"error": "Já existe uma tarefa em andamento."}, status=409
        )
    pendentes = [x for x in state.gdrive_queue if x["status"] == "pending"]
    if not pendentes:
        return web.json_response(
            {"error": "A fila do Google Drive não possui itens pendentes."}, status=400
        )
    state.cancel_event.clear()
    state.active_run_id += 1
    run_id = state.active_run_id
    state.upload_task = asyncio.create_task(executar_fila_gdrive(run_id))
    return web.json_response({"started": True, "run_id": run_id, "pending": len(pendentes)})


async def handle_ws(request: web.Request):
    tok = request.query.get("token", "")
    if not tok or tok not in state.tokens:
        return web.Response(status=401, text="Unauthorized")

    ws = web.WebSocketResponse(heartbeat=25.0)
    await ws.prepare(request)
    state.ws_clients.add(ws)

    try:
        await ws.send_str(
            json.dumps({"type": "logs_init", "data": state.logs[-100:]}, ensure_ascii=False)
        )
        await ws.send_str(
            json.dumps({"type": "status", "data": state.upload_status}, ensure_ascii=False)
        )
        await ws.send_str(
            json.dumps({"type": "gdrive_queue", "data": _resumo_fila_gdrive()}, ensure_ascii=False)
        )
        async for _ in ws:
            pass
    except asyncio.CancelledError:
        pass
    finally:
        state.ws_clients.discard(ws)
    return ws


# ======================== VERIFICAÇÃO DE ATUALIZAÇÕES ========================


def _parse_semver(v: str) -> Tuple[int, ...]:
    s = (v or "").strip()
    if s.startswith(("v", "V")):
        s = s[1:]
    nums = [int(x) for x in re.findall(r"\d+", s)[:4]]
    return tuple(nums) if nums else (0,)


def _versao_eh_mais_nova(remota: str, local: str) -> bool:
    rem = _parse_semver(remota)
    loc = _parse_semver(local)
    n = max(len(rem), len(loc))
    rem_pad = rem + (0,) * (n - len(rem))
    loc_pad = loc + (0,) * (n - len(loc))
    return rem_pad > loc_pad


def _normalizar_urls_update(raw_url: str) -> List[Tuple[str, str]]:
    u = (raw_url or "").strip()
    if not u:
        return []
    m_repo = re.match(
        r"^(?:https?://github\.com/)?([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git|/.*)?$",
        u,
    )
    if m_repo and (u.startswith(("http://github.com/", "https://github.com/")) or "://" not in u):
        owner, repo = m_repo.group(1), m_repo.group(2)
        if not u.endswith(".json"):
            return [
                ("github_release", f"https://api.github.com/repos/{owner}/{repo}/releases/latest"),
                ("json", f"https://raw.githubusercontent.com/{owner}/{repo}/main/version.json"),
                ("json", f"https://raw.githubusercontent.com/{owner}/{repo}/master/version.json"),
            ]
    if u.startswith(("http://", "https://")):
        return [("json", u)]
    return []


def _parse_payload_update(kind: str, data: dict) -> Optional[dict]:
    if not isinstance(data, dict):
        return None
    if kind == "github_release":
        ver = str(data.get("tag_name") or data.get("name") or "").strip().lstrip("vV")
        if not ver:
            return None
        body = str(data.get("body") or "").strip()
        notes = [ln.strip("-•* \t") for ln in body.splitlines() if ln.strip()][:8]
        return {
            "latest_version": ver,
            "latest_release_date": str(data.get("published_at") or "")[:10],
            "download_url": str(data.get("zipball_url") or data.get("html_url") or ""),
            "release_url": str(data.get("html_url") or ""),
            "notes": notes,
        }
    ver = str(data.get("version") or data.get("latest_version") or data.get("tag_name") or "").strip().lstrip("vV")
    if not ver:
        return None
    raw_notes = data.get("notes") or data.get("changelog") or []
    if isinstance(raw_notes, str):
        notes = [ln.strip("-•* \t") for ln in raw_notes.splitlines() if ln.strip()][:8]
    elif isinstance(raw_notes, list):
        notes = [str(x).strip() for x in raw_notes if str(x).strip()][:8]
    else:
        notes = []
    return {
        "latest_version": ver,
        "latest_release_date": str(data.get("release_date") or "")[:10],
        "download_url": str(data.get("download_url") or data.get("release_url") or ""),
        "release_url": str(data.get("release_url") or data.get("download_url") or ""),
        "notes": notes,
    }


async def verificar_atualizacao_remota(force: bool = False) -> dict:
    upd_cfg = state.cfg.get("update") if isinstance(state.cfg.get("update"), dict) else {}
    check_url = str(upd_cfg.get("check_url") or APP_DEFAULT_UPDATE_URL or "").strip()
    auto_check = bool(upd_cfg.get("auto_check", True))
    dismissed = str(upd_cfg.get("dismissed_version") or "").strip().lstrip("vV")

    agora = time.time()
    if (
        not force
        and state._update_cache is not None
        and state._update_cache_url == check_url
        and (agora - state._update_cache_ts) < 1800
    ):
        cached = dict(state._update_cache)
        cached["dismissed_version"] = dismissed
        cached["is_dismissed"] = bool(dismissed and cached.get("latest_version") == dismissed)
        cached["auto_check"] = auto_check
        return cached

    resp = {
        "current_version": APP_VERSION,
        "release_date": APP_RELEASE_DATE,
        "current_notes": APP_CHANGELOG,
        "check_url": check_url,
        "auto_check": auto_check,
        "dismissed_version": dismissed,
        "configured": bool(check_url),
        "update_available": False,
        "is_dismissed": False,
        "latest_version": APP_VERSION,
        "latest_release_date": APP_RELEASE_DATE,
        "download_url": "",
        "release_url": "",
        "notes": [],
        "checked_at": int(agora),
        "error": "",
    }

    if not check_url:
        state._update_cache = dict(resp)
        state._update_cache_ts = agora
        state._update_cache_url = check_url
        return resp

    alvos = _normalizar_urls_update(check_url)
    if not alvos:
        resp["error"] = "URL de atualização inválida. Use um link https://... ou usuario/repositorio do GitHub."
        return resp

    ultimo_erro = ""
    timeout = aiohttp.ClientTimeout(total=8)
    headers = {
        "User-Agent": f"TelegramUploaderPro/{APP_VERSION}",
        "Accept": "application/json, text/plain, */*",
    }
    try:
        async with aiohttp.ClientSession(timeout=timeout, headers=headers) as sess:
            for kind, target_url in alvos:
                try:
                    async with sess.get(target_url) as r:
                        if r.status != 200:
                            ultimo_erro = f"HTTP {r.status} em {target_url}"
                            continue
                        txt = await r.text()
                        data = json.loads(txt)
                        parsed = _parse_payload_update(kind, data)
                        if parsed:
                            resp.update(parsed)
                            resp["update_available"] = _versao_eh_mais_nova(
                                parsed["latest_version"], APP_VERSION
                            )
                            resp["is_dismissed"] = bool(
                                dismissed and parsed["latest_version"] == dismissed
                            )
                            resp["error"] = ""
                            ultimo_erro = ""
                            break
                except Exception as e:
                    ultimo_erro = str(e)
    except Exception as e:
        ultimo_erro = str(e)

    if ultimo_erro and resp["latest_version"] == APP_VERSION and not resp["release_url"]:
        resp["error"] = f"Não foi possível consultar atualizações ({ultimo_erro})."

    state._update_cache = dict(resp)
    state._update_cache_ts = agora
    state._update_cache_url = check_url
    return resp


async def handle_version_check(request: web.Request):
    force = request.query.get("force", "0") in ("1", "true", "yes")
    res = await verificar_atualizacao_remota(force=force)
    return web.json_response(res)


@exigir_auth
async def handle_version_config(request: web.Request):
    body = await request.json()
    upd = state.cfg.get("update") if isinstance(state.cfg.get("update"), dict) else {}
    if "check_url" in body:
        upd["check_url"] = str(body.get("check_url") or "").strip()
    if "auto_check" in body:
        upd["auto_check"] = bool(body.get("auto_check"))
    if "dismissed_version" in body:
        upd["dismissed_version"] = str(body.get("dismissed_version") or "").strip().lstrip("vV")
    state.cfg["update"] = upd
    salvar_config(state.cfg)
    state._update_cache = None
    state._update_cache_ts = 0.0
    if body.get("check_now"):
        res = await verificar_atualizacao_remota(force=True)
        return web.json_response({"ok": True, "version": res})
    return web.json_response({"ok": True, "update": upd})


# ======================== INICIALIZAÇÃO DO SERVIDOR ========================


async def on_shutdown(app: web.Application):
    state.cancel_event.set()
    if state.upload_task and not state.upload_task.done():
        state.upload_task.cancel()
        try:
            await asyncio.wait_for(state.upload_task, timeout=2.0)
        except Exception:
            pass
    for t in list(state._bg_tasks):
        if not t.done():
            t.cancel()
    if state._bg_tasks:
        await asyncio.gather(*list(state._bg_tasks), return_exceptions=True)
    for ws in list(state.ws_clients):
        try:
            await ws.close()
        except Exception:
            pass
    if state.user_client and getattr(state.user_client, "is_connected", False):
        try:
            await asyncio.wait_for(state.user_client.stop(), timeout=2.0)
        except Exception:
            pass


def criar_app() -> web.Application:
    app = web.Application(client_max_size=16 * 1024 * 1024)

    async def on_startup(_app):
        state._main_loop = asyncio.get_running_loop()

    app.on_startup.append(on_startup)
    app.on_shutdown.append(on_shutdown)

    app.router.add_get("/", handle_index)
    app.router.add_get("/style.css", handle_css)
    app.router.add_get("/ws", handle_ws)

    app.router.add_get("/api/version/check", handle_version_check)
    app.router.add_post("/api/version/config", handle_version_config)

    app.router.add_get("/api/auth/status", handle_auth_status)
    app.router.add_post("/api/auth/send_code", handle_send_code)
    app.router.add_post("/api/auth/verify_code", handle_verify_code)
    app.router.add_post("/api/auth/verify_password", handle_verify_password)
    app.router.add_post("/api/auth/unlock", handle_unlock)
    app.router.add_post("/api/auth/logout", handle_logout)

    app.router.add_get("/api/account/avatar", handle_account_avatar)
    app.router.add_post("/api/account/ghost", handle_ghost)
    app.router.add_get("/api/progress/stats", handle_progress_stats)
    app.router.add_post("/api/progress/clear", handle_progress_clear)

    app.router.add_get("/api/presets", handle_presets_get)
    app.router.add_post("/api/presets", handle_presets_save)
    app.router.add_post("/api/presets/select", handle_presets_select)
    app.router.add_delete("/api/presets/{pid}", handle_presets_delete)

    app.router.add_get("/api/bots", handle_bots_get)
    app.router.add_post("/api/bots", handle_bots_add)
    app.router.add_put("/api/bots/{idx}", handle_bots_update)
    app.router.add_delete("/api/bots/{idx}", handle_bots_delete)

    app.router.add_get("/api/dialogs", handle_dialogs)
    app.router.add_post("/api/scan", handle_scan_local)
    app.router.add_post("/api/upload/check_remote", handle_check_remote)
    app.router.add_post("/api/upload/start", handle_upload_start)
    app.router.add_post("/api/upload/stop", handle_upload_stop)

    app.router.add_get("/api/organize/topics", handle_organize_topics)
    app.router.add_get("/api/organize/modules", handle_organize_modules)
    app.router.add_get("/api/organize/preview_items", handle_organize_preview_items)
    app.router.add_post("/api/organize/upload_cover", handle_organize_upload_cover)
    app.router.add_post("/api/organize/start", handle_organize_start)

    app.router.add_get("/gdrive", handle_gdrive_page)
    app.router.add_get("/api/gdrive/status", handle_gdrive_status)
    app.router.add_post("/api/gdrive/config", handle_gdrive_config)
    app.router.add_post("/api/gdrive/oauth/start", handle_gdrive_oauth_start)
    app.router.add_get("/api/gdrive/oauth/callback", handle_gdrive_oauth_callback)
    app.router.add_post("/api/gdrive/oauth/disconnect", handle_gdrive_oauth_disconnect)
    app.router.add_post("/api/gdrive/scan", handle_gdrive_scan)
    app.router.add_post("/api/gdrive/read_text", handle_gdrive_read_text)
    app.router.add_post("/api/gdrive/start", handle_gdrive_start)
    app.router.add_get("/api/gdrive/queue", handle_gdrive_queue_get)
    app.router.add_post("/api/gdrive/queue/add", handle_gdrive_queue_add)
    app.router.add_post("/api/gdrive/queue/move", handle_gdrive_queue_move)
    app.router.add_delete("/api/gdrive/queue/{qid}", handle_gdrive_queue_delete)
    app.router.add_post("/api/gdrive/queue/clear", handle_gdrive_queue_clear)
    app.router.add_post("/api/gdrive/queue/start", handle_gdrive_queue_start)

    return app


if __name__ == "__main__":
    print("✕ Telegram Uploader Pro (Pyrogram) — rodando em http://127.0.0.1:8080")
    web.run_app(criar_app(), host="127.0.0.1", port=8080)
