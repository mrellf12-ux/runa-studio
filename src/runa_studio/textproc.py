"""Подготовка текста: ремарки, нормализация, нарезка на фрагменты."""

from __future__ import annotations

import ctypes
import hashlib
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .config import (
    CHUNK_CHARS,
    CFG_VALUE,
    DEFAULT_CHUNK_PAUSE,
    DEFAULT_SEED,
    ENGINE_NAME,
    INFERENCE_TIMESTEPS,
    MODEL_ID,
    RENDER_VERSION,
    SEGMENT_PAUSE,
)
from .styles import (
    DEFAULT_STYLE_KEY,
    resolve_style_directive,
    style_instruction,
)

DIRECTIVE_RE = re.compile(r"\[\[\s*([^\[\]]+?)\s*\]\]")
STYLE_DIRECTIVES = {"эмоция", "эмоции", "стиль", "тон", "emotion", "style", "tone"}
PAUSE_DIRECTIVES = {"пауза", "паузы", "pause"}
VOICE_DIRECTIVES = {"голос", "голоса", "voice"}
PRIMARY_VOICE_ALIASES = {
    "по умолчанию",
    "основной",
    "основной голос",
    "default",
    "primary",
    "narrator",
    "рассказчик",
    "рассказчица",
    "автор",
}


@dataclass
class ScriptSegment:
    text: str
    style_key: str
    style_custom: str
    pause_after: float | None = None
    voice_token: str | None = None


@dataclass
class TTSChunk:
    text: str
    style_instruction: str
    seed: int
    pause_after: float
    cache_key: str
    voice_id: int | None = None
    reference_path: str | None = None


VoiceResolver = Callable[[str], tuple[int | None, str | Path | None]]


def _norm_token(value: str) -> str:
    return " ".join((value or "").casefold().replace("ё", "е").split())


def is_primary_voice_token(token: str | None) -> bool:
    return bool(token) and _norm_token(token) in PRIMARY_VOICE_ALIASES


_NORMALIZER = None
_NORMALIZER_FAILED = False


def _short_path(path: str) -> str:
    if os.name != "nt":
        return path
    try:
        buffer = ctypes.create_unicode_buffer(2048)
        result = ctypes.windll.kernel32.GetShortPathNameW(path, buffer, len(buffer))
        if result:
            return buffer.value
    except Exception:
        pass
    return path


def _get_normalizer():
    global _NORMALIZER, _NORMALIZER_FAILED
    if _NORMALIZER is not None:
        return _NORMALIZER
    if _NORMALIZER_FAILED:
        return None
    try:
        # pymorphy3 (inside ru-normalizr) uses a C++ DAWG loader which may fail
        # to open dictionaries from a non-ASCII Windows path. Point it at the
        # 8.3 short path of the same directory first.
        import pymorphy3
        import pymorphy3_dicts_ru

        data = Path(pymorphy3_dicts_ru.__file__).parent / "data"
        morph = pymorphy3.MorphAnalyzer(path=_short_path(str(data)))
        original_cls = pymorphy3.MorphAnalyzer
        pymorphy3.MorphAnalyzer = lambda *args, **kwargs: morph

        from ru_normalizr import NormalizeOptions, Normalizer

        _NORMALIZER = Normalizer(
            NormalizeOptions(
                enable_first_word_decap=False,
                enable_url_normalization=False,
                remove_links=False,
            )
        )
        return _NORMALIZER
    except Exception:
        _NORMALIZER_FAILED = True
        return None


def normalize_text(text: str) -> str:
    """Разворачивает числа, даты, аббревиатуры; при сбое возвращает исходный текст."""

    normalizer = _get_normalizer()
    if normalizer is None:
        return text
    try:
        result = normalizer.normalize(text)
    except Exception:
        return text
    return result if isinstance(result, str) and result.strip() else text


def _parse_number(value: str) -> float | None:
    try:
        return float(value.replace(",", ".").strip())
    except ValueError:
        return None


def parse_script(raw_text: str, *, style_key: str, style_custom: str = "") -> list[ScriptSegment]:
    """Разбирает ремарки вида [[эмоция: шёпот]], [[пауза: 1.5]]."""

    text = (raw_text or "").replace("\r\n", "\n").replace("\r", "\n")
    segments: list[ScriptSegment] = []
    buffer: list[str] = []
    current_style_key = style_key or DEFAULT_STYLE_KEY
    current_style_custom = style_custom or ""
    current_voice_token: str | None = None
    last = 0

    def flush(pause: float | None) -> None:
        nonlocal buffer
        piece = "".join(buffer).strip()
        buffer = []
        if piece:
            segments.append(
                ScriptSegment(
                    text=piece,
                    style_key=current_style_key,
                    style_custom=current_style_custom,
                    pause_after=pause,
                    voice_token=current_voice_token,
                )
            )
        elif pause is not None and segments:
            previous = segments[-1]
            previous.pause_after = max(previous.pause_after or 0.0, pause)

    for match in DIRECTIVE_RE.finditer(text):
        buffer.append(text[last : match.start()])
        last = match.end()
        body = match.group(1).strip()
        kind, sep, value = body.partition(":")
        kind_normalized = kind.strip().casefold().replace("ё", "е")
        handled = False
        if sep:
            if kind_normalized in STYLE_DIRECTIVES:
                flush(None)
                current_style_key, current_style_custom = resolve_style_directive(value)
                handled = True
            elif kind_normalized in PAUSE_DIRECTIVES:
                seconds = _parse_number(value)
                if seconds is not None:
                    flush(max(0.0, min(20.0, seconds)))
                    handled = True
            elif kind_normalized in VOICE_DIRECTIVES:
                flush(None)
                current_voice_token = value.strip() or None
                handled = True
        if not handled:
            buffer.append(match.group(0))
    buffer.append(text[last:])
    flush(None)
    return segments


def voice_tokens(raw_text: str) -> list[str]:
    """Уникальные названия/ID голосов из ремарок [[голос: ...]]."""

    tokens: list[str] = []
    seen: set[str] = set()
    for segment in parse_script(raw_text, style_key=DEFAULT_STYLE_KEY):
        if segment.voice_token and segment.voice_token not in seen:
            seen.add(segment.voice_token)
            tokens.append(segment.voice_token)
    return tokens


def _split_sentences(text: str) -> list[str]:
    text = re.sub(r"[ \t\f\v]+", " ", text)
    pieces: list[str] = []
    for paragraph in re.split(r"\n+", text):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        parts = re.split(r"(?<=[.!?…])\s+(?=[A-ZА-ЯЁ«\"—–(])", paragraph)
        pieces.extend(part.strip() for part in parts if part.strip())
    return pieces


def _split_long_piece(piece: str, max_chars: int) -> list[str]:
    if len(piece) <= max_chars:
        return [piece]
    clauses = re.split(r"(?<=[,;:—–])\s+", piece)
    result: list[str] = []
    current = ""
    for clause in clauses:
        clause = clause.strip()
        if not clause:
            continue
        if len(clause) > max_chars:
            if current:
                result.append(current)
                current = ""
            words = clause.split()
            buff = ""
            for word in words:
                if len(word) > max_chars:
                    if buff:
                        result.append(buff)
                        buff = ""
                    for start in range(0, len(word), max_chars):
                        result.append(word[start : start + max_chars])
                    continue
                candidate = f"{buff} {word}".strip()
                if len(candidate) > max_chars and buff:
                    result.append(buff)
                    buff = word
                else:
                    buff = candidate
            if buff:
                result.append(buff)
        elif current and len(current) + 1 + len(clause) > max_chars:
            result.append(current)
            current = clause
        else:
            current = f"{current} {clause}".strip()
    if current:
        result.append(current)
    return [item for item in result if item]


def chunk_text(text: str, max_chars: int = CHUNK_CHARS) -> list[str]:
    """Аккуратно режет текст на фрагменты не длиннее max_chars."""

    clean = re.sub(r"[ \t\f\v]+", " ", (text or "").replace("\r", "\n")).strip()
    if not clean:
        return []
    chunks: list[str] = []
    current = ""

    def flush_current() -> None:
        nonlocal current
        if current.strip():
            chunks.append(current.strip())
        current = ""

    for sentence in _split_sentences(clean):
        for piece in _split_long_piece(sentence, max_chars):
            candidate = f"{current} {piece}".strip()
            if current and len(candidate) > max_chars:
                flush_current()
                current = piece
            else:
                current = candidate
    flush_current()
    return chunks


def voice_fingerprint(reference_path: str | Path | None) -> str:
    if not reference_path:
        return "no-ref"
    path = Path(reference_path)
    if not path.is_file():
        return "missing-ref"
    stat = path.stat()
    return f"{stat.st_size}:{stat.st_mtime_ns}"


def _hash_parts(parts: list[str]) -> str:
    digest = hashlib.sha1()
    for part in parts:
        digest.update(part.encode("utf-8", "replace"))
        digest.update(b"\x1f")
    return digest.hexdigest()


def make_chunks(
    raw_text: str,
    *,
    style_key: str,
    style_custom: str = "",
    normalize: bool = True,
    voice_ref_path: str | Path | None = None,
    max_chars: int = CHUNK_CHARS,
    seed_base: int = DEFAULT_SEED,
    primary_voice_id: int | None = None,
    voice_resolver: VoiceResolver | None = None,
) -> list[TTSChunk]:
    segments = parse_script(raw_text, style_key=style_key, style_custom=style_custom)
    chunks: list[TTSChunk] = []
    for seg_index, segment in enumerate(segments):
        segment_text = normalize_text(segment.text) if normalize else segment.text
        pieces = chunk_text(segment_text, max_chars=max_chars)
        if not pieces:
            continue
        instruction = style_instruction(segment.style_key, segment.style_custom)
        voice_id = primary_voice_id
        segment_reference = voice_ref_path
        if segment.voice_token and not is_primary_voice_token(segment.voice_token):
            if voice_resolver is None:
                raise ValueError(
                    f"Голос «{segment.voice_token}» указан в тексте, но выбор голосов недоступен"
                )
            voice_id, segment_reference = voice_resolver(segment.voice_token)
        ref_fp = voice_fingerprint(segment_reference)
        for piece_index, piece in enumerate(pieces):
            is_last = piece_index == len(pieces) - 1
            if not is_last:
                pause = DEFAULT_CHUNK_PAUSE
            elif segment.pause_after is not None:
                pause = segment.pause_after
            elif seg_index == len(segments) - 1:
                pause = 0.0
            else:
                pause = SEGMENT_PAUSE
            seed = (seed_base + len(chunks) * 17) & 0x7FFFFFFF
            cache_key = _hash_parts(
                [
                    RENDER_VERSION,
                    ENGINE_NAME,
                    MODEL_ID,
                    str(max_chars),
                    str(CFG_VALUE),
                    str(INFERENCE_TIMESTEPS),
                    str(voice_id or ""),
                    ref_fp,
                    instruction,
                    piece,
                    str(seed),
                ]
            )
            chunks.append(
                TTSChunk(
                    text=piece,
                    style_instruction=instruction,
                    seed=seed,
                    pause_after=pause,
                    cache_key=cache_key,
                    voice_id=voice_id,
                    reference_path=str(segment_reference) if segment_reference else None,
                )
            )
    return chunks


def chapter_render_hash(
    raw_text: str,
    *,
    voice_id: int | None,
    voice_ref_path: str | Path | None,
    style_key: str,
    style_custom: str = "",
    normalize: bool = True,
) -> str:
    return _hash_parts(
        [
            RENDER_VERSION,
            ENGINE_NAME,
            MODEL_ID,
            str(CHUNK_CHARS),
            str(CFG_VALUE),
            str(INFERENCE_TIMESTEPS),
            str(voice_id),
            voice_fingerprint(voice_ref_path),
            style_key or DEFAULT_STYLE_KEY,
            style_custom or "",
            "1" if normalize else "0",
            raw_text or "",
        ]
    )
