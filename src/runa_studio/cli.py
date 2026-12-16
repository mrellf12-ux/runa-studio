"""Командная строка студии «Руна»."""

from __future__ import annotations

import argparse
import sys
import threading
import webbrowser
import shutil

from . import __version__, audio as audio_utils
from .config import APP_NAME, DEFAULT_HOST, DEFAULT_PORT
from .paths import data_dir, model_dir


def _serve(args: argparse.Namespace) -> int:
    import uvicorn

    url = f"http://{args.host}:{args.port}/"
    print(f"{APP_NAME} — студия озвучки")
    print(f"Откройте интерфейс: {url}")
    print("Остановить: Ctrl+C")
    if args.open:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    uvicorn.run(
        "runa_studio.app:app",
        host=args.host,
        port=args.port,
        log_level=args.log_level,
        access_log=False,
    )
    return 0


def _doctor(args: argparse.Namespace) -> int:
    from .engine import VoxCPMEngine

    engine = VoxCPMEngine()
    print(f"{APP_NAME} {__version__}")
    print(f"Данные: {data_dir()}")
    print(f"Модель: {model_dir()}")
    print(f"Модель на диске: {'OK' if engine._model_present() else 'НЕТ'}")
    print(f"ffmpeg: {'OK' if audio_utils.ffmpeg_available() else 'не найден (MP3/M4B недоступны)'}")
    try:
        import torch

        print(f"PyTorch: {torch.__version__}, CUDA: {torch.version.cuda}")
        if torch.cuda.is_available():
            name = torch.cuda.get_device_name(0)
            free, total = torch.cuda.mem_get_info()
            print(
                f"GPU: {name}, свободно {free / 1e9:.1f} из {total / 1e9:.1f} ГБ"
            )
        else:
            print("GPU недоступна, синтез будет очень медленным на CPU")
    except Exception as exc:  # noqa: BLE001
        print(f"PyTorch недоступен: {exc}")
    try:
        import voxcpm  # noqa: F401

        print("VoxCPM2: установлен")
    except Exception as exc:  # noqa: BLE001
        print(f"VoxCPM2 не установлен: {exc}")
    return 0


def _desktop(args: argparse.Namespace) -> int:
    from .desktop import main as desktop_main

    return desktop_main()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="runa",
        description="Руна — локальная студия русской озвучки и аудиокниг.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    subparsers = parser.add_subparsers(dest="command")

    serve = subparsers.add_parser("serve", help="Запустить веб-интерфейс студии")
    serve.add_argument("--host", default=DEFAULT_HOST)
    serve.add_argument("--port", type=int, default=DEFAULT_PORT)
    serve.add_argument("--open", action="store_true", help="Открыть браузер")
    serve.add_argument("--log-level", default="warning")
    serve.set_defaults(func=_serve)

    doctor = subparsers.add_parser("doctor", help="Проверить окружение")
    doctor.set_defaults(func=_doctor)

    desktop = subparsers.add_parser("desktop", help="Открыть нативное окно (pywebview)")
    desktop.set_defaults(func=_desktop)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not hasattr(args, "func"):
        args = parser.parse_args(["serve"])
    try:
        return int(args.func(args) or 0)
    except KeyboardInterrupt:
        print("\nВыход.")
        return 130
    except Exception as exc:  # noqa: BLE001
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1
