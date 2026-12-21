"""Данные модуля: языки, известные шрифты и собранный пакет замеров (pack.json)."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent


def _read(name: str) -> dict:
    return json.loads((DATA_DIR / name).read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def languages() -> dict[str, dict]:
    """Языки перевода: код Lingvanex → name, ws (письменность), rtl, breaks, icu (локаль ICU)."""
    return _read("languages.json")["languages"]


@lru_cache(maxsize=1)
def known() -> dict[str, dict]:
    """Известные шрифты оригиналов: имя → cls, width, replace {ws или "*": [семейства]}."""
    return _read("known.json")["fonts"]


def pack_path() -> Path:
    return DATA_DIR / "pack.json"


def load_pack(path: Path | None = None) -> dict:
    """Собранный пакет: начертания с замерами LibreOffice, запасные шрифты, отметка окружения."""
    path = path or pack_path()
    if not path.exists():
        raise FileNotFoundError(f"нет данных пакета {path}: соберите его командой fontmap-build all")
    return json.loads(path.read_text(encoding="utf-8"))
