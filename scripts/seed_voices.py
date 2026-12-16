"""Создаёт референсные образцы для базовых голосов.

Запускать из корня проекта:
    .venv\\Scripts\\python.exe scripts\\seed_voices.py

Первый запуск загружает VoxCPM2 и генерирует 4 коротких образца (обычно 2–4
минуты на RTX 3050). Повторный запуск пропускает уже готовые голоса.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from runa_studio import db  # noqa: E402
from runa_studio.audio import write_wav  # noqa: E402
from runa_studio.config import DEFAULT_SEED  # noqa: E402
from runa_studio.engine import VoxCPMEngine  # noqa: E402
from runa_studio.paths import data_subdir, rel_data  # noqa: E402

REFERENCE_TEXT = (
    "Здравствуйте. Я буду рассказывать вам эту историю. "
    "Устраивайтесь поудобнее — мы начинаем."
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--force", action="store_true", help="Пересоздать все образцы")
    parser.add_argument(
        "--device", default="auto", help="cuda, cpu или auto (по умолчанию auto)"
    )
    args = parser.parse_args()

    db.init_db()
    voices = [voice for voice in db.list_voices() if voice["kind"] == "preset"]
    todo = [voice for voice in voices if args.force or not voice["has_reference"]]
    if not todo:
        print("Все базовые голоса уже готовы.")
        return 0

    engine = VoxCPMEngine(device=args.device)
    started = time.time()
    print("Загружаю VoxCPM2 (первый запуск может занять 1–2 минуты)…", flush=True)
    engine.ensure_loaded()
    print(f"Модель загружена за {time.time() - started:.1f} с", flush=True)

    for voice in todo:
        print(f"Создаю образец: {voice['name']}…", flush=True)
        audio = engine.design_reference(
            voice["description"],
            voice["sample_text"] or REFERENCE_TEXT,
            seed=DEFAULT_SEED + int(voice["id"]),
        )
        voice_dir = data_subdir("voices", str(voice["id"]))
        target = voice_dir / "reference.wav"
        temp = voice_dir / "reference.tmp.wav"
        write_wav(temp, audio, engine._sample_rate)
        os.replace(temp, target)
        relative = rel_data(target)
        db.set_voice_reference(
            int(voice["id"]),
            reference_path=relative,
            preview_path=relative,
            sample_text=voice["sample_text"] or REFERENCE_TEXT,
        )
        print(f"  готово: {len(audio) / engine._sample_rate:.1f} с", flush=True)

    print(f"Всего готово: {len(todo)} голос(ов) за {time.time() - started:.1f} с")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
