"""Анализ реплик и расстановка голосовых ремарок для диалогов."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from .textproc import DIRECTIVE_RE

VOICE_MARKER_RE = re.compile(
    r"\[\[\s*(?:голос|голоса|voice)\s*:[^\]]*\]\]", re.IGNORECASE
)
UNKNOWN_SPEAKER = "Без имени"

_SPEECH_START_RE = re.compile(r"^\s*(?:[—–-]\s*|[«\"„]\s*)")
_NAME_COLON_RE = re.compile(
    r"^\s*([А-ЯЁ][А-ЯЁа-яё-]+(?:\s+[А-ЯЁ][А-ЯЁа-яё-]+){0,2})\s*:\s+\S"
)
_SPEECH_VERBS = (
    r"сказал|сказала|сказали|ответил|ответила|ответили|спросил|спросила|спросили|"
    r"произнёс|произнесла|произнесли|прошептал|прошептала|прошептали|"
    r"крикнул|крикнула|крикнули|заметил|заметила|заметили|продолжил|продолжила|"
    r"продолжили|повторил|повторила|повторили|проговорил|проговорила|проговорили|"
    r"воскликнул|воскликнула|воскликнули|буркнул|буркнула|буркнули|"
    r"усмехнулся|усмехнулась|усмехнулись|улыбнулся|улыбнулась|улыбнулись|"
    r"вздохнул|вздохнула|вздохнули|кивнул|кивнула|кивнули|добавил|добавила|"
    r"добавили|закричал|закричала|закричали|рявкнул|рявкнула|рявкнули|"
    r"процедил|процедила|процедили"
)
_ATTRIBUTION_RE = re.compile(
    rf"(?:[—–,-]\s*)?(?:{_SPEECH_VERBS})\s+"
    r"([А-ЯЁ][а-яё]+(?:-[А-ЯЁа-яё]+)?(?:\s+[А-ЯЁ][а-яё]+(?:-[А-ЯЁа-яё]+)?)?)"
)
_ATTRIBUTION_ONLY_RE = re.compile(
    rf"^[—–-]\s*(?:{_SPEECH_VERBS})\s+"
    r"(?:[А-ЯЁ][а-яё]+(?:-[А-ЯЁа-яё]+)?(?:\s+[А-ЯЁ][а-яё]+)?|он|она|они|оно|я|ты|мы|вы)\b"
)

_SENTENCE_BOUNDARY = re.compile(r"[.!?…]+[»\"”')\]]*(?=\s|$)")
_PROTECTED_MARKER = re.compile(r"\ue000(\d+)\ue001")


@dataclass
class UnitInfo:
    index: int
    unit: str
    plain: str
    has_text: bool = False
    is_dialogue: bool = False
    is_attribution: bool = False
    speaker: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


def _clean_speaker(value: str) -> str:
    value = re.sub(r"\s+", " ", value or "").strip()
    value = value.strip(" \t\n\r.,;:!?—–-\"'«»„“”")
    return value[:80]


def _split_long_unit(unit: str, limit: int = 2400) -> list[str]:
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
    """Делит текст на предложения, сохраняя ремарки и все пробелы."""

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
        split_units.extend(_split_long_unit(unit))

    def restore(value: str) -> str:
        return _PROTECTED_MARKER.sub(
            lambda match: markers[int(match.group(1))], value
        )

    return [restore(unit) for unit in split_units if unit]


def _detect_speaker(text: str) -> str | None:
    match = _NAME_COLON_RE.match(text)
    if match:
        return _clean_speaker(match.group(1))
    matches = list(_ATTRIBUTION_RE.finditer(text))
    if matches:
        return _clean_speaker(matches[-1].group(1))
    return None


def _classify_unit(index: int, unit: str) -> UnitInfo:
    plain = DIRECTIVE_RE.sub("", unit).strip()
    info = UnitInfo(index=index, unit=unit, plain=plain, has_text=bool(plain))
    if not plain:
        return info
    if _ATTRIBUTION_ONLY_RE.match(plain):
        info.is_attribution = True
        info.speaker = _detect_speaker(plain)
        return info
    if _SPEECH_START_RE.match(plain):
        info.is_dialogue = True
        info.speaker = _detect_speaker(plain)
        return info
    match = _NAME_COLON_RE.match(plain)
    if match:
        info.is_dialogue = True
        info.speaker = _clean_speaker(match.group(1))
    return info


def _classify_units(units: list[str]) -> list[UnitInfo]:
    infos = [_classify_unit(index, unit) for index, unit in enumerate(units)]
    last_dialogue: UnitInfo | None = None
    for info in infos:
        if not info.has_text:
            continue
        if info.is_attribution:
            if (
                last_dialogue is not None
                and last_dialogue.speaker is None
                and info.speaker
            ):
                last_dialogue.speaker = info.speaker
            last_dialogue = None
            continue
        if info.is_dialogue:
            last_dialogue = info
        else:
            last_dialogue = None
    return infos


def analyze_text(text: str) -> dict[str, Any]:
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    infos = _classify_units(_split_sentence_units(text))
    speakers: dict[str, dict[str, Any]] = {}
    dialogue_count = 0
    for info in infos:
        if not info.is_dialogue:
            continue
        dialogue_count += 1
        name = info.speaker or UNKNOWN_SPEAKER
        entry = speakers.setdefault(
            name, {"name": name, "count": 0, "samples": []}
        )
        entry["count"] += 1
        if info.plain and len(entry["samples"]) < 3:
            entry["samples"].append(info.plain[:220])
    ordered = sorted(
        speakers.values(),
        key=lambda item: (item["name"] == UNKNOWN_SPEAKER, -item["count"], item["name"]),
    )
    existing_markers = len(VOICE_MARKER_RE.findall(text))
    return {
        "dialogue_count": dialogue_count,
        "speakers": ordered,
        "existing_voice_markers": existing_markers,
    }


def apply_voice_markers(
    text: str,
    *,
    assignments: dict[str, int | None],
    voice_names: dict[int, str],
    primary_voice_id: int,
    primary_voice_name: str,
) -> tuple[str, int]:
    """Удаляет старые голосовые ремарки и расставляет новые по репликам."""

    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    without_voice = VOICE_MARKER_RE.sub("", text)
    units = _split_sentence_units(without_voice)
    infos = _classify_units(units)
    marker_count = 0
    current_voice_id = primary_voice_id
    output: list[str] = []
    for info in infos:
        unit = info.unit
        if not info.has_text:
            output.append(unit)
            continue
        desired_voice_id = primary_voice_id
        if info.is_dialogue:
            speaker = info.speaker or UNKNOWN_SPEAKER
            assigned = assignments.get(speaker)
            if assigned in voice_names:
                desired_voice_id = int(assigned)
        if desired_voice_id != current_voice_id:
            leading = re.match(r"\s*", unit)
            leading_text = leading.group(0) if leading else ""
            rest = unit[len(leading_text) :]
            voice_name = voice_names.get(desired_voice_id, primary_voice_name)
            unit = f"{leading_text}[[голос: {voice_name}]] {rest}"
            marker_count += 1
            current_voice_id = desired_voice_id
        output.append(unit)
    return "".join(output), marker_count
