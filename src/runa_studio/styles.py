"""Эмоции и режиссёрские стили озвучки."""

from __future__ import annotations

from typing import Any

STYLES: list[dict[str, str]] = [
    {
        "key": "neutral",
        "label": "Нейтрально",
        "hint": "Ровное естественное чтение",
        "prompt": "Read in a calm, natural, well-paced audiobook narration tone.",
    },
    {
        "key": "warm",
        "label": "Тепло",
        "hint": "Мягкий, уютный голос",
        "prompt": "Read in a warm, gentle, soothing tone.",
    },
    {
        "key": "tender",
        "label": "Нежно",
        "hint": "Тихо, с заботой и любовью",
        "prompt": "Read tenderly and gently, with a soft, caring tone.",
    },
    {
        "key": "dramatic",
        "label": "Драматично",
        "hint": "Ярко, с накалом и паузами",
        "prompt": "Read with dramatic expression, strong emotional colouring and varied intonation.",
    },
    {
        "key": "mysterious",
        "label": "Таинственно",
        "hint": "Загадочно, с интригой",
        "prompt": "Read in a quiet, mysterious, suspenseful tone.",
    },
    {
        "key": "suspense",
        "label": "Напряжённо",
        "hint": "Тревожное ожидание",
        "prompt": "Read in a tense, suspenseful, low voice with deliberate pacing.",
    },
    {
        "key": "cheerful",
        "label": "Радостно",
        "hint": "Светло и с улыбкой",
        "prompt": "Read in a bright, cheerful, smiling tone.",
    },
    {
        "key": "sad",
        "label": "Грустно",
        "hint": "Тихая печаль",
        "prompt": "Read with a soft, sad, melancholic tone.",
    },
    {
        "key": "angry",
        "label": "Гневно",
        "hint": "Резко и жёстко",
        "prompt": "Read with a tense, angry, sharp tone.",
    },
    {
        "key": "whisper",
        "label": "Шёпот",
        "hint": "Тихий, дыхательный шёпот",
        "prompt": "Read in a quiet, breathy whisper.",
    },
    {
        "key": "solemn",
        "label": "Торжественно",
        "hint": "Медленно и величаво",
        "prompt": "Read in a slow, solemn, majestic tone.",
    },
    {
        "key": "ironic",
        "label": "Иронично",
        "hint": "С лёгкой насмешкой",
        "prompt": "Read with subtle irony and a slightly mocking tone.",
    },
    {
        "key": "excited",
        "label": "Воодушевлённо",
        "hint": "Энергично и живо",
        "prompt": "Read with lively, excited, energetic intonation.",
    },
    {
        "key": "custom",
        "label": "Свой стиль",
        "hint": "Собственная режиссёрская ремарка",
        "prompt": "",
    },
]

STYLE_BY_KEY = {item["key"]: item for item in STYLES}
DEFAULT_STYLE_KEY = "neutral"
DEFAULT_STYLE_PROMPT = STYLE_BY_KEY["neutral"]["prompt"]


def _norm(value: str) -> str:
    return " ".join(value.casefold().replace("ё", "е").split())


ALIASES: dict[str, str] = {}
for item in STYLES:
    ALIASES[_norm(item["key"])] = item["key"]
    ALIASES[_norm(item["label"])] = item["key"]
ALIASES.update(
    {
        "нейтральный": "neutral",
        "обычный": "neutral",
        "обычное чтение": "neutral",
        "спокойно": "neutral",
        "теплый": "warm",
        "тепло": "warm",
        "душевно": "warm",
        "мягко": "warm",
        "нежный": "tender",
        "нежно": "tender",
        "драматичный": "dramatic",
        "драма": "dramatic",
        "загадочно": "mysterious",
        "таинственный": "mysterious",
        "интрига": "mysterious",
        "напряжение": "suspense",
        "тревожно": "suspense",
        "страшно": "suspense",
        "радостный": "cheerful",
        "весело": "cheerful",
        "радость": "cheerful",
        "грустный": "sad",
        "печально": "sad",
        "тоска": "sad",
        "зло": "angry",
        "злобно": "angry",
        "гнев": "angry",
        "шепотом": "whisper",
        "шёпотом": "whisper",
        "тихо": "whisper",
        "торжество": "solemn",
        "пафосно": "solemn",
        "эпично": "solemn",
        "ирония": "ironic",
        "насмешливо": "ironic",
        "восторженно": "excited",
        "энергично": "excited",
        "воодушевление": "excited",
        "свой": "custom",
        "custom": "custom",
    }
)


def style_infos() -> list[dict[str, Any]]:
    return [
        {
            "key": item["key"],
            "label": item["label"],
            "hint": item["hint"],
            "custom": item["key"] == "custom",
        }
        for item in STYLES
    ]


def resolve_style_directive(value: str) -> tuple[str, str]:
    """Возвращает (style_key, style_custom) для ремарки [[эмоция: ...]]."""

    raw = value.strip()
    key = ALIASES.get(_norm(raw))
    if key:
        return key, ""
    return "custom", raw


def style_instruction(style_key: str | None, style_custom: str | None) -> str:
    key = (style_key or DEFAULT_STYLE_KEY).strip()
    if key == "custom":
        custom = (style_custom or "").strip()
        return custom or DEFAULT_STYLE_PROMPT
    item = STYLE_BY_KEY.get(key)
    if item is None:
        custom = (style_custom or "").strip()
        if custom:
            return custom
        return DEFAULT_STYLE_PROMPT
    return item["prompt"] or DEFAULT_STYLE_PROMPT


def style_label(style_key: str | None) -> str:
    item = STYLE_BY_KEY.get((style_key or DEFAULT_STYLE_KEY).strip())
    return item["label"] if item else "Свой стиль"
