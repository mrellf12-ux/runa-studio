"""Фоновая очередь задач и сценарии генерации."""

from __future__ import annotations

import logging
import os
import queue
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Callable

import numpy as np
import soundfile as sf

from . import audio as audio_utils
from . import db
from . import director as director_utils
from .config import DEFAULT_SEED, MAX_VOICE_REFERENCE_SECONDS
from .engine import EngineError, VoxCPMEngine
from .paths import abs_data, data_dir, data_subdir, media_url, rel_data
from .styles import DEFAULT_STYLE_KEY, style_instruction
from .textproc import (
    chapter_render_hash,
    is_primary_voice_token,
    make_chunks,
    voice_tokens,
)

log = logging.getLogger(__name__)

Progress = Callable[[float, str], None]

DEFAULT_REFERENCE_TEXT = (
    "Здравствуйте. Я буду рассказывать вам эту историю. "
    "Устраивайтесь поудобнее — мы начинаем."
)

TEXT_JOB_TYPES = {"director"}


class JobCanceled(RuntimeError):
    pass


class JobManager:
    def __init__(self, engine: VoxCPMEngine) -> None:
        self.engine = engine
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._text_queue: queue.Queue[str | None] = queue.Queue()
        self._threads: list[threading.Thread] = []
        self._stopped = threading.Event()

    # ------------------------------------------------------------------ lifecycle

    def start(self) -> None:
        if any(thread.is_alive() for thread in self._threads):
            return
        self._threads = [
            threading.Thread(
                target=self._loop,
                args=(self._queue,),
                name="runa-jobs",
                daemon=True,
            ),
            threading.Thread(
                target=self._loop,
                args=(self._text_queue,),
                name="runa-text-jobs",
                daemon=True,
            ),
        ]
        for thread in self._threads:
            thread.start()

    def stop(self) -> None:
        self._stopped.set()
        self._queue.put(None)
        self._text_queue.put(None)

    def submit(
        self,
        job_type: str,
        payload: dict[str, Any] | None = None,
        *,
        project_id: int | None = None,
        chapter_id: int | None = None,
        voice_id: int | None = None,
    ) -> dict[str, Any]:
        job = db.create_job(
            job_type,
            payload or {},
            project_id=project_id,
            chapter_id=chapter_id,
            voice_id=voice_id,
        )
        if job_type in TEXT_JOB_TYPES:
            self._text_queue.put(job["id"])
        else:
            self._queue.put(job["id"])
        return job

    def cancel(self, job_id: str) -> bool:
        return db.request_cancel(job_id)

    def _loop(self, work_queue: queue.Queue[str | None]) -> None:
        while not self._stopped.is_set():
            try:
                job_id = work_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if job_id is None:
                break
            raw = db.get_job_raw(job_id)
            if raw is None:
                continue
            if raw.get("cancel_requested") or raw.get("status") == "canceled":
                db.update_job(job_id, status="canceled", message="Отменено")
                continue
            db.update_job(job_id, status="running", progress=0.0, message="Подготовка…")
            try:
                result = self._dispatch(raw, self._progress_callback(job_id))
                self._check_cancel(job_id)
                db.update_job(
                    job_id,
                    status="done",
                    progress=1.0,
                    message="Готово",
                    result=result,
                    error=None,
                )
            except JobCanceled:
                db.update_job(job_id, status="canceled", message="Отменено", error=None)
            except Exception as exc:  # noqa: BLE001
                log.exception("Задача %s завершилась ошибкой", job_id)
                message = str(exc).strip() or "Неизвестная ошибка"
                db.update_job(
                    job_id,
                    status="error",
                    message="Ошибка",
                    error=message,
                )

    def _progress_callback(self, job_id: str) -> Progress:
        def report(fraction: float, message: str) -> None:
            db.update_job(
                job_id,
                progress=max(0.0, min(1.0, float(fraction))),
                message=message,
            )

        return report

    def _check_cancel(self, job_id: str) -> None:
        raw = db.get_job_raw(job_id)
        if raw is None or raw.get("cancel_requested"):
            raise JobCanceled("Отменено пользователем")

    # ------------------------------------------------------------------ dispatch

    def _dispatch(self, job: dict[str, Any], progress: Progress) -> dict[str, Any]:
        job_type = job["type"]
        payload = job.get("payload") or {}
        job_id = job["id"]
        if job_type == "render_chapter":
            return self._job_render_chapter(job, payload, progress)
        if job_type == "render_book":
            return self._job_render_book(job, payload, progress)
        if job_type == "preview":
            return self._job_preview(job, payload, progress)
        if job_type == "design_voice":
            return self._job_design_voice(job, payload, progress)
        if job_type == "export":
            return self._job_export(job, payload, progress)
        if job_type == "render_batch":
            return self._job_render_batch(job, payload, progress)
        if job_type == "export_batch":
            return self._job_export_batch(job, payload, progress)
        if job_type == "director":
            return self._job_director(job, payload, progress)
        raise EngineError(f"Неизвестный тип задачи: {job_type}")

    # ------------------------------------------------------------------ reference voice

    def _mapped(self, progress: Progress, base: float, span: float) -> Progress:
        def report(fraction: float, message: str) -> None:
            progress(base + max(0.0, min(1.0, float(fraction))) * span, message)

        return report

    def _ensure_voice_reference(
        self,
        voice: dict[str, Any],
        job_id: str,
        progress: Progress,
        *,
        force: bool = False,
    ) -> Path:
        existing = voice.get("reference_path")
        if existing and not force and abs_data(existing).is_file():
            return abs_data(existing)
        if voice.get("kind") == "clone":
            raise EngineError(
                f"У голоса «{voice['name']}» нет референс-записи. Загрузите аудио ещё раз."
            )
        description = (voice.get("description") or "").strip()
        if not description:
            raise EngineError(
                f"У голоса «{voice['name']}» нет описания — невозможно создать образец."
            )
        self._check_cancel(job_id)
        progress(0.02, f"Создаю образец голоса «{voice['name']}»…")
        sample_text = (voice.get("sample_text") or "").strip() or DEFAULT_REFERENCE_TEXT
        audio = self.engine.design_reference(
            description,
            sample_text,
            seed=DEFAULT_SEED + int(voice["id"]),
        )
        self._check_cancel(job_id)
        voice_dir = data_subdir("voices", str(voice["id"]))
        target = voice_dir / "reference.wav"
        tmp = voice_dir / "reference.tmp.wav"
        audio_utils.write_wav(tmp, audio, self.engine._sample_rate)
        os.replace(tmp, target)
        relative = rel_data(target)
        db.set_voice_reference(
            int(voice["id"]),
            reference_path=relative,
            preview_path=relative,
            sample_text=sample_text,
        )
        progress(0.08, f"Голос «{voice['name']}» готов")
        return target

    @staticmethod
    def _norm_voice_name(value: str) -> str:
        return " ".join((value or "").casefold().replace("ё", "е").split())

    def _voice_by_token(
        self,
        token: str,
        primary_voice: dict[str, Any],
    ) -> dict[str, Any]:
        if is_primary_voice_token(token):
            return primary_voice
        token = (token or "").strip()
        voices = db.list_voices()
        raw_token = token.lstrip("#").strip()
        if raw_token.isdigit():
            found_id = int(raw_token)
            if any(voice["id"] == found_id for voice in voices):
                raw = db.get_voice_raw(found_id)
                if raw is not None:
                    return raw
            raise EngineError(f"Голос с ID {raw_token} не найден.")
        normalized = self._norm_voice_name(token)
        exact = [
            voice
            for voice in voices
            if self._norm_voice_name(voice["name"]) == normalized
        ]
        matches = exact or [
            voice
            for voice in voices
            if normalized and normalized in self._norm_voice_name(voice["name"])
        ]
        if not matches:
            available = ", ".join(voice["name"] for voice in voices)
            raise EngineError(
                f"Голос «{token}» из ремарки не найден. Доступны: {available}."
            )
        if len(matches) > 1:
            available = ", ".join(voice["name"] for voice in matches)
            raise EngineError(
                f"Ремарка «{token}» подходит к нескольким голосам: {available}. "
                "Укажите точное имя или ID."
            )
        raw = db.get_voice_raw(int(matches[0]["id"]))
        if raw is None:
            raise EngineError(f"Голос «{token}» не найден.")
        return raw

    def _prepare_voice_plan(
        self,
        raw_text: str,
        primary_voice: dict[str, Any],
        primary_reference: Path,
        job_id: str,
        progress: Progress,
    ) -> tuple[Path, dict[int, Path], Any]:
        primary_id = int(primary_voice["id"])
        refs: dict[int, Path] = {primary_id: primary_reference}
        resolved: dict[str, tuple[int, Path, dict[str, Any]]] = {}
        tokens = voice_tokens(raw_text)
        secondary_progress = self._mapped(progress, 0.08, 0.05)
        for token in tokens:
            if is_primary_voice_token(token):
                continue
            voice = self._voice_by_token(token, primary_voice)
            voice_id = int(voice["id"])
            if voice_id not in refs:
                # Держим прогресс в небольшом диапазоне, чтобы он не откатывался
                # назад после создания дополнительных образцов голосов.
                refs[voice_id] = self._ensure_voice_reference(
                    voice, job_id, secondary_progress
                )
            resolved[self._norm_voice_name(token)] = (voice_id, refs[voice_id], voice)

        def resolver(token: str) -> tuple[int, Path]:
            if is_primary_voice_token(token):
                return primary_id, primary_reference
            key = self._norm_voice_name(token)
            found = resolved.get(key)
            if found is None:
                voice = self._voice_by_token(token, primary_voice)
                voice_id = int(voice["id"])
                if voice_id not in refs:
                    refs[voice_id] = self._ensure_voice_reference(
                        voice, job_id, secondary_progress
                    )
                found = (voice_id, refs[voice_id], voice)
                resolved[key] = found
            return found[0], found[1]

        return primary_reference, refs, resolver

    # ------------------------------------------------------------------ chunk rendering

    def _render_chunks(
        self,
        chunks: list[Any],
        voice_refs: dict[int, Path],
        target_path: Path,
        *,
        default_voice_id: int,
        job_id: str,
        progress: Progress,
        base: float,
        span: float,
    ) -> float:
        cache_dir = data_subdir("cache", "chunks")
        target_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target_path.with_name(target_path.stem + ".tmp.wav")
        total = max(1, len(chunks))
        try:
            with audio_utils.WavSink(tmp_path, self.engine._sample_rate) as sink:
                for index, chunk in enumerate(chunks):
                    self._check_cancel(job_id)
                    fraction = base + (index / total) * span
                    progress(fraction, f"Фрагмент {index + 1} из {total}")
                    cache_path = cache_dir / f"{chunk.cache_key}.wav"
                    audio: np.ndarray | None = None
                    if cache_path.is_file():
                        try:
                            audio, rate = audio_utils.read_wav(cache_path)
                            if rate != self.engine._sample_rate:
                                audio = None
                        except Exception:
                            audio = None
                    if audio is None:
                        if not self.engine.loaded:
                            progress(fraction, "Загружаю модель VoxCPM2…")
                        chunk_voice_id = chunk.voice_id
                        if chunk_voice_id is None:
                            chunk_voice_id = default_voice_id
                        chunk_reference = voice_refs.get(chunk_voice_id)
                        if chunk_reference is None:
                            raise EngineError(
                                "Не найден образец голоса для фрагмента текста."
                            )
                        audio = self.engine.generate(
                            chunk.text,
                            instruction=chunk.style_instruction,
                            reference_wav_path=chunk_reference,
                            seed=chunk.seed,
                        )
                        audio_utils.write_wav(cache_path, audio, self.engine._sample_rate)
                    sink.write(audio)
                    sink.silence(float(chunk.pause_after or 0.0))
                    # Отмена должна срабатывать и на последнем фрагменте.
                    self._check_cancel(job_id)
                duration = sink.frames / sink.sample_rate
            os.replace(tmp_path, target_path)
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise
        progress(base + span, f"Фрагменты готовы ({int(duration)} с)")
        return duration

    # ------------------------------------------------------------------ chapter rendering

    def _render_chapter(
        self,
        chapter_id: int,
        *,
        job_id: str,
        progress: Progress,
        base: float = 0.0,
        span: float = 1.0,
    ) -> dict[str, Any]:
        local = self._mapped(progress, base, span)
        chapter = db.get_chapter_raw(chapter_id)
        if not str(chapter["text"] or "").strip():
            raise EngineError(f"Глава «{chapter['title']}» пуста — добавьте текст")
        if chapter["voice_id"] is None:
            raise EngineError(f"Для главы «{chapter['title']}» не выбран голос")
        voice = db.get_voice_raw(int(chapter["voice_id"]))
        if voice is None:
            raise EngineError(f"Голос для главы «{chapter['title']}» не найден")
        reference = self._ensure_voice_reference(voice, job_id, local)
        self._check_cancel(job_id)
        reference, voice_refs, voice_resolver = self._prepare_voice_plan(
            chapter["text"], voice, reference, job_id, local
        )
        chunks = make_chunks(
            chapter["text"],
            style_key=chapter["style_key"] or DEFAULT_STYLE_KEY,
            style_custom=chapter["style_custom"] or "",
            normalize=bool(chapter["normalize_text"]),
            voice_ref_path=reference,
            primary_voice_id=int(voice["id"]),
            voice_resolver=voice_resolver,
        )
        if not chunks:
            raise EngineError(f"В главе «{chapter['title']}» нет текста для озвучки")
        expected_hash = chapter_render_hash(
            chapter["text"],
            voice_id=chapter["voice_id"],
            voice_ref_path=reference,
            style_key=chapter["style_key"] or DEFAULT_STYLE_KEY,
            style_custom=chapter["style_custom"] or "",
            normalize=bool(chapter["normalize_text"]),
        )
        target = data_subdir("projects", str(chapter["project_id"]), "chapters") / f"{chapter_id}.wav"
        local(0.12, f"Глава «{chapter['title']}»: {len(chunks)} фрагм.")
        duration = self._render_chunks(
            chunks,
            voice_refs,
            target,
            default_voice_id=int(voice["id"]),
            job_id=job_id,
            progress=local,
            base=0.14,
            span=0.83,
        )
        local(0.99, "Сохраняю главу…")
        db.set_chapter_audio(
            chapter_id,
            audio_path=rel_data(target),
            duration=duration,
            rendered_hash=expected_hash,
            rendered_at=db.now_iso(),
        )
        local(1.0, f"Глава «{chapter['title']}» готова")
        return {
            "chapter_id": chapter_id,
            "project_id": int(chapter["project_id"]),
            "audio_url": media_url(rel_data(target)),
            "duration": duration,
            "title": chapter["title"],
        }

    def _render_project_chapters(
        self,
        project_id: int,
        *,
        job_id: str,
        progress: Progress,
        base: float,
        span: float,
    ) -> int:
        project = db.get_project(project_id)
        todo = self._chapters_to_render(project)
        if todo:
            step = span / len(todo)
            for index, chapter in enumerate(todo):
                self._check_cancel(job_id)
                self._render_chapter(
                    int(chapter["id"]),
                    job_id=job_id,
                    progress=progress,
                    base=base + index * step,
                    span=step,
                )
        return len(todo)

    def _collect_export_files(self, project: dict[str, Any]) -> tuple[list[Path], list[str]]:
        chapters = project["chapters"]
        if not chapters:
            raise EngineError("В проекте нет глав")
        paths: list[Path] = []
        titles: list[str] = []
        for chapter in chapters:
            if chapter["needs_render"] or not chapter["audio_url"]:
                raise EngineError(f"Глава «{chapter['title']}» не озвучена до конца")
            raw = db.get_chapter_raw(int(chapter["id"]))
            if not raw.get("audio_path"):
                raise EngineError(f"У главы «{chapter['title']}» нет аудио")
            file_path = abs_data(raw["audio_path"])
            if not file_path.is_file():
                raise EngineError(f"Аудио главы «{chapter['title']}» не найдено на диске")
            paths.append(file_path)
            titles.append(chapter["title"])
        return paths, titles

    def _encode_export(
        self,
        project: dict[str, Any],
        fmt: str,
        paths: list[Path],
        titles: list[str],
        *,
        job_id: str,
        progress: Progress,
        progress_base: float,
    ) -> dict[str, Any]:
        project_id = int(project["id"])
        slug = audio_utils.slugify(project["title"], "audiobook")
        tmp_dir = data_subdir("tmp", f"export-{job_id}-{project_id}")
        exports_dir = data_subdir("projects", str(project_id), "exports")
        try:
            if fmt == "wav":
                out_path = exports_dir / f"{slug}.wav"
                progress(progress_base, "Собираю WAV…")
                total_duration = audio_utils.export_wav(paths, out_path)
            elif fmt == "mp3":
                out_path = exports_dir / f"{slug}.mp3"
                progress(progress_base, "Кодирую MP3…")
                total_duration = audio_utils.export_mp3(
                    paths,
                    out_path,
                    title=project["title"],
                    author=project["author"],
                    chapter_titles=titles,
                    tmp_dir=tmp_dir,
                )
            elif fmt == "m4b":
                out_path = exports_dir / f"{slug}.m4b"
                progress(progress_base, "Собираю M4B с главами…")
                total_duration = audio_utils.export_m4b(
                    paths,
                    out_path,
                    title=project["title"],
                    author=project["author"],
                    chapter_titles=titles,
                    tmp_dir=tmp_dir,
                )
            else:
                out_path = exports_dir / f"{slug}_glavy.zip"
                progress(progress_base, "Кодирую MP3 по главам…")
                total_duration = audio_utils.export_zip_mp3(
                    paths,
                    titles,
                    out_path,
                    title=project["title"],
                    author=project["author"],
                    tmp_dir=tmp_dir,
                )
            return {
                "project_id": project_id,
                "title": project["title"],
                "format": fmt,
                "filename": out_path.name,
                "download_url": media_url(rel_data(out_path)),
                "duration": round(total_duration, 2),
                "size_bytes": out_path.stat().st_size,
            }
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    def _job_render_chapter(self, job: dict[str, Any], payload: dict[str, Any], progress: Progress) -> dict[str, Any]:
        chapter_id = int(payload.get("chapter_id") or job.get("chapter_id"))
        return self._render_chapter(chapter_id, job_id=job["id"], progress=progress)

    def _chapters_to_render(self, project: dict[str, Any]) -> list[dict[str, Any]]:
        return [chapter for chapter in project["chapters"] if chapter["needs_render"]]

    def _job_render_book(self, job: dict[str, Any], payload: dict[str, Any], progress: Progress) -> dict[str, Any]:
        project_id = int(payload.get("project_id") or job.get("project_id"))
        project = db.get_project(project_id)
        todo = self._chapters_to_render(project)
        if not todo:
            return {"project_id": project_id, "rendered_chapters": 0, "message": "Все главы уже озвучены"}
        progress(0.01, f"К озвучке: {len(todo)} глав")
        self._render_project_chapters(
            project_id,
            job_id=job["id"],
            progress=progress,
            base=0.01,
            span=0.98,
        )
        return {
            "project_id": project_id,
            "rendered_chapters": len(todo),
            "message": f"Озвучено глав: {len(todo)}",
        }

    # ------------------------------------------------------------------ preview

    def _job_preview(self, job: dict[str, Any], payload: dict[str, Any], progress: Progress) -> dict[str, Any]:
        text = str(payload.get("text") or "").strip()
        if not text:
            raise EngineError("Пустой текст предпросмотра")
        if len(text) > 2500:
            raise EngineError("Для предпросмотра выберите фрагмент покороче (до 2500 символов)")
        voice_id = payload.get("voice_id")
        if voice_id is None:
            raise EngineError("Выберите голос для предпросмотра")
        voice = db.get_voice_raw(int(voice_id))
        if voice is None:
            raise EngineError("Голос не найден")
        reference = self._ensure_voice_reference(voice, job["id"], progress)
        reference, voice_refs, voice_resolver = self._prepare_voice_plan(
            text, voice, reference, job["id"], progress
        )
        chunks = make_chunks(
            text,
            style_key=str(payload.get("style_key") or DEFAULT_STYLE_KEY),
            style_custom=str(payload.get("style_custom") or ""),
            normalize=bool(payload.get("normalize", True)),
            voice_ref_path=reference,
            max_chars=220,
            primary_voice_id=int(voice["id"]),
            voice_resolver=voice_resolver,
        )
        if not chunks:
            raise EngineError("После обработки текста не осталось фрагментов")
        target = data_subdir("previews") / f"{job['id']}.wav"
        duration = self._render_chunks(
            chunks,
            voice_refs,
            target,
            default_voice_id=int(voice["id"]),
            job_id=job["id"],
            progress=progress,
            base=0.1,
            span=0.88,
        )
        return {
            "audio_url": media_url(rel_data(target)),
            "duration": duration,
            "voice_id": int(voice_id),
            "chapter_id": payload.get("chapter_id"),
        }

    # ------------------------------------------------------------------ voice design

    def _job_design_voice(self, job: dict[str, Any], payload: dict[str, Any], progress: Progress) -> dict[str, Any]:
        voice_id = int(payload.get("voice_id") or job.get("voice_id"))
        voice = db.get_voice_raw(voice_id)
        if voice is None:
            raise EngineError("Голос не найден")
        reference = self._ensure_voice_reference(
            voice, job["id"], progress, force=True
        )
        relative = rel_data(reference)
        return {
            "voice_id": voice_id,
            "audio_url": media_url(relative),
            "duration": audio_utils.duration(reference),
        }

    def _job_export(self, job: dict[str, Any], payload: dict[str, Any], progress: Progress) -> dict[str, Any]:
        project_id = int(payload.get("project_id") or job.get("project_id"))
        fmt = str(payload.get("format") or "wav").lower()
        if fmt not in ("wav", "mp3", "m4b", "zip"):
            raise EngineError("Формат экспорта должен быть wav, mp3, m4b или zip")
        project = db.get_project(project_id)
        todo = self._chapters_to_render(project)
        self._render_project_chapters(
            project_id,
            job_id=job["id"],
            progress=progress,
            base=0.0,
            span=0.84 if todo else 0.0,
        )
        self._check_cancel(job["id"])
        project = db.get_project(project_id)
        paths, titles = self._collect_export_files(project)
        result = self._encode_export(
            project,
            fmt,
            paths,
            titles,
            job_id=job["id"],
            progress=progress,
            progress_base=0.85 if todo else 0.05,
        )
        progress(0.99, "Экспорт готов")
        return result

    # ------------------------------------------------------------------ batch / director

    def _batch_projects(self, project_ids: list[Any]) -> list[dict[str, Any]]:
        plans: list[dict[str, Any]] = []
        seen: set[int] = set()
        for raw in project_ids or []:
            try:
                project_id = int(raw)
            except (TypeError, ValueError):
                continue
            if project_id in seen:
                continue
            seen.add(project_id)
            project = db.get_project(project_id)
            valid: list[dict[str, Any]] = []
            skipped: list[str] = []
            for chapter in self._chapters_to_render(project):
                if str(chapter.get("text") or "").strip():
                    valid.append(chapter)
                else:
                    skipped.append(chapter["title"])
            plans.append(
                {
                    "project_id": project_id,
                    "title": project["title"],
                    "valid": valid,
                    "skipped": skipped,
                    "total_chapters": len(project["chapters"]),
                }
            )
        if not plans:
            raise EngineError("Не выбрано ни одной книги")
        return plans

    def _render_batch_plans(
        self,
        plans: list[dict[str, Any]],
        *,
        job_id: str,
        progress: Progress,
        base: float,
        span: float,
    ) -> tuple[dict[int, int], list[dict[str, Any]], int]:
        total = sum(len(plan["valid"]) for plan in plans)
        rendered: dict[int, int] = {plan["project_id"]: 0 for plan in plans}
        errors: list[dict[str, Any]] = []
        done = 0
        for plan in plans:
            for chapter in plan["valid"]:
                self._check_cancel(job_id)
                step = span / max(1, total)
                try:
                    self._render_chapter(
                        int(chapter["id"]),
                        job_id=job_id,
                        progress=progress,
                        base=base + done * step,
                        span=step,
                    )
                    rendered[plan["project_id"]] += 1
                except JobCanceled:
                    raise
                except Exception as exc:  # noqa: BLE001
                    errors.append(
                        {
                            "project_id": plan["project_id"],
                            "project_title": plan["title"],
                            "chapter_id": chapter["id"],
                            "chapter_title": chapter["title"],
                            "error": str(exc),
                        }
                    )
                done += 1
        return rendered, errors, total

    def _batch_warnings(self, plans: list[dict[str, Any]]) -> list[dict[str, Any]]:
        warnings: list[dict[str, Any]] = []
        for plan in plans:
            for title in plan["skipped"]:
                warnings.append(
                    {
                        "project_id": plan["project_id"],
                        "project_title": plan["title"],
                        "chapter_title": title,
                        "message": "Глава пуста — пропущена",
                    }
                )
        return warnings

    def _job_render_batch(self, job: dict[str, Any], payload: dict[str, Any], progress: Progress) -> dict[str, Any]:
        plans = self._batch_projects(payload.get("project_ids") or [])
        total = sum(len(plan["valid"]) for plan in plans)
        progress(0.01, f"Пакетная озвучка: {len(plans)} книг, {total} глав")
        rendered, errors, _total = self._render_batch_plans(
            plans,
            job_id=job["id"],
            progress=progress,
            base=0.01,
            span=0.98,
        )
        results = []
        for plan in plans:
            project_id = plan["project_id"]
            results.append(
                {
                    "project_id": project_id,
                    "title": plan["title"],
                    "rendered_chapters": rendered.get(project_id, 0),
                    "planned_chapters": len(plan["valid"]),
                }
            )
        return {
            "results": results,
            "errors": errors,
            "warnings": self._batch_warnings(plans),
            "rendered_chapters": sum(rendered.values()),
        }

    def _job_export_batch(self, job: dict[str, Any], payload: dict[str, Any], progress: Progress) -> dict[str, Any]:
        fmt = str(payload.get("format") or "mp3").lower()
        if fmt not in ("wav", "mp3", "m4b", "zip"):
            raise EngineError("Формат экспорта должен быть wav, mp3, m4b или zip")
        plans = self._batch_projects(payload.get("project_ids") or [])
        total = sum(len(plan["valid"]) for plan in plans)
        progress(0.01, f"Пакетная озвучка и экспорт: {len(plans)} книг, {total} глав")
        _rendered, errors, _total = self._render_batch_plans(
            plans,
            job_id=job["id"],
            progress=progress,
            base=0.01,
            span=0.8,
        )
        results: list[dict[str, Any]] = []
        for index, plan in enumerate(plans):
            project_id = plan["project_id"]
            self._check_cancel(job["id"])
            try:
                project = db.get_project(project_id)
                paths, titles = self._collect_export_files(project)
                base = 0.82 + (0.16 * index / max(1, len(plans)))
                result = self._encode_export(
                    project,
                    fmt,
                    paths,
                    titles,
                    job_id=job["id"],
                    progress=progress,
                    progress_base=base,
                )
                results.append(result)
            except Exception as exc:  # noqa: BLE001
                errors.append(
                    {
                        "project_id": project_id,
                        "project_title": plan["title"],
                        "error": f"Экспорт не выполнен: {exc}",
                    }
                )
        return {
            "results": results,
            "errors": errors,
            "warnings": self._batch_warnings(plans),
            "format": fmt,
        }

    def _job_director(self, job: dict[str, Any], payload: dict[str, Any], progress: Progress) -> dict[str, Any]:
        chapter_id = int(payload.get("chapter_id") or job.get("chapter_id"))
        chapter = db.get_chapter_raw(chapter_id)
        text = str(chapter.get("text") or "")
        if not text.strip():
            raise EngineError("Глава пуста — нечего режиссировать")
        hint = str(payload.get("hint") or "")
        progress(0.01, "Авторежиссёр: готовлю запрос…")
        result = director_utils.generate_markup(
            text,
            hint=hint,
            progress=progress,
            check_cancel=lambda: self._check_cancel(job["id"]),
        )
        return {
            "chapter_id": chapter_id,
            "project_id": int(chapter["project_id"]),
            "title": chapter["title"],
            **result,
        }
