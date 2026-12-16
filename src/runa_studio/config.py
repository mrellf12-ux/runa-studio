"""Константы студии."""

from __future__ import annotations

APP_NAME = "Руна"
APP_SUBTITLE = "студия озвучки"
APP_VERSION = "0.1.0"

ENGINE_NAME = "voxcpm2"
MODEL_ID = "openbmb/VoxCPM2"
SAMPLE_RATE = 48000
CFG_VALUE = 2.0
INFERENCE_TIMESTEPS = 10
CHUNK_CHARS = 260
DEFAULT_CHUNK_PAUSE = 0.18
SEGMENT_PAUSE = 0.32
DEFAULT_SEED = 42

# Меняйте при изменении логики сборки/стилей, чтобы старые рендеры считались устаревшими.
RENDER_VERSION = "runa-render-1"

DEFAULT_PORT = 8787
DEFAULT_HOST = "127.0.0.1"

MAX_VOICE_UPLOAD_BYTES = 30 * 1024 * 1024
MAX_VOICE_REFERENCE_SECONDS = 20.0
