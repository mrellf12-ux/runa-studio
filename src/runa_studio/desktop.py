"""Нативное окно «Руны» + значок в системном трее (pywebview/pystray)."""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any

from .config import APP_NAME

ROOT = Path(__file__).resolve().parents[2]
APP_TITLE = f"{APP_NAME} — студия озвучки"
DEFAULT_PORT = 8787
_CONSOLE_AVAILABLE = sys.stdout is not None or sys.stderr is not None
log = logging.getLogger("runa.desktop")


def _log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def _prepare_output() -> None:
    """У pythonw нет stdout/stderr — направляем их в logs/."""

    logs = ROOT / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    try:
        if sys.stdout is None:
            sys.stdout = open(logs / "desktop.out.log", "a", encoding="utf-8", buffering=1)
        if sys.stderr is None:
            sys.stderr = open(logs / "desktop.err.log", "a", encoding="utf-8", buffering=1)
    except OSError:
        pass
    # Прогресс-бары tqdm не должны засорять лог десктопного процесса.
    os.environ.setdefault("TQDM_DISABLE", "1")


_DOTNET_CONFIG = """<?xml version="1.0" encoding="utf-8"?>
<configuration>
  <startup useLegacyV2RuntimeActivationPolicy="true">
    <supportedRuntime version="v4.0" sku=".NETFramework,Version=v4.8"/>
  </startup>
  <runtime>
    <loadFromRemoteSources enabled="true"/>
  </runtime>
</configuration>
"""


def _ensure_dotnet_config() -> None:
    """Разрешает .NET Framework загружать сборки из рабочей папки.

    DSH/Windows может помечать файлы проекта как «из интернета», и тогда
    pythonnet/pywebview не может загрузить свои .NET-сборки. Настройка
    действует только на Python-процессы данного базового интерпретатора.
    """

    base = Path(getattr(sys, "_base_executable", sys.executable))
    if not base.is_file():
        return
    for name in ("python.exe.config", "pythonw.exe.config"):
        target = base.parent / name
        if target.exists():
            continue
        try:
            target.write_text(_DOTNET_CONFIG, encoding="utf-8")
        except OSError as exc:
            _log(f"Не удалось записать {target.name} для pywebview: {exc}")


def _message_box(message: str, *, error: bool = True) -> None:
    _log(message)
    if not _CONSOLE_AVAILABLE and os.name == "nt":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(
                0, message, APP_TITLE, 0x10 if error else 0x40
            )
        except Exception:
            pass


def _find_window() -> int | None:
    if os.name != "nt":
        return None
    try:
        import ctypes

        hwnd = ctypes.windll.user32.FindWindowW(None, APP_TITLE)
        return int(hwnd) if hwnd else None
    except Exception:
        return None


def _focus_existing_window() -> bool:
    if os.name != "nt":
        return False
    try:
        import ctypes

        user32 = ctypes.windll.user32
        hwnd = user32.FindWindowW(None, APP_TITLE)
        if not hwnd:
            return False
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


def _request_json(url: str, timeout: float = 1.0) -> dict[str, Any] | None:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            if response.status != 200:
                return None
            return json.loads(response.read().decode("utf-8"))
    except Exception:
        return None


def _is_runa_server(base_url: str) -> bool:
    data = _request_json(base_url.rstrip("/") + "/api/status")
    return bool(data and data.get("app") == APP_NAME)


def _wait_for_server(base_url: str, timeout: float = 35.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _is_runa_server(base_url):
            return True
        time.sleep(0.4)
    return False


def _start_server(port: int) -> tuple[Any, threading.Thread]:
    import uvicorn

    from .app import app

    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        access_log=False,
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(
        target=server.run,
        name="runa-desktop-server",
        daemon=True,
    )
    thread.start()
    return server, thread


def _fallback_browser() -> int:
    """Если нет pywebview — запускаем обычный браузерный режим."""

    launcher = ROOT / "scripts" / "launch.ps1"
    if launcher.is_file() and os.name == "nt":
        powershell = Path(os.environ.get("WINDIR", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            subprocess.Popen(
                [
                    str(powershell),
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(launcher),
                ],
                creationflags=flags,
                close_fds=True,
            )
            return 0
        except OSError:
            pass
    webbrowser.open(f"http://127.0.0.1:{DEFAULT_PORT}/")
    return 0


def _start_tray(window: Any, icon_path: Path, quitting: threading.Event) -> Any:
    try:
        import pystray
        from PIL import Image
    except Exception as exc:
        _log(f"Значок в трее недоступен: {exc}")
        return None

    try:
        image = Image.open(icon_path)
        image.load()
        try:
            import pystray._win32 as pystray_win32

            win32 = getattr(pystray_win32, "win32", None)
            if win32 is not None and hasattr(win32, "ChangeWindowMessageFilterEx"):
                original_filter = win32.ChangeWindowMessageFilterEx

                def safe_filter(*args, **kwargs):
                    try:
                        return original_filter(*args, **kwargs)
                    except OSError:
                        return False

                win32.ChangeWindowMessageFilterEx = safe_filter
        except Exception:
            pass

        def show_window(icon=None, item=None) -> None:
            def run() -> None:
                try:
                    window.show()
                    window.restore()
                except Exception:
                    pass
                try:
                    import ctypes

                    user32 = ctypes.windll.user32
                    hwnd = user32.FindWindowW(None, APP_TITLE)
                    if hwnd:
                        user32.ShowWindow(hwnd, 9)
                        user32.SetForegroundWindow(hwnd)
                except Exception:
                    pass

            threading.Thread(target=run, daemon=True).start()

        def open_browser(icon=None, item=None) -> None:
            webbrowser.open(window.original_url or f"http://127.0.0.1:{DEFAULT_PORT}/")

        def exit_app(icon=None, item=None) -> None:
            quitting.set()
            try:
                if icon is not None:
                    icon.stop()
            except Exception:
                pass
            try:
                window.destroy()
            except Exception:
                threading.Thread(target=lambda: window.destroy(), daemon=True).start()

        menu = pystray.Menu(
            pystray.MenuItem("Открыть «Руну»", show_window, default=True),
            pystray.MenuItem("Открыть в браузере", open_browser),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Выход", exit_app),
        )
        icon = pystray.Icon("runa-studio", image, APP_TITLE, menu)
        ready = threading.Event()
        errors: list[BaseException] = []

        def tray_setup(current: Any) -> None:
            current.visible = True
            ready.set()

        def run_tray() -> None:
            try:
                icon.run(setup=tray_setup)
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)
                ready.set()

        threading.Thread(target=run_tray, name="runa-tray", daemon=True).start()
        if not ready.wait(4.0) or errors or not getattr(icon, "visible", False):
            if errors:
                _log(f"Значок в трее не запустился: {errors[0]}")
            else:
                _log("Значок в трее не запустился за 4 секунды")
            try:
                icon.stop()
            except Exception:
                pass
            return None
        return icon
    except Exception as exc:
        _log(f"Не удалось создать значок в трее: {exc}")
        return None


def main() -> int:
    _prepare_output()
    try:
        port = int(os.environ.get("RUNA_PORT", str(DEFAULT_PORT)))
    except ValueError:
        port = DEFAULT_PORT
    base_url = f"http://127.0.0.1:{port}/"

    if _focus_existing_window():
        return 0

    _ensure_dotnet_config()
    try:
        import webview
        # Без этого pywebview отменяет все загрузки: и «Скачать WAV»,
        # и ссылки на готовые WAV/MP3/M4B/ZIP ничего не делают.
        webview.settings["ALLOW_DOWNLOADS"] = True
    except Exception as exc:
        _log(f"pywebview недоступен ({exc}); открываю браузерный режим.")
        return _fallback_browser()

    server = None
    server_thread = None
    if not _is_runa_server(base_url):
        try:
            server, server_thread = _start_server(port)
        except Exception as exc:
            _message_box(f"Не удалось запустить сервер «Руны»:\n{exc}")
            return 1
        if not _wait_for_server(base_url):
            if server is not None:
                server.should_exit = True
            _message_box(
                "Сервер «Руны» не ответил за 35 секунд.\n"
                "Посмотрите logs\\desktop.err.log."
            )
            return 1

    icon_path = ROOT / "src" / "runa_studio" / "web" / "favicon.ico"
    try:
        window = webview.create_window(
            APP_TITLE,
            base_url,
            width=1420,
            height=980,
            min_size=(1040, 720),
            background_color="#0b0e15",
            text_select=True,
        )
    except Exception as exc:
        _message_box(f"Не удалось создать окно:\n{exc}")
        if server is not None:
            server.should_exit = True
        return 1
    if window is None:
        _message_box("pywebview не вернул окно.")
        if server is not None:
            server.should_exit = True
        return 1

    quitting = threading.Event()
    tray_icon = _start_tray(window, icon_path, quitting)
    if tray_icon is not None:
        # Закрытие окна сворачивает приложение в трей; выйти можно из меню значка.
        def on_closing() -> bool:
            if quitting.is_set():
                return True
            threading.Thread(target=lambda: window.hide(), daemon=True).start()
            return False

        window.events.closing += on_closing

    try:
        webview.start(
            icon=str(icon_path) if icon_path.is_file() else None,
            debug=False,
            private_mode=True,
        )
    except Exception as exc:
        _message_box(f"Окно «Руны» завершилось с ошибкой:\n{exc}")
        return 1
    finally:
        quitting.set()
        if tray_icon is not None:
            try:
                tray_icon.stop()
            except Exception:
                pass
        if server is not None:
            server.should_exit = True
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
