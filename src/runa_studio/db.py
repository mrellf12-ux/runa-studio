"""SQLite-хранилище проектов, глав, голосов и задач."""

from __future__ import annotations

import json
import shutil
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .paths import abs_data, data_dir, media_url, rel_data
from .presets import PRESET_VOICES
from .styles import DEFAULT_STYLE_KEY, style_label
from .textproc import chapter_render_hash, voice_tokens


class NotFoundError(LookupError):
    pass


class ConflictError(RuntimeError):
    pass


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _connect() -> sqlite3.Connection:
    path = data_dir() / "runa.db"
    conn = sqlite3.connect(str(path), timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=8000")
    return conn


SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    author TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS voices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'design',
    description TEXT NOT NULL DEFAULT '',
    sample_text TEXT NOT NULL DEFAULT '',
    reference_path TEXT,
    preview_path TEXT,
    consent INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS chapters (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    position INTEGER NOT NULL DEFAULT 0,
    text TEXT NOT NULL DEFAULT '',
    voice_id INTEGER REFERENCES voices(id) ON DELETE SET NULL,
    style_key TEXT NOT NULL DEFAULT 'neutral',
    style_custom TEXT NOT NULL DEFAULT '',
    normalize_text INTEGER NOT NULL DEFAULT 1,
    audio_path TEXT,
    audio_duration REAL,
    rendered_hash TEXT,
    rendered_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    type TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',
    progress REAL NOT NULL DEFAULT 0,
    message TEXT NOT NULL DEFAULT '',
    payload TEXT NOT NULL DEFAULT '{}',
    result TEXT,
    error TEXT,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    project_id INTEGER,
    chapter_id INTEGER,
    voice_id INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS chapter_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chapter_id INTEGER NOT NULL REFERENCES chapters(id) ON DELETE CASCADE,
    title TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chapters_project ON chapters(project_id, position);
CREATE INDEX IF NOT EXISTS idx_jobs_created ON jobs(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_chapter_versions_chapter ON chapter_versions(chapter_id, id DESC);
"""


def init_db() -> None:
    data_dir()
    with closing(_connect()) as conn, conn:
        conn.executescript(SCHEMA)
        count = conn.execute("SELECT COUNT(*) AS n FROM voices").fetchone()["n"]
        if not count:
            now = now_iso()
            for item in PRESET_VOICES:
                conn.execute(
                    "INSERT INTO voices (name, kind, description, sample_text, created_at, updated_at) "
                    "VALUES (?, 'preset', ?, ?, ?, ?)",
                    (item["name"], item["description"], item["sample_text"], now, now),
                )


def _row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def _get_voice_row(conn: sqlite3.Connection, voice_id: int | None) -> sqlite3.Row | None:
    if voice_id is None:
        return None
    return conn.execute("SELECT * FROM voices WHERE id=?", (voice_id,)).fetchone()


def _voice_payload(row: sqlite3.Row) -> dict[str, Any]:
    preview = row["preview_path"] or row["reference_path"]
    return {
        "id": row["id"],
        "name": row["name"],
        "kind": row["kind"],
        "description": row["description"],
        "sample_text": row["sample_text"],
        "has_reference": bool(row["reference_path"]),
        "reference_url": media_url(row["reference_path"]),
        "preview_url": media_url(preview),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def list_voices() -> list[dict[str, Any]]:
    with closing(_connect()) as conn:
        rows = conn.execute("SELECT * FROM voices ORDER BY id").fetchall()
    return [_voice_payload(row) for row in rows]


def get_voice(voice_id: int) -> dict[str, Any]:
    with closing(_connect()) as conn:
        row = _get_voice_row(conn, voice_id)
    if row is None:
        raise NotFoundError("Голос не найден")
    return _voice_payload(row)


def get_voice_raw(voice_id: int) -> dict[str, Any] | None:
    with closing(_connect()) as conn:
        row = _get_voice_row(conn, voice_id)
    return _row_to_dict(row)


def create_voice(
    name: str,
    *,
    kind: str,
    description: str = "",
    sample_text: str = "",
    consent: bool = False,
) -> dict[str, Any]:
    name = (name or "").strip()
    if not name:
        raise ValueError("Укажите имя голоса")
    if kind not in ("design", "clone"):
        raise ValueError("Неизвестный тип голоса")
    now = now_iso()
    with closing(_connect()) as conn, conn:
        cursor = conn.execute(
            "INSERT INTO voices (name, kind, description, sample_text, consent, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (name, kind, description or "", sample_text or "", 1 if consent else 0, now, now),
        )
        voice_id = int(cursor.lastrowid)
    return get_voice(voice_id)


def update_voice(voice_id: int, **fields: Any) -> dict[str, Any]:
    allowed = {"name", "description", "sample_text"}
    updates = {key: value for key, value in fields.items() if key in allowed and value is not None}
    if "name" in updates:
        name = str(updates["name"]).strip()
        if not name:
            raise ValueError("Укажите имя голоса")
        updates["name"] = name
    if not updates:
        return get_voice(voice_id)
    updates["updated_at"] = now_iso()
    assignments = ", ".join(f"{key}=?" for key in updates)
    with closing(_connect()) as conn, conn:
        row = conn.execute("SELECT id FROM voices WHERE id=?", (voice_id,)).fetchone()
        if row is None:
            raise NotFoundError("Голос не найден")
        conn.execute(
            f"UPDATE voices SET {assignments} WHERE id=?",
            [*updates.values(), voice_id],
        )
    return get_voice(voice_id)


def set_voice_reference(
    voice_id: int,
    *,
    reference_path: str,
    preview_path: str | None = None,
    sample_text: str | None = None,
) -> dict[str, Any]:
    with closing(_connect()) as conn, conn:
        row = conn.execute("SELECT id FROM voices WHERE id=?", (voice_id,)).fetchone()
        if row is None:
            raise NotFoundError("Голос не найден")
        conn.execute(
            "UPDATE voices SET reference_path=?, preview_path=?, "
            "sample_text=COALESCE(?, sample_text), updated_at=? WHERE id=?",
            (
                reference_path,
                preview_path or reference_path,
                sample_text,
                now_iso(),
                voice_id,
            ),
        )
    return get_voice(voice_id)


def delete_voice(voice_id: int) -> None:
    with closing(_connect()) as conn, conn:
        row = conn.execute("SELECT * FROM voices WHERE id=?", (voice_id,)).fetchone()
        if row is None:
            raise NotFoundError("Голос не найден")
        if row["kind"] == "preset":
            raise ConflictError("Предустановленный голос нельзя удалить")
        used = conn.execute(
            "SELECT COUNT(*) AS n FROM chapters WHERE voice_id=?", (voice_id,)
        ).fetchone()["n"]
        if used:
            raise ConflictError("Голос используется в главах — сначала выберите другой голос")
        name_key = (row["name"] or "").casefold().replace("ё", "е").strip()
        for chapter in conn.execute(
            "SELECT id, text FROM chapters WHERE text LIKE '%[[%'"
        ).fetchall():
            for token in voice_tokens(chapter["text"] or ""):
                normalized = token.strip().casefold().replace("ё", "е")
                numeric = normalized.lstrip("#").strip()
                if numeric.isdigit() and int(numeric) == int(voice_id):
                    raise ConflictError(
                        "Голос используется в голосовых ремарках глав — сначала замените его в тексте"
                    )
                if normalized == name_key:
                    raise ConflictError(
                        "Голос используется в голосовых ремарках глав — сначала замените его в тексте"
                    )
        conn.execute("DELETE FROM voices WHERE id=?", (voice_id,))
    voice_dir = data_dir() / "voices" / str(voice_id)
    shutil.rmtree(voice_dir, ignore_errors=True)


def _chapter_payload(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    voice_cache: dict[int | None, tuple[str | None, int]],
) -> dict[str, Any]:
    voice_id = row["voice_id"]
    if voice_id not in voice_cache:
        voice = _get_voice_row(conn, voice_id)
        voice_cache[voice_id] = (
            voice["reference_path"] if voice is not None else None,
            voice_id or 0,
        )
    ref_rel = voice_cache[voice_id][0]
    ref_abs = abs_data(ref_rel) if ref_rel else None
    expected_hash = chapter_render_hash(
        row["text"],
        voice_id=voice_id,
        voice_ref_path=ref_abs,
        style_key=row["style_key"],
        style_custom=row["style_custom"],
        normalize=bool(row["normalize_text"]),
    )
    audio_path = row["audio_path"]
    audio_exists = bool(audio_path) and abs_data(audio_path).is_file()
    needs_render = not (audio_exists and row["rendered_hash"] == expected_hash)
    return {
        "id": row["id"],
        "project_id": row["project_id"],
        "title": row["title"],
        "position": row["position"],
        "text": row["text"],
        "voice_id": voice_id,
        "style_key": row["style_key"],
        "style_label": style_label(row["style_key"]),
        "style_custom": row["style_custom"],
        "normalize_text": bool(row["normalize_text"]),
        "audio_url": media_url(audio_path) if audio_exists else None,
        "audio_duration": row["audio_duration"],
        "rendered_at": row["rendered_at"],
        "needs_render": bool(needs_render),
        "can_restore": bool(
            conn.execute(
                "SELECT 1 FROM chapter_versions WHERE chapter_id=? LIMIT 1",
                (row["id"],),
            ).fetchone()
        ),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _project_payload(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    voice_cache: dict[int | None, tuple[str | None, int]] = {}
    chapter_rows = conn.execute(
        "SELECT * FROM chapters WHERE project_id=? ORDER BY position, id",
        (row["id"],),
    ).fetchall()
    chapters = [_chapter_payload(conn, chapter, voice_cache) for chapter in chapter_rows]
    fresh = [c for c in chapters if c["audio_url"] and not c["needs_render"]]
    return {
        "id": row["id"],
        "title": row["title"],
        "author": row["author"],
        "description": row["description"],
        "chapters": chapters,
        "chapter_count": len(chapters),
        "char_count": sum(len(c["text"]) for c in chapters),
        "rendered_count": len(fresh),
        "needs_render_count": sum(1 for c in chapters if c["needs_render"]),
        "total_duration": round(
            sum(float(c["audio_duration"] or 0.0) for c in fresh), 2
        ),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def list_projects() -> list[dict[str, Any]]:
    with closing(_connect()) as conn:
        rows = conn.execute("SELECT * FROM projects ORDER BY updated_at DESC, id DESC").fetchall()
        projects = []
        for row in rows:
            full = _project_payload(conn, row)
            full.pop("chapters", None)
            projects.append(full)
    return projects


def get_project(project_id: int) -> dict[str, Any]:
    with closing(_connect()) as conn:
        row = conn.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
        if row is None:
            raise NotFoundError("Проект не найден")
        return _project_payload(conn, row)


def _default_voice_id(conn: sqlite3.Connection) -> int | None:
    row = conn.execute(
        "SELECT id FROM voices WHERE kind='preset' ORDER BY id LIMIT 1"
    ).fetchone() or conn.execute("SELECT id FROM voices ORDER BY id LIMIT 1").fetchone()
    return int(row["id"]) if row else None


def create_project(title: str, author: str = "", description: str = "") -> dict[str, Any]:
    title = (title or "").strip()
    if not title:
        raise ValueError("Укажите название книги")
    now = now_iso()
    with closing(_connect()) as conn, conn:
        cursor = conn.execute(
            "INSERT INTO projects (title, author, description, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (title, author or "", description or "", now, now),
        )
        project_id = int(cursor.lastrowid)
        conn.execute(
            "INSERT INTO chapters (project_id, title, position, text, voice_id, style_key, "
            "style_custom, normalize_text, created_at, updated_at) "
            "VALUES (?, ?, 0, '', ?, ?, '', 1, ?, ?)",
            (project_id, "Глава 1", _default_voice_id(conn), DEFAULT_STYLE_KEY, now, now),
        )
    return get_project(project_id)


def update_project(project_id: int, **fields: Any) -> dict[str, Any]:
    allowed = {"title", "author", "description"}
    updates = {key: value for key, value in fields.items() if key in allowed and value is not None}
    if "title" in updates:
        title = str(updates["title"]).strip()
        if not title:
            raise ValueError("Укажите название книги")
        updates["title"] = title
    if not updates:
        return get_project(project_id)
    updates["updated_at"] = now_iso()
    assignments = ", ".join(f"{key}=?" for key in updates)
    with closing(_connect()) as conn, conn:
        row = conn.execute("SELECT id FROM projects WHERE id=?", (project_id,)).fetchone()
        if row is None:
            raise NotFoundError("Проект не найден")
        conn.execute(
            f"UPDATE projects SET {assignments} WHERE id=?",
            [*updates.values(), project_id],
        )
    return get_project(project_id)


def delete_project(project_id: int) -> None:
    with closing(_connect()) as conn, conn:
        row = conn.execute("SELECT id FROM projects WHERE id=?", (project_id,)).fetchone()
        if row is None:
            raise NotFoundError("Проект не найден")
        conn.execute("DELETE FROM jobs WHERE project_id=?", (project_id,))
        conn.execute("DELETE FROM projects WHERE id=?", (project_id,))
    shutil.rmtree(data_dir() / "projects" / str(project_id), ignore_errors=True)


def get_chapter(chapter_id: int) -> dict[str, Any]:
    with closing(_connect()) as conn:
        row = conn.execute("SELECT * FROM chapters WHERE id=?", (chapter_id,)).fetchone()
        if row is None:
            raise NotFoundError("Глава не найдена")
        return _chapter_payload(conn, row, {})


def get_chapter_raw(chapter_id: int) -> dict[str, Any]:
    with closing(_connect()) as conn:
        row = conn.execute("SELECT * FROM chapters WHERE id=?", (chapter_id,)).fetchone()
    if row is None:
        raise NotFoundError("Глава не найдена")
    return dict(row)


def create_chapter(project_id: int) -> dict[str, Any]:
    now = now_iso()
    with closing(_connect()) as conn, conn:
        project = conn.execute("SELECT id FROM projects WHERE id=?", (project_id,)).fetchone()
        if project is None:
            raise NotFoundError("Проект не найден")
        last = conn.execute(
            "SELECT * FROM chapters WHERE project_id=? ORDER BY position DESC, id DESC LIMIT 1",
            (project_id,),
        ).fetchone()
        position = int(last["position"]) + 1 if last else 0
        voice_id = last["voice_id"] if last else None
        if voice_id is None:
            voice_id = _default_voice_id(conn)
        style_key = last["style_key"] if last else DEFAULT_STYLE_KEY
        style_custom = last["style_custom"] if last else ""
        normalize_text = last["normalize_text"] if last else 1
        cursor = conn.execute(
            "INSERT INTO chapters (project_id, title, position, text, voice_id, style_key, "
            "style_custom, normalize_text, created_at, updated_at) "
            "VALUES (?, ?, ?, '', ?, ?, ?, ?, ?, ?)",
            (
                project_id,
                f"Глава {position + 1}",
                position,
                voice_id,
                style_key,
                style_custom,
                normalize_text,
                now,
                now,
            ),
        )
        chapter_id = int(cursor.lastrowid)
        conn.execute("UPDATE projects SET updated_at=? WHERE id=?", (now, project_id))
    return get_chapter(chapter_id)


def update_chapter(chapter_id: int, **fields: Any) -> dict[str, Any]:
    allowed = {
        "title",
        "text",
        "voice_id",
        "style_key",
        "style_custom",
        "normalize_text",
    }
    updates = {key: value for key, value in fields.items() if key in allowed and value is not None}
    if "title" in updates:
        title = str(updates["title"]).strip()
        if not title:
            raise ValueError("Укажите название главы")
        updates["title"] = title
    if "text" in updates:
        updates["text"] = str(updates["text"])
    if "style_custom" in updates:
        updates["style_custom"] = str(updates["style_custom"])
    if "normalize_text" in updates:
        updates["normalize_text"] = 1 if updates["normalize_text"] else 0
    if "style_key" in updates:
        updates["style_key"] = str(updates["style_key"])
    now = now_iso()
    with closing(_connect()) as conn, conn:
        row = conn.execute("SELECT * FROM chapters WHERE id=?", (chapter_id,)).fetchone()
        if row is None:
            raise NotFoundError("Глава не найдена")
        if "voice_id" in updates:
            voice = _get_voice_row(conn, int(updates["voice_id"]))
            if voice is None:
                raise ValueError("Выбранный голос не найден")
            updates["voice_id"] = int(updates["voice_id"])
        updates["updated_at"] = now
        assignments = ", ".join(f"{key}=?" for key in updates)
        conn.execute(
            f"UPDATE chapters SET {assignments} WHERE id=?",
            [*updates.values(), chapter_id],
        )
        conn.execute(
            "UPDATE projects SET updated_at=? WHERE id=?",
            (now, row["project_id"]),
        )
    return get_chapter(chapter_id)


def set_chapter_audio(
    chapter_id: int,
    *,
    audio_path: str | None,
    duration: float | None,
    rendered_hash: str | None,
    rendered_at: str | None,
) -> None:
    with closing(_connect()) as conn, conn:
        row = conn.execute("SELECT project_id FROM chapters WHERE id=?", (chapter_id,)).fetchone()
        if row is None:
            raise NotFoundError("Глава не найдена")
        conn.execute(
            "UPDATE chapters SET audio_path=?, audio_duration=?, rendered_hash=?, rendered_at=? "
            "WHERE id=?",
            (audio_path, duration, rendered_hash, rendered_at, chapter_id),
        )
        conn.execute(
            "UPDATE projects SET updated_at=? WHERE id=?",
            (now_iso(), row["project_id"]),
        )


def snapshot_chapter_text(chapter_id: int, reason: str = "") -> None:
    """Сохраняет текущий текст главы перед автоматической разметкой."""

    with closing(_connect()) as conn, conn:
        row = conn.execute("SELECT title, text FROM chapters WHERE id=?", (chapter_id,)).fetchone()
        if row is None:
            raise NotFoundError("Глава не найдена")
        conn.execute(
            "INSERT INTO chapter_versions (chapter_id, title, text, reason, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (chapter_id, row["title"], row["text"], reason or "", now_iso()),
        )


def restore_latest_chapter_version(chapter_id: int) -> dict[str, Any]:
    with closing(_connect()) as conn, conn:
        row = conn.execute("SELECT * FROM chapters WHERE id=?", (chapter_id,)).fetchone()
        if row is None:
            raise NotFoundError("Глава не найдена")
        version = conn.execute(
            "SELECT * FROM chapter_versions WHERE chapter_id=? ORDER BY id DESC LIMIT 1",
            (chapter_id,),
        ).fetchone()
        if version is None:
            raise ConflictError("Для этой главы нет сохранённой версии текста")
        now = now_iso()
        conn.execute(
            "UPDATE chapters SET title=?, text=?, updated_at=? WHERE id=?",
            (version["title"], version["text"], now, chapter_id),
        )
        conn.execute("DELETE FROM chapter_versions WHERE id=?", (version["id"],))
        conn.execute(
            "UPDATE projects SET updated_at=? WHERE id=?",
            (now, row["project_id"]),
        )
    return get_chapter(chapter_id)


def delete_chapter(chapter_id: int) -> None:
    with closing(_connect()) as conn, conn:
        row = conn.execute("SELECT * FROM chapters WHERE id=?", (chapter_id,)).fetchone()
        if row is None:
            raise NotFoundError("Глава не найдена")
        count = conn.execute(
            "SELECT COUNT(*) AS n FROM chapters WHERE project_id=?", (row["project_id"],)
        ).fetchone()["n"]
        if count <= 1:
            raise ConflictError("В книге должна остаться хотя бы одна глава")
        conn.execute("DELETE FROM jobs WHERE chapter_id=?", (chapter_id,))
        conn.execute("DELETE FROM chapters WHERE id=?", (chapter_id,))
        remaining = conn.execute(
            "SELECT id FROM chapters WHERE project_id=? ORDER BY position, id",
            (row["project_id"],),
        ).fetchall()
        for position, item in enumerate(remaining):
            conn.execute(
                "UPDATE chapters SET position=? WHERE id=?",
                (position, item["id"]),
            )
        conn.execute(
            "UPDATE projects SET updated_at=? WHERE id=?",
            (now_iso(), row["project_id"]),
        )
    if row["audio_path"]:
        try:
            abs_data(row["audio_path"]).unlink(missing_ok=True)
        except OSError:
            pass


def reorder_chapters(project_id: int, chapter_ids: list[int]) -> dict[str, Any]:
    with closing(_connect()) as conn, conn:
        project = conn.execute("SELECT id FROM projects WHERE id=?", (project_id,)).fetchone()
        if project is None:
            raise NotFoundError("Проект не найден")
        rows = conn.execute(
            "SELECT id FROM chapters WHERE project_id=? ORDER BY position, id",
            (project_id,),
        ).fetchall()
        current_ids = [int(item["id"]) for item in rows]
        if sorted(current_ids) != sorted(int(item) for item in chapter_ids):
            raise ValueError("Список глав не соответствует проекту")
        for position, chapter_id in enumerate(chapter_ids):
            conn.execute(
                "UPDATE chapters SET position=? WHERE id=? AND project_id=?",
                (position, int(chapter_id), project_id),
            )
        conn.execute("UPDATE projects SET updated_at=? WHERE id=?", (now_iso(), project_id))
    return get_project(project_id)


# ------------------------------------------------------------------ jobs


def _job_payload(row: sqlite3.Row) -> dict[str, Any]:
    result = None
    if row["result"]:
        try:
            result = json.loads(row["result"])
        except ValueError:
            result = None
    return {
        "id": row["id"],
        "type": row["type"],
        "status": row["status"],
        "progress": float(row["progress"] or 0.0),
        "message": row["message"] or "",
        "result": result,
        "error": row["error"],
        "cancel_requested": bool(row["cancel_requested"]),
        "project_id": row["project_id"],
        "chapter_id": row["chapter_id"],
        "voice_id": row["voice_id"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def create_job(
    job_type: str,
    payload: dict[str, Any] | None = None,
    *,
    project_id: int | None = None,
    chapter_id: int | None = None,
    voice_id: int | None = None,
) -> dict[str, Any]:
    job_id = uuid.uuid4().hex
    now = now_iso()
    with closing(_connect()) as conn, conn:
        conn.execute(
            "INSERT INTO jobs (id, type, status, progress, message, payload, project_id, "
            "chapter_id, voice_id, created_at, updated_at) "
            "VALUES (?, ?, 'queued', 0, 'В очереди', ?, ?, ?, ?, ?, ?)",
            (
                job_id,
                job_type,
                json.dumps(payload or {}, ensure_ascii=False),
                project_id,
                chapter_id,
                voice_id,
                now,
                now,
            ),
        )
    return get_job(job_id)


def get_job(job_id: str) -> dict[str, Any]:
    with closing(_connect()) as conn:
        row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    if row is None:
        raise NotFoundError("Задача не найдена")
    return _job_payload(row)


def get_job_raw(job_id: str) -> dict[str, Any] | None:
    with closing(_connect()) as conn:
        row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    if row is None:
        return None
    data = dict(row)
    try:
        data["payload"] = json.loads(data.get("payload") or "{}")
    except ValueError:
        data["payload"] = {}
    return data


def list_jobs(limit: int = 20, active_only: bool = False) -> list[dict[str, Any]]:
    query = "SELECT * FROM jobs"
    params: list[Any] = []
    if active_only:
        query += " WHERE status IN ('queued', 'running')"
    query += " ORDER BY created_at DESC LIMIT ?"
    params.append(int(limit))
    with closing(_connect()) as conn:
        rows = conn.execute(query, params).fetchall()
    return [_job_payload(row) for row in rows]


def update_job(job_id: str, **fields: Any) -> None:
    allowed = {
        "status",
        "progress",
        "message",
        "result",
        "error",
        "cancel_requested",
    }
    updates = {key: value for key, value in fields.items() if key in allowed}
    if not updates:
        return
    if "result" in updates and isinstance(updates["result"], (dict, list)):
        updates["result"] = json.dumps(updates["result"], ensure_ascii=False)
    if "cancel_requested" in updates:
        updates["cancel_requested"] = 1 if updates["cancel_requested"] else 0
    if "progress" in updates:
        updates["progress"] = max(0.0, min(1.0, float(updates["progress"])))
    updates["updated_at"] = now_iso()
    assignments = ", ".join(f"{key}=?" for key in updates)
    with closing(_connect()) as conn, conn:
        conn.execute(
            f"UPDATE jobs SET {assignments} WHERE id=?",
            [*updates.values(), job_id],
        )


def request_cancel(job_id: str) -> bool:
    with closing(_connect()) as conn, conn:
        row = conn.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
        if row is None:
            raise NotFoundError("Задача не найдена")
        if row["status"] in ("done", "error", "canceled"):
            return False
        conn.execute(
            "UPDATE jobs SET cancel_requested=1, message=COALESCE(message, '') || ' · отмена...', updated_at=? WHERE id=?",
            (now_iso(), job_id),
        )
    return True


def recover_interrupted_jobs() -> int:
    with closing(_connect()) as conn, conn:
        rows = conn.execute(
            "SELECT id FROM jobs WHERE status IN ('queued', 'running')"
        ).fetchall()
        if not rows:
            return 0
        conn.execute(
            "UPDATE jobs SET status='error', error='Приложение было перезапущено — запустите задачу ещё раз', "
            "message='Прервано', updated_at=? WHERE status IN ('queued', 'running')",
            (now_iso(),),
        )
    return len(rows)
