"""Автоматическая режиссура: расстановка эмоций и пауз через локальную Ollama."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

import requests

from .styles import resolve_style_directive
from .textproc import PAUSE_DIRECTIVES, STYLE_DIRECTIVES, DIRECTIVE_RE

Progress = Callable[[float, str], None]
CancelCheck = Callable[[], None]

DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
DEFAULT_OLLAMA_MODEL = "qwen2.5:3b-instruct"
LLM_GROUP_CHARS = 1800
MAX_UNITS_PER_GROUP = 24

_OLLAMA_START_LOCK = threading.Lock()
_STATUS_CACHE: dict[str, Any] = {"at": 0.0, "value": None}


class DirectorError(RuntimeError):
    pass


class DirectorValidationError(DirectorError):
    pass


SYSTEM_PROMPT = """Ты — режиссёр аудиокниги. Тебе дают нумерованный список предложений, и ты возвращаешь только JSON с ремарками эмоций и пауз.

Формат ответа:
{"markers":[{"sentence": 2, "emotion": "mysterious"}, {"sentence": 4, "pause": 0.8}, {"sentence": 6, "emotion": "sad", "pause": 0.6}]}

Правила:
1. sentence — целое число, номер предложения из списка.
2. emotion — строго одно из слов: neutral, warm, tender, dramatic, mysterious, suspense, cheerful, sad, angry, whisper, solemn, ironic, excited.
3. pause — число секунд от 0.3 до 3.
4. У одного предложения может быть emotion, pause или оба поля.
5. Не ставь эмоцию на каждое предложение: обычно достаточно 1–2 ремарок на абзац. Если сцена нейтральная, поле emotion пропусти.
6. Паузы ставь редко, после важных предложений; не ставь паузу в самом конце текста.
7. Не придумывай новые поля. Если ремарки не нужны, верни {"markers":[]}.
8. Не переписывай и не комментируй текст — только JSON.

ПРИМЕР
Предложения:
[1] Он вошёл в комнату.
[2] — Ты здесь? — спросил он.
[3] Ответа не было.
[4] За окном шумел дождь.
Ответ:
{"markers":[{"sentence":1,"emotion":"mysterious"},{"sentence":2,"emotion":"suspense"},{"sentence":3,"pause":0.8}]}"""

_SENTENCE_BOUNDARY = re.compile(r"[.!?…]+[»\"”')\]]*(?=\s|$)")
_PROTECTED_MARKER = re.compile(r"\ue000(\d+)\ue001")


def _strip_code_fences(content: str) -> str:
    text = (content or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    return text


def _parse_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        return float(str(value).replace(",", ".").strip())
    except (TypeError, ValueError):
        return None


def _split_long_unit(unit: str, limit: int) -> list[str]:
    if len(unit) <= limit:
        return [unit]
    tokens = re.findall(r"\S+\s*|\s+", unit)
    pieces: list[str] = []
    current = ""
    for token in tokens:
        if current and len(current) + len(token) > limit:
            pieces.append(current)
            current = token
        else:
            current += token
    if current:
        pieces.append(current)
    return pieces or [unit]


def _split_sentence_units(text: str) -> list[str]:
    """Делит текст на предложения, сохраняя все символы, пробелы и ремарки."""

    markers: list[str] = []

    def protect(match: re.Match[str]) -> str:
        markers.append(match.group(0))
        return f"\ue000{len(markers) - 1}\ue001"

    protected = DIRECTIVE_RE.sub(protect, text)
    raw_units: list[str] = []
    start = 0
    for match in _SENTENCE_BOUNDARY.finditer(protected):
        end = match.end()
        cursor = end
        while cursor < len(protected) and protected[cursor].isspace():
            cursor += 1
        raw_units.append(protected[start:cursor])
        start = cursor
    if start < len(protected):
        raw_units.append(protected[start:])

    split_units: list[str] = []
    for unit in raw_units:
        split_units.extend(_split_long_unit(unit, 2400))

    def restore(value: str) -> str:
        return _PROTECTED_MARKER.sub(
            lambda match: markers[int(match.group(1))], value
        )

    return [restore(unit) for unit in split_units if unit]


def _model_items(units: list[str]) -> list[tuple[int, str]]:
    items: list[tuple[int, str]] = []
    for index, unit in enumerate(units):
        plain = DIRECTIVE_RE.sub("", unit).strip()
        if not plain:
            continue
        display = re.sub(r"\s+", " ", plain)
        items.append((index, display))
    return items


def _group_items(
    items: list[tuple[int, str]],
    *,
    max_chars: int = LLM_GROUP_CHARS,
    max_items: int = MAX_UNITS_PER_GROUP,
) -> list[list[tuple[int, str]]]:
    groups: list[list[tuple[int, str]]] = []
    current: list[tuple[int, str]] = []
    size = 0
    for item in items:
        length = len(item[1]) + 6
        if current and (size + length > max_chars or len(current) >= max_items):
            groups.append(current)
            current = []
            size = 0
        current.append(item)
        size += length
    if current:
        groups.append(current)
    return groups


def _has_leading_style_marker(unit: str) -> bool:
    rest = unit.lstrip()
    while rest.startswith("[["):
        match = DIRECTIVE_RE.match(rest)
        if not match:
            break
        kind = match.group(0)[2:-2].partition(":")[0].strip().casefold().replace("ё", "е")
        if kind in STYLE_DIRECTIVES:
            return True
        rest = rest[match.end() :].lstrip()
    return False


def _parse_plan(content: str) -> list[dict[str, Any]]:
    text = _strip_code_fences(content)
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise DirectorValidationError("модель вернула не JSON") from exc
    if isinstance(data, dict):
        markers = data.get("markers")
    elif isinstance(data, list):
        markers = data
    else:
        markers = None
    if not isinstance(markers, list):
        raise DirectorValidationError("в ответе нет массива markers")
    return [item for item in markers if isinstance(item, dict)]


def _validate_emotion(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    key, _custom = resolve_style_directive(value)
    return None if key == "custom" else key


def _apply_suggestions(
    units: list[str],
    suggestions: dict[int, dict[str, Any]],
) -> tuple[str, list[str]]:
    added: list[str] = []
    output: list[str] = []
    for index, unit in enumerate(units):
        suggestion = suggestions.get(index) or {}
        emotion = suggestion.get("emotion")
        if emotion and not _has_leading_style_marker(unit):
            leading = re.match(r"\s*", unit)
            leading_text = leading.group(0) if leading else ""
            rest = unit[len(leading_text) :]
            marker = f"[[эмоция: {emotion}]]"
            unit = f"{leading_text}{marker} {rest}"
            added.append(marker)
        pause = suggestion.get("pause")
        if pause is not None:
            trailing = re.search(r"\s*$", unit)
            trailing_text = trailing.group(0) if trailing else ""
            cut = len(unit) - len(trailing_text)
            marker = f"[[пауза: {float(pause):.1f}]]"
            unit = f"{unit[:cut]} {marker}{trailing_text}"
            added.append(marker)
        output.append(unit)
    return "".join(output), added


def _ollama_base() -> str:
    return (
        os.environ.get("RUNA_OLLAMA_URL")
        or os.environ.get("OLLAMA_HOST")
        or DEFAULT_OLLAMA_URL
    ).rstrip("/")


def _find_ollama() -> str | None:
    value = os.environ.get("RUNA_OLLAMA_EXE")
    if value and Path(value).is_file():
        return value
    found = shutil.which("ollama")
    if found:
        return found
    candidates = [
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama.exe",
        Path(os.environ.get("ProgramFiles", "")) / "Ollama" / "ollama.exe",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return None


def list_models() -> list[str]:
    try:
        response = requests.get(f"{_ollama_base()}/api/tags", timeout=3)
        response.raise_for_status()
        data = response.json()
    except Exception as exc:  # noqa: BLE001
        raise DirectorError(
            "Локальная Ollama не отвечает. Запустите Ollama и повторите попытку."
        ) from exc
    return [
        str(item.get("name", ""))
        for item in data.get("models", [])
        if item.get("name")
    ]


def ollama_status(force: bool = False, ttl: float = 10.0) -> dict[str, Any]:
    if not force:
        cached = _STATUS_CACHE.get("value")
        if cached is not None and time.time() - float(_STATUS_CACHE.get("at") or 0) < ttl:
            return dict(cached)
    try:
        tags = requests.get(f"{_ollama_base()}/api/tags", timeout=1.5)
        tags.raise_for_status()
        names = [item.get("name", "") for item in tags.json().get("models", [])]
        value: dict[str, Any] = {
            "available": True,
            "models": names,
            "url": _ollama_base(),
        }
    except Exception:
        value = {"available": False, "models": [], "url": _ollama_base()}
    _STATUS_CACHE["at"] = time.time()
    _STATUS_CACHE["value"] = value
    return dict(value)


def _ensure_ollama(timeout: float = 25.0) -> None:
    try:
        list_models()
        return
    except DirectorError:
        pass
    with _OLLAMA_START_LOCK:
        try:
            list_models()
            return
        except DirectorError:
            pass
        executable = _find_ollama()
        if not executable:
            raise DirectorError(
                "Ollama не установлена. Скачайте её с ollama.com/download "
                "или укажите путь в RUNA_OLLAMA_EXE."
            )
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            subprocess.Popen(
                [executable, "serve"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creation_flags,
                close_fds=True,
            )
        except OSError as exc:
            raise DirectorError(f"Не удалось запустить Ollama: {exc}") from exc
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                list_models()
                _STATUS_CACHE["at"] = 0.0
                return
            except DirectorError:
                time.sleep(0.7)
        raise DirectorError("Ollama не запустилась за отведённое время.")


def _select_model(models: list[str]) -> str:
    preferred = os.environ.get("RUNA_OLLAMA_MODEL") or DEFAULT_OLLAMA_MODEL
    if preferred in models:
        return preferred
    if models:
        return models[0]
    raise DirectorError(
        "В Ollama нет моделей. Выполните: ollama pull qwen2.5:3b-instruct"
    )


def _chat_json(
    system_prompt: str,
    user_text: str,
    model: str,
    *,
    temperature: float,
) -> str:
    options: dict[str, Any] = {
        "temperature": temperature,
        "num_ctx": 4096,
        "num_predict": 700,
        "top_p": 0.8,
    }
    raw_gpu = os.environ.get("RUNA_OLLAMA_NUM_GPU")
    if raw_gpu is None or not raw_gpu.strip():
        options["num_gpu"] = 0
    else:
        try:
            options["num_gpu"] = int(raw_gpu)
        except ValueError:
            options["num_gpu"] = 0
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_text},
        ],
        "stream": False,
        "format": "json",
        "options": options,
        "keep_alive": "5m",
    }
    try:
        response = requests.post(
            f"{_ollama_base()}/api/chat",
            json=payload,
            timeout=600,
        )
    except requests.RequestException as exc:
        raise DirectorError(f"Ошибка связи с Ollama: {exc}") from exc
    if response.status_code != 200:
        detail = response.text.strip().replace("\n", " ")[:400]
        raise DirectorError(f"Ollama вернула ошибку ({response.status_code}): {detail}")
    try:
        data = response.json()
        return str(data.get("message", {}).get("content") or "")
    except ValueError as exc:
        raise DirectorError("Ollama вернула некорректный JSON") from exc


def _add_hint(system_prompt: str, hint: str) -> str:
    hint = re.sub(r"\s+", " ", (hint or "").strip())[:300]
    if not hint:
        return system_prompt
    return (
        system_prompt
        + "\n\nПожелание режиссёра для этой сцены: "
        + hint
        + ". Учти его при выборе эмоций. Формат ответа не меняй."
    )


def _plan_group(
    group: list[tuple[int, str]],
    *,
    model: str,
    system_prompt: str,
) -> list[dict[str, Any]]:
    numbered = "\n".join(
        f"[{index}] {display}"
        for index, (_unit_index, display) in enumerate(group, start=1)
    )
    user_text = f"Предложения:\n{numbered}"
    content = _chat_json(system_prompt, user_text, model, temperature=0.1)
    try:
        return _parse_plan(content)
    except DirectorValidationError as first_error:
        retry_prompt = (
            system_prompt
            + "\n\nВНИМАНИЕ: предыдущий ответ был недействителен ("
            + str(first_error)
            + "). Верни строго JSON вида {\"markers\": [...]}."
        )
        content = _chat_json(retry_prompt, user_text, model, temperature=0.0)
        try:
            return _parse_plan(content)
        except DirectorValidationError as second_error:
            raise DirectorError(
                "Ollama вернула некорректный план ремарок. Попробуйте ещё раз или "
                "сократите текст."
            ) from second_error


def generate_markup(
    text: str,
    *,
    hint: str = "",
    progress: Progress | None = None,
    check_cancel: CancelCheck | None = None,
) -> dict[str, Any]:
    """Возвращает текст с новыми ремарками, не меняя слова и пунктуацию."""

    text = (text or "").strip()
    if not text:
        raise DirectorError("Нет текста для режиссуры")
    _ensure_ollama()
    models = list_models()
    model = _select_model(models)
    units = _split_sentence_units(text)
    items = _model_items(units)
    if not items:
        raise DirectorError("Нет текста для режиссуры")
    groups = _group_items(items)
    system_prompt = _add_hint(SYSTEM_PROMPT, hint)
    suggestions: dict[int, dict[str, Any]] = {}
    total = len(groups)

    for group_index, group in enumerate(groups):
        if check_cancel:
            check_cancel()
        if progress:
            progress(
                (group_index / total) * 0.95,
                f"Авторежиссёр: фрагмент {group_index + 1} из {total}",
            )
        markers = _plan_group(group, model=model, system_prompt=system_prompt)
        for marker in markers:
            raw_sentence = marker.get("sentence")
            if isinstance(raw_sentence, bool):
                continue
            try:
                local_index = int(raw_sentence)
            except (TypeError, ValueError):
                continue
            if local_index < 1 or local_index > len(group):
                continue
            unit_index = group[local_index - 1][0]
            entry = suggestions.setdefault(unit_index, {})

            emotion = _validate_emotion(marker.get("emotion"))
            if emotion and "emotion" not in entry:
                entry["emotion"] = emotion

            raw_pause = marker.get("pause")
            seconds = _parse_float(raw_pause)
            if seconds is not None:
                if 0.3 <= seconds <= 3.0 and "pause" not in entry:
                    entry["pause"] = round(seconds, 1)
                elif "pause" not in entry:
                    entry["invalid_pause"] = True

    # Пауза в самом конце главы не нужна — там уже есть естественная тишина.
    if items:
        suggestions.get(items[-1][0], {}).pop("pause", None)

    result, added = _apply_suggestions(units, suggestions)
    if re.sub(r"\s+", "", DIRECTIVE_RE.sub("", text)) != re.sub(
        r"\s+", "", DIRECTIVE_RE.sub("", result)
    ):
        raise DirectorError("Проверка текста не прошла: содержимое главы изменилось.")
    if progress:
        progress(0.99, "Проверяю разметку…")
    added_emotions = sum(
        1
        for marker in added
        if marker[2:-2].split(":", 1)[0].strip().casefold().replace("ё", "е")
        in STYLE_DIRECTIVES
    )
    added_pauses = sum(
        1
        for marker in added
        if marker[2:-2].split(":", 1)[0].strip().casefold().replace("ё", "е")
        in PAUSE_DIRECTIVES
    )
    return {
        "text": result,
        "added_emotions": added_emotions,
        "added_pauses": added_pauses,
        "added_markers": added,
        "chunks": total,
        "model": model,
    }
