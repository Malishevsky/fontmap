"""Где сборщик держит исходники, промежуточные файлы и результат."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PACKAGE_DATA = Path(__file__).resolve().parent / "data"
RUNTIME_DATA = Path(__file__).resolve().parents[1] / "fontmap" / "data"


@dataclass(frozen=True)
class BuildPaths:
    root: Path

    @property
    def cache(self) -> Path:  # скачанные пакеты, распаковка — переживают пересборку
        return self.root / "cache"

    @property
    def debs(self) -> Path:
        return self.cache / "debs"

    @property
    def fonts(self) -> Path:  # отобранные файлы шрифтов: то, что войдёт в deb
        return self.root / "build" / "fonts"

    @property
    def fonts_index(self) -> Path:
        return self.root / "build" / "fonts.json"

    @property
    def faces(self) -> Path:  # разбор файлов шрифтов (fontTools)
        return self.root / "build" / "faces.json"

    @property
    def render(self) -> Path:  # документы-образцы и их PDF из LibreOffice
        return self.root / "build" / "render"

    @property
    def raw(self) -> Path:  # сырые замеры рендера: для перенастройки без нового рендера
        return self.root / "build" / "raw.jsonl.gz"

    @property
    def dist(self) -> Path:
        return self.root / "dist"

    @property
    def sources(self) -> Path:
        return PACKAGE_DATA / "sources.json"

    @property
    def samples(self) -> Path:
        return PACKAGE_DATA / "udhr.json"

    @property
    def fallback_prefs(self) -> Path:
        return PACKAGE_DATA / "fallback.json"

    @property
    def pack(self) -> Path:  # результат: данные модуля
        return RUNTIME_DATA / "pack.json"


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))
