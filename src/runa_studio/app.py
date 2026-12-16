"""FastAPI-приложение студии «Руна»."""

from __future__ import annotations

import base64
import binascii
import logging
import mimetypes
import re
import shutil
import subprocess
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

import soundfile as sf
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__, audio as audio_utils, db, dialogue, director, importer
from .config import (
    APP_NAME,
    APP_SUBTITLE,
    APP_VERSION,
    MAX_VOICE_REFERENCE_SECONDS,
    MAX_VOICE_UPLOAD_BYTES,
)
from .engine import EngineError, VoxCPMEngine
from .paths import abs_data, data_dir, data_subdir, media_url, rel_data, web_dir
from .services import JobManager
from .styles import style_infos
from .textproc import DIRECTIVE_RE

log = logging.getLogger(__name__)

engine = VoxCPMEngine()
manager = JobManager(engine)


@asynccontextmanager
async def lifespan(app: FastAPI):
    data_subdir("cache", "chunks")
    data_subdir("previews")
    data_subdir("tmp")
    db.init_db()
    recovered = db.recover_interrupted_jobs()
    if recovered:
        log.warning("Помечено прерванных задач: %s", recovered)
    manager.start()
    engine.start_warmup()
    try:
        yield
    finally:
        manager.stop()


app = FastAPI(
    title=APP_NAME,
    version=APP_VERSION,
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


@app.middleware("http")
async def local_csrf_guard(request: Request, call_next):
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        # Заголовок заставляет браузер делать CORS-preflight для сторонних
        # сайтов; наш сервер его не разрешает. Простые CSRF-запросы без
        # заголовка отклоняются.
        if request.headers.get("x-runa-studio") != "1":
            return JSONResponse(
                status_code=403,
                content={"detail": "Недопустимый запрос: отсутствует служебный заголовок."},
            )
    return await call_next(request)


@app.exception_handler(db.NotFoundError)
async def not_found_handler(request: Request, exc: db.NotFoundError):
    return JSONResponse(status_code=404, content={"detail": str(exc)})


@app.exception_handler(db.ConflictError)
async def conflict_handler(request: Request, exc: db.ConflictError):
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.exception_handler(ValueError)
async def value_error_handler(request: Request, exc: ValueError):
    return JSONResponse(status_code=400, content={"detail": str(exc)})


# ------------------------------------------------------------------ models


class ProjectIn(BaseModel):
    title: str
    author: str = ""
    description: str = ""


class ProjectPatch(BaseModel):
    title: str | None = None
    author: str | None = None
    description: str | None = None


class ChapterPatch(BaseModel):
    title: str | None = None
    text: str | None = None
    voice_id: int | None = None
    style_key: str | None = None
    style_custom: str | None = None
    normalize_text: bool | None = None


class ReorderIn(BaseModel):
    chapter_ids: list[int]


class PreviewIn(BaseModel):
    text: str
    voice_id: int
    style_key: str = "neutral"
    style_custom: str = ""
    normalize: bool = True
    chapter_id: int | None = None


class ExportIn(BaseModel):
    format: Literal["wav", "mp3", "m4b", "zip"] = "mp3"


class VoiceIn(BaseModel):
    name: str
    kind: Literal["design", "clone"] = "design"
    description: str = ""
    sample_text: str = ""
    audio_base64: str | None = None
    consent: bool = False


class VoicePatch(BaseModel):
    name: str | None = None
    description: str | None = None
    sample_text: str | None = None


class ImportIn(BaseModel):
    filename: str
    content_base64: str
    split_mode: Literal["auto", "single"] = "auto"
    title: str = ""
    author: str = ""
    description: str = ""


class DialogueApplyIn(BaseModel):
    assignments: dict[str, int | None] = Field(default_factory=dict)


class DirectorIn(BaseModel):
    hint: str = ""


class DirectorApplyIn(BaseModel):
    text: str


class BatchRenderIn(BaseModel):
    project_ids: list[int]


class BatchExportIn(BaseModel):
    project_ids: list[int]
    format: Literal["wav", "mp3", "m4b", "zip"] = "mp3"


# ------------------------------------------------------------------ status / static


@app.get("/api/status")
def api_status() -> dict[str, Any]:
    engine_info = engine.status()
    return {
        "app": APP_NAME,
        "subtitle": APP_SUBTITLE,
        "version": __version__,
        "engine": engine_info,
        "director": director.ollama_status(),
        "ffmpeg": audio_utils.ffmpeg_available(),
        "styles": style_infos(),
        "active_jobs": db.list_jobs(limit=20, active_only=True),
        "preset_ready": all(
            voice["has_reference"]
            for voice in db.list_voices()
            if voice["kind"] == "preset"
        ),
    }


@app.get("/api/styles")
def api_styles() -> list[dict[str, Any]]:
    return style_infos()


# ------------------------------------------------------------------ import


@app.post("/api/import")
def api_import(payload: ImportIn) -> dict[str, Any]:
    try:
        content = base64.b64decode(payload.content_base64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("Некорректные данные файла") from exc
    project = importer.import_book(
        content,
        payload.filename,
        split_mode=payload.split_mode,
        title=payload.title,
        author=payload.author,
        description=payload.description,
    )
    return project


# ------------------------------------------------------------------ projects


@app.get("/api/projects")
def api_projects() -> list[dict[str, Any]]:
    return db.list_projects()


@app.post("/api/projects")
def api_create_project(payload: ProjectIn) -> dict[str, Any]:
    return db.create_project(payload.title, payload.author, payload.description)


@app.get("/api/projects/{project_id}")
def api_project(project_id: int) -> dict[str, Any]:
    return db.get_project(project_id)


@app.patch("/api/projects/{project_id}")
def api_update_project(project_id: int, payload: ProjectPatch) -> dict[str, Any]:
    return db.update_project(
        project_id, **payload.model_dump(exclude_unset=True, exclude_none=True)
    )


@app.delete("/api/projects/{project_id}")
def api_delete_project(project_id: int) -> dict[str, Any]:
    db.delete_project(project_id)
    return {"ok": True}


@app.post("/api/projects/{project_id}/chapters")
def api_create_chapter(project_id: int) -> dict[str, Any]:
    return db.create_chapter(project_id)


@app.post("/api/projects/{project_id}/reorder")
def api_reorder(project_id: int, payload: ReorderIn) -> dict[str, Any]:
    return db.reorder_chapters(project_id, payload.chapter_ids)


@app.post("/api/projects/{project_id}/render")
def api_render_book(project_id: int) -> dict[str, Any]:
    project = db.get_project(project_id)
    job = manager.submit(
        "render_book",
        {"project_id": project_id},
        project_id=project_id,
    )
    return job


@app.post("/api/projects/{project_id}/export")
def api_export_project(project_id: int, payload: ExportIn) -> dict[str, Any]:
    db.get_project(project_id)
    job = manager.submit(
        "export",
        {"project_id": project_id, "format": payload.format},
        project_id=project_id,
    )
    return job


@app.post("/api/batch/render")
def api_batch_render(payload: BatchRenderIn) -> dict[str, Any]:
    project_ids = [int(item) for item in payload.project_ids]
    if not project_ids:
        raise ValueError("Выберите хотя бы одну книгу")
    return manager.submit("render_batch", {"project_ids": project_ids})


@app.post("/api/batch/export")
def api_batch_export(payload: BatchExportIn) -> dict[str, Any]:
    project_ids = [int(item) for item in payload.project_ids]
    if not project_ids:
        raise ValueError("Выберите хотя бы одну книгу")
    return manager.submit(
        "export_batch",
        {"project_ids": project_ids, "format": payload.format},
    )


# ------------------------------------------------------------------ chapters


@app.patch("/api/chapters/{chapter_id}")
def api_update_chapter(chapter_id: int, payload: ChapterPatch) -> dict[str, Any]:
    fields = payload.model_dump(exclude_unset=True)
    if "voice_id" in fields and fields["voice_id"] is None:
        raise ValueError("Голос не может быть пустым")
    return db.update_chapter(
        chapter_id,
        **{key: value for key, value in fields.items() if value is not None},
    )


@app.delete("/api/chapters/{chapter_id}")
def api_delete_chapter(chapter_id: int) -> dict[str, Any]:
    db.delete_chapter(chapter_id)
    return {"ok": True}


@app.post("/api/chapters/{chapter_id}/render")
def api_render_chapter(chapter_id: int) -> dict[str, Any]:
    chapter = db.get_chapter_raw(chapter_id)
    job = manager.submit(
        "render_chapter",
        {"chapter_id": chapter_id},
        project_id=int(chapter["project_id"]),
        chapter_id=chapter_id,
    )
    return job


@app.post("/api/chapters/{chapter_id}/dialogues/analyze")
def api_dialogue_analyze(chapter_id: int) -> dict[str, Any]:
    chapter = db.get_chapter_raw(chapter_id)
    result = dialogue.analyze_text(str(chapter.get("text") or ""))
    result["chapter_id"] = chapter_id
    return result


@app.post("/api/chapters/{chapter_id}/dialogues/apply")
def api_dialogue_apply(chapter_id: int, payload: DialogueApplyIn) -> dict[str, Any]:
    chapter = db.get_chapter_raw(chapter_id)
    text = str(chapter.get("text") or "")
    analysis = dialogue.analyze_text(text)
    if int(analysis["dialogue_count"]) <= 0:
        raise ValueError("В главе не найдено реплик для разметки")
    voice_id = chapter.get("voice_id")
    if voice_id is None:
        raise ValueError("Сначала выберите основной голос главы")
    primary = db.get_voice_raw(int(voice_id))
    if primary is None:
        raise ValueError("Основной голос главы не найден")
    voices = db.list_voices()
    voice_names = {int(voice["id"]): voice["name"] for voice in voices}
    new_text, marker_count = dialogue.apply_voice_markers(
        text,
        assignments=payload.assignments,
        voice_names=voice_names,
        primary_voice_id=int(voice_id),
        primary_voice_name=primary["name"],
    )
    if new_text != text:
        db.snapshot_chapter_text(chapter_id, "Разметка диалогов")
        db.update_chapter(chapter_id, text=new_text)
    return {
        "chapter": db.get_chapter(chapter_id),
        "voice_markers": marker_count,
    }


@app.post("/api/chapters/{chapter_id}/director")
def api_director(chapter_id: int, payload: DirectorIn) -> dict[str, Any]:
    chapter = db.get_chapter_raw(chapter_id)
    if not str(chapter.get("text") or "").strip():
        raise ValueError("Глава пуста — нечего режиссировать")
    return manager.submit(
        "director",
        {"chapter_id": chapter_id, "hint": payload.hint},
        project_id=int(chapter["project_id"]),
        chapter_id=chapter_id,
    )


@app.post("/api/chapters/{chapter_id}/director/apply")
def api_director_apply(chapter_id: int, payload: DirectorApplyIn) -> dict[str, Any]:
    chapter = db.get_chapter_raw(chapter_id)
    current = str(chapter.get("text") or "")
    proposed = payload.text
    if not proposed.strip():
        raise ValueError("Пустой текст")

    def plain(value: str) -> str:
        return re.sub(r"\s+", "", DIRECTIVE_RE.sub("", value))

    if plain(current) != plain(proposed):
        raise ValueError(
            "Текст главы изменился после запуска авторежиссёра — запустите его снова."
        )
    if proposed != current:
        db.snapshot_chapter_text(chapter_id, "Авторежиссёр")
        db.update_chapter(chapter_id, text=proposed)
    return db.get_chapter(chapter_id)


@app.post("/api/chapters/{chapter_id}/restore")
def api_restore_chapter(chapter_id: int) -> dict[str, Any]:
    return db.restore_latest_chapter_version(chapter_id)


# ------------------------------------------------------------------ preview / jobs


@app.post("/api/preview")
def api_preview(payload: PreviewIn) -> dict[str, Any]:
    if not payload.text.strip():
        raise ValueError("Пустой текст предпросмотра")
    job = manager.submit(
        "preview",
        payload.model_dump(),
        voice_id=payload.voice_id,
        chapter_id=payload.chapter_id,
    )
    return job


@app.get("/api/jobs")
def api_jobs(
    limit: int = Query(default=20, ge=1, le=100),
    active_only: bool = False,
) -> list[dict[str, Any]]:
    return db.list_jobs(limit=limit, active_only=active_only)


@app.get("/api/jobs/{job_id}")
def api_job(job_id: str) -> dict[str, Any]:
    return db.get_job(job_id)


@app.post("/api/jobs/{job_id}/cancel")
def api_cancel_job(job_id: str) -> dict[str, Any]:
    manager.cancel(job_id)
    return db.get_job(job_id)


# ------------------------------------------------------------------ voices


def _decode_voice_audio(raw_base64: str) -> bytes:
    try:
        data = base64.b64decode(raw_base64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("Некорректные данные аудио") from exc
    if not data:
        raise ValueError("Пустой аудиофайл")
    if len(data) > MAX_VOICE_UPLOAD_BYTES:
        raise ValueError("Аудиофайл слишком большой (максимум 30 МБ)")
    return data


def _save_clone_reference(voice_id: int, raw_bytes: bytes) -> str:
    voice_dir = data_subdir("voices", str(voice_id))
    upload_path = voice_dir / "upload.bin"
    upload_path.write_bytes(raw_bytes)
    target = voice_dir / "reference.wav"
    tmp = voice_dir / "reference.tmp.wav"
    try:
        ffmpeg = audio_utils.find_ffmpeg()
        converted = False
        if ffmpeg:
            result = subprocess.run(
                [
                    ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                    "-i", str(upload_path),
                    "-ac", "1", "-ar", "24000",
                    "-t", str(MAX_VOICE_REFERENCE_SECONDS),
                    str(tmp),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
                check=False,
            )
            converted = result.returncode == 0 and tmp.exists()
        if not converted:
            try:
                data, rate = sf.read(str(upload_path), dtype="float32", always_2d=True)
            except Exception as exc:
                raise ValueError(
                    "Не удалось прочитать аудио. Установите ffmpeg или загрузите WAV."
                ) from exc
            mono = data.mean(axis=1)
            max_frames = int(MAX_VOICE_REFERENCE_SECONDS * rate)
            mono = mono[:max_frames]
            audio_utils.write_wav(tmp, mono, rate)
        info = sf.info(str(tmp))
        if info.frames <= 0 or info.frames / max(1, info.samplerate) < 0.8:
            raise ValueError("Слишком короткая запись — нужно минимум около секунды речи")
        tmp.replace(target)
    finally:
        upload_path.unlink(missing_ok=True)
        tmp.unlink(missing_ok=True)
    relative = rel_data(target)
    db.set_voice_reference(voice_id, reference_path=relative, preview_path=relative)
    return relative


@app.get("/api/voices")
def api_voices() -> list[dict[str, Any]]:
    return db.list_voices()


@app.post("/api/voices")
def api_create_voice(payload: VoiceIn) -> dict[str, Any]:
    name = payload.name.strip()
    if not name:
        raise ValueError("Укажите имя голоса")
    if payload.kind == "design":
        description = payload.description.strip()
        if not description:
            raise ValueError("Опишите голос: тембр, возраст, характер")
        sample_text = payload.sample_text.strip() or (
            "Здравствуйте. Меня зовут " + name + ". Я буду рассказывать вам эту историю."
        )
        voice = db.create_voice(
            name,
            kind="design",
            description=description,
            sample_text=sample_text,
        )
        job = manager.submit(
            "design_voice",
            {"voice_id": voice["id"]},
            voice_id=int(voice["id"]),
        )
        return {"voice": voice, "job": job}
    if payload.kind == "clone":
        if not payload.consent:
            raise ValueError(
                "Подтвердите, что у вас есть право использовать этот голос"
            )
        if not payload.audio_base64:
            raise ValueError("Загрузите аудиофайл для клонирования")
        raw = _decode_voice_audio(payload.audio_base64)
        voice = db.create_voice(
            name,
            kind="clone",
            description=payload.description.strip(),
            sample_text=payload.sample_text.strip(),
            consent=True,
        )
        try:
            _save_clone_reference(int(voice["id"]), raw)
        except Exception:
            try:
                db.delete_voice(int(voice["id"]))
            except Exception:
                pass
            raise
        return {"voice": db.get_voice(int(voice["id"])), "job": None}
    raise ValueError("Неизвестный тип голоса")


@app.patch("/api/voices/{voice_id}")
def api_update_voice(voice_id: int, payload: VoicePatch) -> dict[str, Any]:
    return db.update_voice(
        voice_id, **payload.model_dump(exclude_unset=True, exclude_none=True)
    )


@app.delete("/api/voices/{voice_id}")
def api_delete_voice(voice_id: int) -> dict[str, Any]:
    db.delete_voice(voice_id)
    return {"ok": True}


# ------------------------------------------------------------------ audio files


@app.get("/api/audio/{relative_path:path}")
def api_audio(relative_path: str) -> FileResponse:
    if Path(relative_path).suffix.lower() not in {".wav", ".mp3", ".m4b", ".zip"}:
        raise HTTPException(status_code=404, detail="Файл не найден")
    root = data_dir()
    candidate = (root / relative_path).resolve()
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Файл не найден") from exc
    if not candidate.is_file():
        raise HTTPException(status_code=404, detail="Файл не найден")
    media_type = mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
    return FileResponse(candidate, media_type=media_type)


# ------------------------------------------------------------------ SPA


@app.get("/favicon.ico")
def favicon():
    icon = web_dir() / "favicon.ico"
    if icon.is_file():
        return FileResponse(icon, media_type="image/x-icon")
    return Response(status_code=204)


if web_dir().is_dir():
    app.mount("/static", StaticFiles(directory=str(web_dir())), name="static")


@app.get("/")
def index():
    html = web_dir() / "index.html"
    if not html.is_file():
        raise HTTPException(status_code=500, detail="Веб-интерфейс не найден")
    return FileResponse(html, media_type="text/html")
