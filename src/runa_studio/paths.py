"""Пути приложения."""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import quote

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def data_dir() -> Path:
    path = Path(os.environ.get("RUNA_DATA_DIR") or (PROJECT_ROOT / "data"))
    path.mkdir(parents=True, exist_ok=True)
    return path.resolve()


def model_dir() -> Path:
    path = Path(os.environ.get("RUNA_MODEL_DIR") or (PROJECT_ROOT / "models" / "VoxCPM2"))
    path.mkdir(parents=True, exist_ok=True)
    return path.resolve()


def web_dir() -> Path:
    return Path(__file__).resolve().parent / "web"


def data_subdir(*parts: str) -> Path:
    path = data_dir().joinpath(*parts)
    path.mkdir(parents=True, exist_ok=True)
    return path


def rel_data(path: Path | str) -> str:
    """Путь относительно data_dir в POSIX-виде (для хранения в БД)."""

    candidate = Path(path)
    try:
        return candidate.resolve().relative_to(data_dir()).as_posix()
    except ValueError:
        return candidate.as_posix()


def abs_data(relative: str | Path) -> Path:
    return (data_dir() / Path(relative)).resolve()


def media_url(relative: str | Path | None) -> str | None:
    if not relative:
        return None
    return "/api/audio/" + quote(Path(relative).as_posix(), safe="/")
