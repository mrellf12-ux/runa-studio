"""Запуск сервера «Руны» без установки пакета (используется лаунчером)."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from runa_studio.cli import main  # noqa: E402


if __name__ == "__main__":
    arguments = sys.argv[1:]
    # Лаунчер передаёт только флаги сервера (--host/--port); без подкоманды
    # запускаем serve. При этом run_server.py doctor тоже остаётся удобным.
    if not arguments or arguments[0].startswith("-"):
        arguments = ["serve", *arguments]
    raise SystemExit(main(arguments))
