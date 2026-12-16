"""Предустановленные виртуальные голоса."""

from __future__ import annotations

PRESET_VOICES: list[dict[str, str]] = [
    {
        "name": "Нина",
        "description": (
            "A warm, gentle native Russian female voice in her early thirties, "
            "with a soft, smooth timbre and clear pronunciation; an inviting, intimate storyteller."
        ),
        "sample_text": (
            "Здравствуйте. Меня зовут Нина. Я буду рассказывать вам эту историю. "
            "Устраивайтесь поудобнее — мы начинаем."
        ),
    },
    {
        "name": "Артём",
        "description": (
            "A deep, calm native Russian male voice in his early forties, "
            "rich low timbre, confident and thoughtful; a measured audiobook narrator."
        ),
        "sample_text": (
            "Здравствуйте. Меня зовут Артём. Я буду рассказывать вам эту историю. "
            "Устраивайтесь поудобнее — мы начинаем."
        ),
    },
    {
        "name": "Лада",
        "description": (
            "A bright, lively native Russian female voice in her mid-twenties, "
            "light, expressive and clear, with a hint of a smile; an engaging young narrator."
        ),
        "sample_text": (
            "Привет! Меня зовут Лада. Я буду рассказывать вам эту историю. "
            "Устраивайтесь поудобнее — мы начинаем."
        ),
    },
    {
        "name": "Глеб",
        "description": (
            "A mature native Russian male voice in his fifties, slightly gravelly, "
            "wise and dramatic; a seasoned storyteller with a soothing low register."
        ),
        "sample_text": (
            "Здравствуйте. Меня зовут Глеб. Я буду рассказывать вам эту историю. "
            "Устраивайтесь поудобнее — мы начинаем."
        ),
    },
]
