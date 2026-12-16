"""Аудио-утилиты: WAV-поток, склейка, экспорт через ffmpeg."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import wave
import zipfile
from pathlib import Path
from typing import Iterable, Sequence

import numpy as np
import soundfile as sf

from .config import SAMPLE_RATE
from .paths import PROJECT_ROOT


class AudioError(RuntimeError):
    pass


def write_wav(path: Path | str, audio: np.ndarray, sample_rate: int = SAMPLE_RATE) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    data = np.asarray(audio, dtype=np.float32).reshape(-1)
    sf.write(str(target), np.clip(data, -1.0, 1.0), int(sample_rate), subtype="PCM_16")


def read_wav(path: Path | str) -> tuple[np.ndarray, int]:
    data, sample_rate = sf.read(str(path), dtype="float32", always_2d=False)
    return np.asarray(data, dtype=np.float32).reshape(-1), int(sample_rate)


def duration(path: Path | str) -> float:
    info = sf.info(str(path))
    return float(info.frames) / float(info.samplerate)


def _to_i16(audio: np.ndarray) -> bytes:
    data = np.asarray(audio, dtype=np.float32).reshape(-1)
    return (np.clip(data, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()


class WavSink:
    """Потоковая запись WAV, чтобы не держать целую главу в памяти."""

    def __init__(self, path: Path | str, sample_rate: int = SAMPLE_RATE) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.sample_rate = int(sample_rate)
        self._writer = wave.open(str(self.path), "wb")
        self._writer.setnchannels(1)
        self._writer.setsampwidth(2)
        self._writer.setframerate(self.sample_rate)
        self.frames = 0

    def write(self, audio: np.ndarray) -> None:
        data = np.asarray(audio, dtype=np.float32).reshape(-1)
        if data.size == 0:
            return
        self._writer.writeframesraw(_to_i16(data))
        self.frames += int(data.size)

    def silence(self, seconds: float) -> None:
        if seconds <= 0:
            return
        count = int(round(seconds * self.sample_rate))
        if count <= 0:
            return
        self._writer.writeframesraw(b"\x00\x00" * count)
        self.frames += count

    def close(self) -> None:
        if self._writer is not None:
            self._writer.close()
            self._writer = None

    def __enter__(self) -> "WavSink":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


def write_silence(path: Path | str, seconds: float, sample_rate: int = SAMPLE_RATE) -> None:
    with WavSink(path, sample_rate) as sink:
        sink.silence(seconds)


_TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}


def slugify(value: str, fallback: str = "audiobook") -> str:
    text = (value or "").strip().casefold()
    text = "".join(_TRANSLIT.get(ch, ch) for ch in text)
    text = re.sub(r"[^a-z0-9]+", "_", text).strip("_")
    return (text[:70] or fallback).strip("_") or fallback


def find_ffmpeg() -> str | None:
    """Ищет ffmpeg в PATH, рядом с проектом и в известных местах установки."""

    for env_name in ("RUNA_FFMPEG", "FFMPEG_BINARY"):
        value = os.environ.get(env_name)
        if value and Path(value).is_file():
            return value
    found = shutil.which("ffmpeg")
    if found:
        return found
    candidates = [
        PROJECT_ROOT / "tools" / "ffmpeg" / "bin" / "ffmpeg.exe",
        PROJECT_ROOT / "ffmpeg" / "bin" / "ffmpeg.exe",
        Path(r"D:\AI\ffmpeg\bin\ffmpeg.exe"),
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return None


def ffmpeg_available() -> bool:
    return find_ffmpeg() is not None


def _run_ffmpeg(args: Sequence[str], *, timeout: float = 3600) -> None:
    binary = find_ffmpeg()
    if not binary:
        raise AudioError("ffmpeg не найден в PATH — экспорт MP3/M4B недоступен")
    try:
        result = subprocess.run(
            [binary, "-y", "-hide_banner", "-loglevel", "error", *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        raise AudioError("ffmpeg не найден") from exc
    except subprocess.TimeoutExpired as exc:
        raise AudioError("ffmpeg не завершил экспорт за отведённое время") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip().splitlines()
        raise AudioError("Ошибка ffmpeg: " + (detail[-1] if detail else "неизвестная ошибка"))


def _concat_line(path: Path) -> str:
    posix = path.resolve().as_posix().replace("'", "'\\''")
    return f"file '{posix}'"


def _build_concat_list(
    audio_paths: Sequence[Path],
    *,
    target: Path,
    gap: float,
    gap_file: Path,
) -> tuple[Path, list[tuple[float, float, int]]]:
    """Создаёт concat.txt и возвращает интервалы глав (start, end, index)."""

    lines: list[str] = []
    intervals: list[tuple[float, float, int]] = []
    cursor = 0.0
    for index, path in enumerate(audio_paths):
        start = cursor
        lines.append(_concat_line(path))
        lines.append(f"duration {duration(path):.6f}")
        cursor += duration(path)
        end = cursor
        intervals.append((start, end, index))
        if index < len(audio_paths) - 1:
            if gap > 0:
                lines.append(_concat_line(gap_file))
                lines.append(f"duration {gap:.6f}")
                cursor += gap
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return target, intervals


def _ffmetadata_escape(value: str) -> str:
    text = re.sub(r"\s+", " ", value or "").strip()
    for char in ("\\", "=", ";", "#"):
        text = text.replace(char, "\\" + char)
    return text


def export_wav(
    audio_paths: Sequence[Path],
    out_path: Path,
    *,
    gap: float = 0.5,
    sample_rate: int = SAMPLE_RATE,
) -> float:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with WavSink(out_path, sample_rate) as sink:
        for index, path in enumerate(audio_paths):
            audio, rate = read_wav(path)
            if rate != sample_rate:
                raise AudioError("Частота файлов глав не совпадает с ожидаемой")
            sink.write(audio)
            if index < len(audio_paths) - 1:
                sink.silence(gap)
    return duration(out_path)


def _prepare_export_files(
    tmp_dir: Path,
    audio_paths: Sequence[Path],
    *,
    gap: float,
    chapter_titles: Sequence[str],
    title: str,
    author: str,
) -> tuple[Path, list[tuple[float, float, int]], Path]:
    tmp_dir.mkdir(parents=True, exist_ok=True)
    gap_file = tmp_dir / "_gap.wav"
    write_silence(gap_file, gap)
    concat_path = tmp_dir / "concat.txt"
    concat_path, intervals = _build_concat_list(
        audio_paths, target=concat_path, gap=gap, gap_file=gap_file
    )
    meta_lines = [
        ";FFMETADATA1",
        f"title={_ffmetadata_escape(title)}",
        f"artist={_ffmetadata_escape(author)}",
        f"album={_ffmetadata_escape(title)}",
        "genre=Audiobook",
    ]
    for start, end, index in intervals:
        chapter_title = (
            chapter_titles[index] if index < len(chapter_titles) else f"Глава {index + 1}"
        )
        meta_lines.extend(
            [
                "[CHAPTER]",
                "TIMEBASE=1/1000",
                f"START={int(round(start * 1000))}",
                f"END={int(round(end * 1000))}",
                f"title={_ffmetadata_escape(chapter_title)}",
            ]
        )
    meta_path = tmp_dir / "metadata.txt"
    meta_path.write_text("\n".join(meta_lines) + "\n", encoding="utf-8")
    return concat_path, intervals, meta_path


def _sequence_duration(audio_paths: Sequence[Path], gap: float) -> float:
    total = sum(duration(path) for path in audio_paths)
    return total + max(0, len(audio_paths) - 1) * gap


def export_mp3(
    audio_paths: Sequence[Path],
    out_path: Path,
    *,
    title: str,
    author: str,
    chapter_titles: Sequence[str],
    tmp_dir: Path,
    gap: float = 0.5,
    bitrate: str = "192k",
) -> float:
    concat_path, _intervals, _meta_path = _prepare_export_files(
        tmp_dir, audio_paths, gap=gap, chapter_titles=chapter_titles, title=title, author=author
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    _run_ffmpeg(
        [
            "-f", "concat", "-safe", "0", "-i", str(concat_path),
            "-metadata", f"title={title}",
            "-metadata", f"artist={author}",
            "-metadata", f"album={title}",
            "-metadata", "genre=Audiobook",
            "-ar", str(SAMPLE_RATE), "-ac", "1",
            "-c:a", "libmp3lame", "-b:a", bitrate,
            "-id3v2_version", "3",
            str(out_path),
        ]
    )
    return _sequence_duration(audio_paths, gap)


def export_m4b(
    audio_paths: Sequence[Path],
    out_path: Path,
    *,
    title: str,
    author: str,
    chapter_titles: Sequence[str],
    tmp_dir: Path,
    gap: float = 0.5,
    bitrate: str = "128k",
) -> float:
    concat_path, _intervals, meta_path = _prepare_export_files(
        tmp_dir, audio_paths, gap=gap, chapter_titles=chapter_titles, title=title, author=author
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    _run_ffmpeg(
        [
            "-f", "concat", "-safe", "0", "-i", str(concat_path),
            "-i", str(meta_path),
            "-map_metadata", "1", "-map_chapters", "1",
            "-c:a", "aac", "-b:a", bitrate,
            "-movflags", "+faststart",
            str(out_path),
        ]
    )
    return _sequence_duration(audio_paths, gap)


def encode_mp3(
    wav_path: Path,
    out_path: Path,
    *,
    title: str,
    artist: str,
    album: str,
    bitrate: str = "192k",
) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    _run_ffmpeg(
        [
            "-i", str(wav_path),
            "-metadata", f"title={title}",
            "-metadata", f"artist={artist}",
            "-metadata", f"album={album}",
            "-metadata", "genre=Audiobook",
            "-c:a", "libmp3lame", "-b:a", bitrate,
            "-id3v2_version", "3",
            str(out_path),
        ]
    )


def export_zip_mp3(
    audio_paths: Sequence[Path],
    chapter_titles: Sequence[str],
    out_path: Path,
    *,
    title: str,
    author: str,
    tmp_dir: Path,
) -> float:
    mp3_dir = tmp_dir / "mp3"
    mp3_dir.mkdir(parents=True, exist_ok=True)
    files: list[Path] = []
    total = 0.0
    for index, wav_path in enumerate(audio_paths):
        chapter_title = chapter_titles[index] if index < len(chapter_titles) else f"Глава {index + 1}"
        mp3_path = mp3_dir / f"{index + 1:02d} - {slugify(chapter_title, 'glava')}.mp3"
        encode_mp3(
            wav_path,
            mp3_path,
            title=chapter_title,
            artist=author,
            album=title,
        )
        files.append(mp3_path)
        total += duration(wav_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for file_path in files:
            archive.write(file_path, arcname=file_path.name)
        archive.writestr(
            "README.txt",
            f"{title}\n{author}\n\nАудиокнига создана в студии «Руна».\n",
        )
    return total
