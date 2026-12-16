"""Обёртка над локальным движком VoxCPM2."""

from __future__ import annotations

import inspect
import logging
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np

from .config import (
    CFG_VALUE,
    ENGINE_NAME,
    INFERENCE_TIMESTEPS,
    MODEL_ID,
    SAMPLE_RATE,
)
from .paths import model_dir
from .styles import STYLE_BY_KEY

log = logging.getLogger(__name__)


class EngineError(RuntimeError):
    """Понятная ошибка движка для API/UI."""


def _single_line(value: str, limit: int = 800) -> str:
    text = " ".join((value or "").replace("(", " ").replace(")", " ").split())
    return text[:limit]


class VoxCPMEngine:
    """Ленивая загрузка и потокобезопасный синтез.

    VoxCPM2 занимает около 6 ГБ VRAM на RTX 3050 8 ГБ, поэтому генерируем
    небольшими фрагментами (см. CHUNK_CHARS) и строго по одному вызову.
    """

    def __init__(
        self,
        *,
        model_path: str | Path | None = None,
        device: str = "auto",
        optimize: bool = False,
    ) -> None:
        self.model_path = str(model_path or model_dir())
        self.device = device
        self.optimize = optimize
        self._model: Any = None
        self._sample_rate = SAMPLE_RATE
        self._state = "missing" if not self._model_present() else "idle"
        self._error: str | None = None
        self._state_lock = threading.RLock()
        self._load_lock = threading.Lock()
        self._generate_lock = threading.Lock()
        self._warmup_thread: threading.Thread | None = None
        self._loaded_at: float | None = None

    # ------------------------------------------------------------------ state

    def _model_present(self) -> bool:
        root = Path(self.model_path)
        return all(
            (root / name).is_file() and (root / name).stat().st_size > 0
            for name in ("model.safetensors", "config.json", "audiovae.pth")
        )

    def _set_state(self, state: str, error: str | None = None) -> None:
        with self._state_lock:
            self._state = state
            self._error = error

    @property
    def loaded(self) -> bool:
        return self._model is not None

    def start_warmup(self) -> None:
        """Запускает загрузку модели в фоне, не блокируя старт сервера."""

        if self._model is not None:
            return
        if self._warmup_thread is not None and self._warmup_thread.is_alive():
            return
        if not self._model_present():
            self._set_state("missing", "Веса VoxCPM2 не найдены в models/VoxCPM2")
            return

        def run() -> None:
            try:
                self.ensure_loaded()
            except Exception:
                log.exception("Не удалось прогреть модель VoxCPM2")

        self._warmup_thread = threading.Thread(
            target=run, name="runa-voxcpm-warmup", daemon=True
        )
        self._warmup_thread.start()

    def status(self) -> dict[str, Any]:
        with self._state_lock:
            state = self._state
            error = self._error
            sample_rate = self._sample_rate
        info: dict[str, Any] = {
            "engine": ENGINE_NAME,
            "model": MODEL_ID,
            "state": state,
            "error": error,
            "loaded": self._model is not None,
            "sample_rate": sample_rate,
            "model_path": self.model_path,
            "timesteps": INFERENCE_TIMESTEPS,
            "cfg": CFG_VALUE,
        }
        if self._model is not None:
            try:
                import torch

                if torch.cuda.is_available():
                    free, total = torch.cuda.mem_get_info()
                    info["gpu"] = {
                        "name": torch.cuda.get_device_name(0),
                        "total_gb": round(total / 1e9, 2),
                        "free_gb": round(free / 1e9, 2),
                        "allocated_gb": round(torch.cuda.memory_allocated() / 1e9, 2),
                        "reserved_gb": round(torch.cuda.memory_reserved() / 1e9, 2),
                    }
            except Exception:
                pass
        return info

    # ------------------------------------------------------------------ loading

    @staticmethod
    def _patch_torchaudio() -> None:
        """torchaudio 2.9+ пытается использовать torchcodec/FFmpeg.

        Все референс-файлы у нас WAV, поэтому читаем их напрямую через
        soundfile и не зависим от системных FFmpeg-библиотек.
        """

        import soundfile as sf
        import torch
        import torchaudio

        def _load(path: Any, *args: Any, **kwargs: Any):
            data, sample_rate = sf.read(
                str(path), dtype="float32", always_2d=True
            )
            return torch.from_numpy(data.T).copy(), sample_rate

        torchaudio.load = _load

    def ensure_loaded(self) -> Any:
        if self._model is not None:
            return self._model
        with self._load_lock:
            if self._model is not None:
                return self._model
            if not self._model_present():
                self._set_state("missing", "Веса VoxCPM2 не найдены")
                raise EngineError(
                    "Модель VoxCPM2 не найдена. Запустите scripts/setup.ps1 "
                    "или скачайте openbmb/VoxCPM2 в models/VoxCPM2."
                )
            self._set_state("loading")
            started = time.time()
            try:
                self._patch_torchaudio()
                import torch

                from voxcpm import VoxCPM

                device = self.device
                if device in (None, "", "auto"):
                    device = "cuda" if torch.cuda.is_available() else "cpu"
                log.info("Загрузка VoxCPM2 из %s на %s", self.model_path, device)
                model = VoxCPM.from_pretrained(
                    self.model_path,
                    load_denoiser=False,
                    optimize=self.optimize,
                    device=device,
                )
                self._model = model
                self._sample_rate = int(getattr(model.tts_model, "sample_rate", SAMPLE_RATE))
                self._loaded_at = time.time()
                self._set_state("ready")
                log.info(
                    "VoxCPM2 загружена за %.1f с, частота %s Гц",
                    time.time() - started,
                    self._sample_rate,
                )
                return model
            except Exception as exc:  # noqa: BLE001
                self._set_state("error", str(exc))
                log.exception("Ошибка загрузки VoxCPM2")
                raise EngineError(f"Не удалось загрузить VoxCPM2: {exc}") from exc

    # ------------------------------------------------------------------ synthesis

    @staticmethod
    def _compose_text(text: str, instruction: str = "") -> str:
        clean_text = (text or "").strip()
        if not clean_text:
            raise EngineError("Пустой текст для синтеза")
        clean_instruction = _single_line(instruction)
        if clean_instruction:
            return f"({clean_instruction}) {clean_text}"
        return clean_text

    def _supports_seed(self) -> bool:
        if self._model is None:
            return False
        try:
            params = inspect.signature(self._model._generate).parameters
            return "seed" in params
        except (TypeError, ValueError):
            return False

    def generate(
        self,
        text: str,
        *,
        instruction: str = "",
        reference_wav_path: str | Path | None = None,
        seed: int | None = None,
        cfg_value: float = CFG_VALUE,
        inference_timesteps: int = INFERENCE_TIMESTEPS,
    ) -> np.ndarray:
        """Синтезирует русский текст и возвращает моно float32 48 кГц."""

        full_text = self._compose_text(text, instruction)
        if reference_wav_path is not None:
            ref_path = Path(reference_wav_path)
            if not ref_path.is_file():
                raise EngineError("Референс-аудио голоса не найдено")
        self.ensure_loaded()
        import torch

        with self._generate_lock:
            kwargs: dict[str, Any] = {
                "text": full_text,
                "cfg_value": float(cfg_value),
                "inference_timesteps": int(inference_timesteps),
                "denoise": False,
                "normalize": False,
            }
            if reference_wav_path is not None:
                kwargs["reference_wav_path"] = str(reference_wav_path)
            if seed is not None and self._supports_seed():
                kwargs["seed"] = int(seed)
            if seed is not None and not self._supports_seed():
                torch.manual_seed(int(seed))
                if torch.cuda.is_available():
                    torch.cuda.manual_seed_all(int(seed))
            try:
                with torch.inference_mode():
                    wav = self._model.generate(**kwargs)
            except torch.cuda.OutOfMemoryError as exc:
                torch.cuda.empty_cache()
                raise EngineError(
                    "Не хватило видеопамяти для фрагмента. Уменьшите длину текста "
                    "или закройте другие программы, использующие GPU."
                ) from exc
            except Exception as exc:  # noqa: BLE001
                log.exception("Ошибка генерации VoxCPM2")
                raise EngineError(f"Ошибка синтеза VoxCPM2: {exc}") from exc
            finally:
                # На 8-ГБ карте запас VRAM небольшой. Возвращаем кэш аллокатора
                # системе после каждого фрагмента, чтобы длинные тексты не
                # упирались в OOM из-за накопления зарезервированных блоков.
                if torch.cuda.is_available():
                    torch.cuda.empty_cache()

        audio = np.asarray(wav, dtype=np.float32).reshape(-1)
        if audio.size == 0:
            raise EngineError("VoxCPM2 вернула пустое аудио")
        audio = np.nan_to_num(audio, nan=0.0, posinf=0.999, neginf=-0.999)
        return np.clip(audio, -1.0, 1.0).astype(np.float32, copy=False)

    def design_reference(
        self,
        description: str,
        sample_text: str,
        *,
        seed: int | None = None,
    ) -> np.ndarray:
        """Создаёт образец голоса по описанию (Voice Design)."""

        description = _single_line(description)
        if not description:
            raise EngineError("Опишите голос: тембр, возраст, характер")
        narration_style = STYLE_BY_KEY["neutral"]["prompt"]
        instruction = f"{description}. {narration_style}"
        return self.generate(
            sample_text,
            instruction=instruction,
            seed=seed,
        )
