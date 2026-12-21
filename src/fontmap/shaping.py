"""Ширина текста через HarfBuzz — тот же движок форм букв, что внутри LibreOffice."""

from __future__ import annotations

import threading
from collections import OrderedDict
from pathlib import Path

import uharfbuzz as hb

from .model import Face

CACHE_SIZE = 200_000


class Shaper:
    """Держит открытые шрифты и кэш ширин. Ширины кэшируются в долях кегля, так что от размера не зависят."""

    def __init__(self, fonts_dir: Path):
        self.fonts_dir = fonts_dir
        self._fonts: dict[str, tuple[hb.Font, int]] = {}
        self._cache: OrderedDict[tuple, tuple[float, int]] = OrderedDict()
        self._lock = threading.Lock()
        self._missing: dict[str, dict[str, bool]] = {}  # начертание → знак → нет ли его в шрифте
        self.measures: OrderedDict[tuple, tuple[float, int]] = OrderedDict()  # кэш Measurer.em

    def remember(self, key: tuple, value: tuple[float, int]) -> None:
        with self._lock:
            self.measures[key] = value
            if len(self.measures) > CACHE_SIZE:
                self.measures.popitem(last=False)

    def font(self, face: Face) -> tuple[hb.Font, int]:
        entry = self._fonts.get(face.id)
        if entry is None:
            path = self.fonts_dir / face.file
            if not path.exists():
                raise FileNotFoundError(f"нет файла шрифта {path}: установите пакет шрифтов fontmap")
            blob = hb.Blob.from_file_path(str(path))
            hb_face = hb.Face(blob, face.index)
            entry = (hb.Font(hb_face), hb_face.upem)
            self._fonts[face.id] = entry
        return entry

    def em(self, face: Face, text: str, lang: str | None = None) -> tuple[float, int]:
        """Ширина текста в долях кегля и число кластеров (для разрядки)."""
        key = (face.id, text, lang)
        with self._lock:
            hit = self._cache.get(key)
            if hit is not None:
                self._cache.move_to_end(key)
                return hit
        font, upem = self.font(face)
        buf = hb.Buffer()
        buf.add_str(text)
        buf.guess_segment_properties()
        if lang:
            buf.language = lang
        hb.shape(font, buf)
        width = sum(p.x_advance for p in buf.glyph_positions) / upem
        clusters = len({i.cluster for i in buf.glyph_infos})
        result = (width, clusters)
        with self._lock:
            self._cache[key] = result
            if len(self._cache) > CACHE_SIZE:
                self._cache.popitem(last=False)
        return result

    def covers(self, face: Face, text: str) -> bool:
        """Есть ли в шрифте все знаки текста (без пробельных и управляющих)."""
        missing = self._missing.get(face.id)
        if missing is None:
            missing = self._missing[face.id] = {}
        font = None
        for ch in text:
            hit = missing.get(ch)
            if hit is None:
                if font is None:
                    font, _ = self.font(face)
                hit = missing[ch] = not (ch in " \t\n\r" or ord(ch) < 0x20 or 0x200B <= ord(ch) <= 0x200F
                                         or font.get_nominal_glyph(ord(ch)) is not None)
            if hit:
                return False
        return True
