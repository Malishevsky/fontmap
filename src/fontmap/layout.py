"""Раскладка текста по строкам так, как это делает LibreOffice, без самого LibreOffice.

Модель: абзац с выключкой влево и без переносов по слогам. Строка заполняется жадно: очередной
кусок между точками переноса (обычно слово с пробелом после него) встаёт в строку, если влезает;
пробелы в конце строки не считаются. Слово длиннее строки рвётся по буквам. Ширина куска —
HarfBuzz с поправкой k, измеренной в LibreOffice для этого начертания и письменности.
"""

from __future__ import annotations

from functools import lru_cache

from .linebreak import break_points, clusters
from .model import Face, FontSet, Layout, Line
from .scripts import ASIAN, runs
from .shaping import Shaper

ITALIC_RESERVE = 12  # запас для курсива — высота строки / 12

# Чем LibreOffice заменяет знак, которого нет в шрифте, не переходя на другой шрифт.
SUBSTITUTE = {"\u2010": "-", "\u2011": "-", **{chr(c): " " for c in (*range(0x2000, 0x200B), 0x202F, 0x205F, 0x00A0)}}

# Знаки, которые в китайском и японском LibreOffice разрешает «вывешивать» за край строки.
HANGING = set("、。，．,.")


class Measurer:
    """Меряет куски текста одним набором шрифтов, кеглем и разрядкой."""

    def __init__(self, shaper: Shaper, fonts: FontSet | Face, size: float, lang: str | None, tracking: float = 0.0,
                 fallback: Face | tuple[Face, ...] | None = None, weak_western: frozenset[str] = frozenset()):
        self.shaper = shaper
        self.fonts = fonts if isinstance(fonts, FontSet) else FontSet(western=fonts)
        self.size = size
        self.lang = lang
        self.tracking = tracking
        # чем LibreOffice рисует знаки, которых нет в шрифте: семейство (DejaVu Sans), начертание —
        # по насыщенности и наклону основного шрифта (у жирного — DejaVu Sans Bold)
        self.fallbacks: tuple[Face, ...] = (fallback,) if isinstance(fallback, Face) else tuple(fallback or ())
        self._fallback_for: dict[str, Face] = {}
        self._italic: bool | None = None
        self.weak_western = weak_western  # где нейтральные знаки идут в западный шрифт (см. scripts.runs)

    def _pieces(self, face: Face, text: str) -> list[tuple[Face, str]]:
        """Делит кусок на знаки, которые есть в шрифте, и знаки, которые LibreOffice возьмёт из запасного.

        Недостающие дефисы и особые пробелы LibreOffice не берёт из другого шрифта, а рисует обычным
        дефисом или пробелом того же шрифта (замерено: SUBSTITUTE).
        """
        if self.shaper.covers(face, text):
            return [(face, text)]
        out: list[tuple[Face, str]] = []
        for ch in text:
            use = face
            if not self.shaper.covers(face, ch):
                sub = SUBSTITUTE.get(ch)
                if sub is not None and self.shaper.covers(face, sub):
                    ch = sub
                elif self.fallbacks:
                    use = self.fallback(face)
            if out and out[-1][0] is use:
                out[-1] = (use, out[-1][1] + ch)
            else:
                out.append((use, ch))
        return out

    def _key(self) -> tuple:
        f = self.fonts
        return (f.western.id, f.asian.id if f.asian else None, f.complex.id if f.complex else None,
                self.fallbacks[0].id if self.fallbacks else None, self.lang, self.weak_western)

    def fallback(self, face: Face) -> Face:
        hit = self._fallback_for.get(face.id)
        if hit is None:
            hit = min(self.fallbacks, key=lambda f: (abs(f.weight - face.weight) + (300 if f.italic != face.italic else 0),
                                                     f.id))
            self._fallback_for[face.id] = hit
        return hit

    def em(self, text: str) -> tuple[float, int]:
        """Ширина текста в долях кегля с поправками k и число кластеров; от кегля и разрядки не зависит."""
        key = (self._key(), text)
        hit = self.shaper.measures.get(key)
        if hit is not None:
            return hit
        total = 0.0
        n = 0
        for run in runs(text, self.lang, self.weak_western):
            face = self.fonts.face_for(run.ws)
            for use, piece in self._pieces(face, text[run.start:run.end]):
                em, n_clusters = self.shaper.em(use, piece, self.lang)
                total += em * use.k(run.ws)
                n += n_clusters
        self.shaper.remember(key, (total, n))
        return total, n

    def width(self, text: str) -> float:
        """Ширина текста в пунктах."""
        if not text:
            return 0.0
        em, n = self.em(text)
        return (em + self.tracking * n) * self.size

    def pitch(self, text: str, spacing: float = 1.0) -> float:
        """Шаг строки: по самому высокому шрифту в строке, умноженный на межстрочный интервал."""
        best = 0.0
        for run in runs(text, self.lang, self.weak_western) or []:
            face = self.fonts.face_for(run.ws)
            best = max(best, face.pitch(run.ws))
        if best == 0.0:
            best = self.fonts.western.pitch("Latn")
        return best * self.size * spacing

    def italic_reserve(self, text: str) -> float:
        """Запас в конце строки для курсива: LibreOffice оставляет 1/12 высоты строки шрифта под наклон
        последней буквы (замерено: объясняет все решения о переносе, кроме одного из 10 тысяч)."""
        return max((r for _, _, r in self.italic_runs(text)), default=0.0)

    def italic_runs(self, text: str) -> list[tuple[int, int, float]]:
        """Куски текста курсивным шрифтом и запас для каждого: (начало, конец, запас)."""
        if self._italic is None:
            self._italic = any(f is not None and f.italic for f in (self.fonts.western, self.fonts.asian, self.fonts.complex))
        if not self._italic:
            return []
        out = []
        for run in runs(text, self.lang, self.weak_western):
            face = self.fonts.face_for(run.ws)
            if face.italic:
                out.append((run.start, run.end, face.pitch(run.ws) * self.size / ITALIC_RESERVE))
        return out

    def is_asian(self, text: str) -> bool:
        return any(r.slot == ASIAN for r in runs(text, self.lang, self.weak_western))


@lru_cache(maxsize=8192)
def _segments(text: str, lang: str | None) -> tuple[tuple[int, int, bool], ...]:
    """Куски между точками переноса: (начало, конец, обязательный перенос после куска)."""
    out = []
    start = 0
    for pos, hard in break_points(text, lang):
        if pos > start:
            out.append((start, pos, hard))
        start = pos
    return tuple(out)


def _content_end(text: str, start: int, end: int) -> int:
    """Конец куска без пробелов и переводов строки: они висят за краем и ширину строки не занимают."""
    while end > start and text[end - 1].isspace():
        end -= 1
    return end


def layout(measurer: Measurer, text: str, width: float, spacing: float = 1.0) -> Layout:
    """Раскладывает текст по строкам в рамке шириной width пунктов."""
    lines: list[Line] = []
    margin = 1.0
    start: int | None = None  # начало текущей строки
    end = 0  # конец текущей строки вместе с пробелами

    def emit(a: int, b: int) -> None:
        content = text[a:_content_end(text, a, b)]
        lines.append(Line(a, b, measurer.width(content), measurer.pitch(content or text[a:b], spacing)))

    italic = measurer.italic_runs(text)  # разбор на письменности — один раз на весь текст

    def limit(a: int, b: int) -> float:
        """Ширина рамки за вычетом запаса для курсива; китайская запятая или точка в конце строки
        может висеть за краем."""
        room = width - max((r for s, e, r in italic if s < b and e > a), default=0.0)
        if b > a and text[b - 1] in HANGING and measurer.is_asian(text[a:b]):
            room += measurer.width(text[b - 1])
        return room

    acc = 0.0  # ширина строки до текущего слова, вместе с пробелами между словами
    for seg_start, seg_end, hard in _segments(text, measurer.lang):
        stop = _content_end(text, seg_start, seg_end)
        content = measurer.width(text[seg_start:stop])  # слово без пробелов после него
        full = content if stop == seg_end else measurer.width(text[seg_start:seg_end])
        if start is None:
            start, acc = seg_start, 0.0
        if start == seg_start:  # первое слово строки встаёт всегда; шире строки — рвётся по буквам
            start = _split_long(measurer, text, start, seg_end, width, emit)
            acc = full if start == seg_start else measurer.width(text[start:seg_end])
            end = seg_end
        else:
            wide = acc + content
            room = limit(start, stop)
            if wide <= room:
                margin = min(margin, (room - wide) / width)
                acc += full
                end = seg_end
            else:
                margin = min(margin, (wide - room) / width)
                emit(start, end)
                start = _split_long(measurer, text, seg_start, seg_end, width, emit)
                acc = full if start == seg_start else measurer.width(text[start:seg_end])
                end = seg_end
        if hard:
            emit(start, seg_end)
            start = None
    if start is not None:
        emit(start, end)
    height = sum(line.height for line in lines)
    overflow = max([0.0] + [line.width - width for line in lines])
    return Layout(text, lines, width, height, margin, overflow)


def _split_long(measurer: Measurer, text: str, start: int, end: int, width: float, emit) -> int:
    """Если слово text[start:end] шире строки, отдаёт полные строки по графемам; возвращает начало остатка."""
    if measurer.width(text[start:_content_end(text, start, end)]) <= width:
        return start
    points = [start + p for p in clusters(text[start:end])][1:]
    line_start = start
    last = start
    for p in points:
        too_wide = p > line_start and measurer.width(text[line_start:_content_end(text, line_start, p)]) > width
        if too_wide and last > line_start:
            emit(line_start, last)
            line_start = last
        last = p
    return line_start
