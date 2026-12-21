"""Ширина текста через HarfBuzz — тот же движок форм букв, что внутри LibreOffice."""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Mapping
from pathlib import Path

import uharfbuzz as harfbuzz

from .model import Face

CACHE_SIZE = 200_000
FIRST_PRINTABLE = 0x20  # управляющие знаки — не глифы
ZERO_WIDTH_FIRST, ZERO_WIDTH_LAST = 0x200B, 0x200F  # пробел нулевой ширины, ZWNJ, ZWJ, метки направления


class Shaper:
    """Держит открытые шрифты и кэш ширин. Ширины кэшируются в долях кегля, так что от размера не зависят."""

    def __init__(self, paths: Mapping[str, Path]) -> None:
        self.paths = paths  # имя файла шрифта → путь на диске
        self._fonts: dict[str, tuple[harfbuzz.Font, int]] = {}
        self._cache: OrderedDict[tuple, tuple[float, int]] = OrderedDict()
        self._lock = threading.Lock()
        self._missing: dict[str, dict[str, bool]] = {}  # начертание → знак → нет ли его в шрифте
        self.measures: OrderedDict[tuple, tuple[float, int]] = OrderedDict()  # кэш Measurer.em_width

    def remember(self, key: tuple, value: tuple[float, int]) -> None:
        with self._lock:
            self.measures[key] = value
            if len(self.measures) > CACHE_SIZE:
                self.measures.popitem(last=False)

    def font(self, face: Face) -> tuple[harfbuzz.Font, int]:
        entry = self._fonts.get(face.face_id)
        if entry is None:
            path = self.paths.get(face.file)
            if path is None or not path.exists():
                raise FileNotFoundError(f"нет файла шрифта {face.file}: не установлен пакет шрифтов")
            blob = harfbuzz.Blob.from_file_path(str(path))
            hb_face = harfbuzz.Face(blob, face.index)
            entry = (harfbuzz.Font(hb_face), hb_face.upem)
            self._fonts[face.face_id] = entry
        return entry

    def em_width(self, face: Face, text: str, lang: str | None = None) -> tuple[float, int]:
        """Ширина текста в долях кегля и число кластеров (для разрядки)."""
        key = (face.face_id, text, lang)
        with self._lock:
            hit = self._cache.get(key)
            if hit is not None:
                self._cache.move_to_end(key)
                return hit
        font, upem = self.font(face)
        buf = harfbuzz.Buffer()
        buf.add_str(text)
        buf.guess_segment_properties()
        if lang:
            buf.language = lang
        harfbuzz.shape(font, buf)
        width = sum(pos.x_advance for pos in buf.glyph_positions) / upem
        clusters = len({i.cluster for i in buf.glyph_infos})
        result = (width, clusters)
        with self._lock:
            self._cache[key] = result
            if len(self._cache) > CACHE_SIZE:
                self._cache.popitem(last=False)
        return result

    def covers(self, face: Face, text: str) -> bool:
        """Есть ли в шрифте все знаки текста (без пробельных и управляющих)."""
        missing = self._missing.get(face.face_id)
        if missing is None:
            missing = self._missing[face.face_id] = {}
        font = None
        for char in text:
            hit = missing.get(char)
            if hit is None:
                if font is None:
                    font, _ = self.font(face)
                hit = missing[char] = not (char in " \t\n\r" or ord(char) < FIRST_PRINTABLE
                                           or ZERO_WIDTH_FIRST <= ord(char) <= ZERO_WIDTH_LAST
                                           or font.get_nominal_glyph(ord(char)) is not None)
            if hit:
                return False
        return True
