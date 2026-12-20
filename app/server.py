"""Aplicação FastAPI, endpoints REST, WebSocket e arquivos estáticos do Thrudheim."""

import base64
import json
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from app.config import CUSTOM_BG_FILE, STATIC_DIR, detect_bg_image
from app.engine import ThrudheimEngine
from app.schemas import (
    BgPayload,
    CheckAuthPayload,
    CreateChatPayload,
    InspectPayload,
    JobPayload,
    JoinChatPayload,
    LinkCommunityPayload,
    SendCodePayload,
    Verify2FAPayload,
    VerifyCodePayload,
)

engine = ThrudheimEngine()


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    if engine.client:
        try:
            await engine.client.disconnect()
        except Exception:
            pass


app = FastAPI(title="Thrudheim", lifespan=lifespan)


@app.middleware("http")
async def no_cache_ui_middleware(request, call_next):
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
    return response


if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
async def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/bg")
async def get_bg():
    img = detect_bg_image()
    if not img:
        return Response(status_code=404)
    return FileResponse(img)


@app.post("/api/bg")
async def upload_bg(payload: BgPayload):
    if "," not in payload.data_url:
        raise HTTPException(400, "Imagem inválida")
    _, b64 = payload.data_url.split(",", 1)
    CUSTOM_BG_FILE.write_bytes(base64.b64decode(b64))
    await engine.push_state()
    return {"ok": True}


@app.get("/api/status")
async def api_status():
    return engine.snapshot()


# ── Auth Endpoints ────────────────────────────────────────────────────────────


@app.post("/api/auth/check")
async def api_auth_check(payload: CheckAuthPayload):
    try:
        return await engine.check_existing_session(
            payload.api_id, payload.api_hash, payload.session_name
        )
    except Exception as e:
        raise HTTPException(400, str(e))


@app.post("/api/auth/send_code")
async def api_auth_send_code(payload: SendCodePayload):
    try:
        return await engine.send_login_code(
            payload.api_id, payload.api_hash, payload.session_name, payload.phone
        )
    except Exception as e:
        raise HTTPException(400, str(e))


@app.post("/api/auth/verify_code")
async def api_auth_verify_code(payload: VerifyCodePayload):
    return await engine.verify_login_code(payload.code)


@app.post("/api/auth/verify_2fa")
async def api_auth_verify_2fa(payload: Verify2FAPayload):
    return await engine.verify_2fa(payload.password)


@app.post("/api/auth/logout")
async def api_auth_logout(full: bool = False):
    await engine.disconnect_session(full_logout=full)
    return {"ok": True}


# ── Dialogs & Topics ──────────────────────────────────────────────────────────


@app.get("/api/dialogs")
async def api_dialogs(force: bool = False):
    try:
        dialogs = await engine.fetch_dialogs(force=force)
        return {"dialogs": dialogs, "communities": engine.communities_cache}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(400, str(e))


@app.post("/api/chats/inspect")
async def api_inspect_chat(payload: InspectPayload):
    try:
        return await engine.inspect_chat(payload.ref, auto_join=payload.auto_join)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(400, str(e))


@app.post("/api/chats/join")
async def api_join_chat(payload: JoinChatPayload):
    try:
        return await engine.join_chat(payload.ref)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(400, str(e))


@app.post("/api/chats/create")
async def api_create_chat(payload: CreateChatPayload):
    try:
        return await engine.create_destination_chat(
            title=payload.title,
            kind=payload.kind,
            about=payload.about,
            community_id=payload.community_id,
            community_visibility=payload.community_visibility,
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(400, str(e))


@app.post("/api/chats/link_community")
async def api_link_community(payload: LinkCommunityPayload):
    try:
        return await engine.link_chat_to_community(
            community_id=payload.community_id,
            target_id=payload.target_id,
            visibility=payload.visibility,
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(400, str(e))


# ── Queue Endpoints ───────────────────────────────────────────────────────────


@app.post("/api/queue/add")
async def api_queue_add(payload: JobPayload):
    engine._require_auth()
    if not payload.origin.strip() or not payload.destination.strip():
        raise HTTPException(400, "Selecione Origem e Destino.")
    job = engine.create_job(payload.model_dump())
    await engine.log(f"➕ Na fila: {job['name']} ({job['route_summary']})", "info")
    await engine.push_state()
    return {"job": job}


@app.post("/api/queue/start")
async def api_queue_start():
    await engine.start_queue()
    return {"ok": True}


@app.post("/api/queue/pause")
async def api_queue_pause():
    await engine.toggle_pause()
    return {"paused": engine.paused}


@app.post("/api/queue/stop")
async def api_queue_stop():
    await engine.stop_queue()
    return {"ok": True}


@app.post("/api/queue/{job_id}/move/{direction}")
async def api_queue_move(job_id: str, direction: str):
    idx = next((i for i, j in enumerate(engine.queue) if j["id"] == job_id), None)
    if idx is None:
        raise HTTPException(404, "Job não encontrado")
    new_idx = idx - 1 if direction == "up" else idx + 1
    if 0 <= new_idx < len(engine.queue):
        engine.queue[idx], engine.queue[new_idx] = (
            engine.queue[new_idx],
            engine.queue[idx],
        )
        engine._save_queue()
        await engine.push_state()
    return {"ok": True}


@app.post("/api/queue/{job_id}/action/{action}")
async def api_job_action(job_id: str, action: str):
    job = engine.get_job(job_id)
    if not job:
        raise HTTPException(404, "Job não encontrado")

    if action == "requeue":
        job["status"] = "queued"
        job["last_error"] = ""
        engine._save_queue()
        await engine.push_state()
        return {"ok": True}
    elif action == "cancel":
        if engine.active_job_id == job_id:
            engine.cancel_current_job = True
        else:
            job["status"] = "cancelled"
            engine._save_queue()
            await engine.push_state()
        return {"ok": True}
    elif action == "reset":
        for p in (
            engine._job_ckpt_path(job_id),
            engine._job_map_path(job_id),
            engine._job_err_path(job_id),
            engine._job_index_path(job_id),
        ):
            p.unlink(missing_ok=True)
        job["status"] = "queued"
        job["restricted_mode"] = False
        job["last_error"] = ""
        job["progress"].update(
            {
                "done": 0,
                "copied": 0,
                "fallback": 0,
                "skipped": 0,
                "errors": 0,
                "eta": "--",
            }
        )
        engine._save_queue()
        await engine.push_state()
        return {"ok": True}
    elif action == "fix_icons":
        return await engine.fix_job_icons(job_id)
    elif action == "reprocess_errors":
        return await engine.reprocess_job_errors(job_id)

    raise HTTPException(400, "Ação inválida")


@app.delete("/api/queue/{job_id}")
async def api_queue_delete(job_id: str):
    if engine.active_job_id == job_id:
        raise HTTPException(400, "Cancele ou pare a operação antes de remover.")
    engine.queue = [j for j in engine.queue if j["id"] != job_id]
    engine._save_queue()
    for p in (
        engine._job_ckpt_path(job_id),
        engine._job_map_path(job_id),
        engine._job_err_path(job_id),
        engine._job_index_path(job_id),
    ):
        p.unlink(missing_ok=True)
    await engine.push_state()
    return {"ok": True}


@app.websocket("/ws/logs")
async def ws_endpoint(ws: WebSocket):
    await ws.accept()
    engine.ws_clients.add(ws)
    try:
        await ws.send_text(
            json.dumps({"type": "init", "state": engine.snapshot(), "logs": engine.logs})
        )
        while True:
            await ws.receive_text()
    except (WebSocketDisconnect, Exception):
        engine.ws_clients.discard(ws)
