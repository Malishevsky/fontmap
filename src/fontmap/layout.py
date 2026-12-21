"""Раскладка текста по строкам так, как это делает LibreOffice, без самого LibreOffice.

Модель: абзац с выключкой влево и без переносов по слогам. Строка заполняется жадно: очередной
кусок между точками переноса (обычно слово с пробелом после него) встаёт в строку, если влезает;
пробелы в конце строки не считаются. Слово длиннее строки рвётся по буквам. Ширина куска —
HarfBuzz с поправкой scale (в pack.json — ключ "k"), измеренной в LibreOffice для этого начертания и письменности.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from functools import lru_cache

from .linebreak import break_points, clusters
from .model import Face, FontSet, Layout, Line, Span
from .scripts import ASIAN, runs
from .shaping import Shaper

ITALIC_MISMATCH = 300  # при выборе запасного начертания: не тот наклон — как три ступени насыщенности
ITALIC_RESERVE = 12  # запас для курсива — высота строки / 12

# Чем LibreOffice заменяет знак, которого нет в шрифте, не переходя на другой шрифт.
SUBSTITUTE = {"\u2010": "-", "\u2011": "-",
              **{chr(code): " " for code in (*range(0x2000, 0x200B), 0x202F, 0x205F, 0x00A0)}}

# Знаки, которые в китайском и японском LibreOffice разрешает «вывешивать» за край строки.
HANGING = set("、。，．,.")


class Measurer:
    """Меряет куски текста одним набором шрифтов, кеглем и разрядкой."""

    def __init__(self, shaper: Shaper, fonts: FontSet | Face, size: float, lang: str | None, tracking: float = 0.0,
                 fallback: Face | tuple[Face, ...] | None = None, weak_western: frozenset[str] = frozenset()) -> None:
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
        for char in text:
            use = face
            if not self.shaper.covers(face, char):
                sub = SUBSTITUTE.get(char)
                if sub is not None and self.shaper.covers(face, sub):
                    char = sub
                elif self.fallbacks:
                    use = self.fallback(face)
            if out and out[-1][0] is use:
                out[-1] = (use, out[-1][1] + char)
            else:
                out.append((use, char))
        return out

    def _key(self) -> tuple:
        fonts = self.fonts
        return (fonts.western.face_id, fonts.asian.face_id if fonts.asian else None,
                fonts.complex.face_id if fonts.complex else None,
                self.fallbacks[0].face_id if self.fallbacks else None, self.lang, self.weak_western)

    def fallback(self, face: Face) -> Face:
        hit = self._fallback_for.get(face.face_id)
        if hit is None:
            def distance(other: Face) -> tuple[int, str]:
                italic_cost = ITALIC_MISMATCH if other.italic != face.italic else 0
                return abs(other.weight - face.weight) + italic_cost, other.face_id

            hit = min(self.fallbacks, key=distance)
            self._fallback_for[face.face_id] = hit
        return hit

    def em_width(self, text: str) -> tuple[float, int]:
        """Ширина текста в долях кегля с поправками scale и число кластеров; от кегля и разрядки не зависит."""
        key = (self._key(), text)
        hit = self.shaper.measures.get(key)
        if hit is not None:
            return hit
        total = 0.0
        count = 0
        for run in runs(text, self.lang, self.weak_western):
            face = self.fonts.face_for(run.script)
            for use, piece in self._pieces(face, text[run.start:run.end]):
                ems, n_clusters = self.shaper.em_width(use, piece, self.lang)
                total += ems * use.scale(run.script)
                count += n_clusters
        self.shaper.remember(key, (total, count))
        return total, count

    def width(self, text: str) -> float:
        """Ширина текста в пунктах."""
        if not text:
            return 0.0
        ems, count = self.em_width(text)
        return (ems + self.tracking * count) * self.size

    def pitch(self, text: str, spacing: float = 1.0) -> float:
        """Шаг строки: по самому высокому шрифту в строке, умноженный на межстрочный интервал."""
        best = 0.0
        for run in runs(text, self.lang, self.weak_western) or []:
            face = self.fonts.face_for(run.script)
            best = max(best, face.pitch(run.script))
        if best == 0.0:
            best = self.fonts.western.pitch("Latn")
        return best * self.size * spacing

    def italic_reserve(self, text: str) -> float:
        """Запас в конце строки для курсива: LibreOffice оставляет 1/12 высоты строки шрифта под наклон
        последней буквы (замерено: объясняет все решения о переносе, кроме одного из 10 тысяч)."""
        return max((reserve for _, _, reserve in self.italic_runs(text)), default=0.0)

    def italic_runs(self, text: str) -> list[tuple[int, int, float]]:
        """Куски текста курсивным шрифтом и запас для каждого: (начало, конец, запас)."""
        if self._italic is None:
            slots = (self.fonts.western, self.fonts.asian, self.fonts.complex)
            self._italic = any(face is not None and face.italic for face in slots)
        if not self._italic:
            return []
        out = []
        for run in runs(text, self.lang, self.weak_western):
            face = self.fonts.face_for(run.script)
            if face.italic:
                out.append((run.start, run.end, face.pitch(run.script) * self.size / ITALIC_RESERVE))
        return out

    def is_asian(self, text: str) -> bool:
        return any(run.slot == ASIAN for run in runs(text, self.lang, self.weak_western))

    def bind(self, text: str) -> _Bound:
        return _Bound(self, text)


class _Bound:
    """Измерения по смещениям в тексте — общий вид для одного стиля и для блока из кусков."""

    def __init__(self, measurer: Measurer, text: str) -> None:
        self.measurer, self.text, self.lang = measurer, text, measurer.lang

    def width(self, start: int, end: int) -> float:
        return self.measurer.width(self.text[start:end])

    def pitch(self, start: int, end: int, spacing: float) -> float:
        return self.measurer.pitch(self.text[start:end], spacing)

    def italic(self) -> list[tuple[int, int, float]]:
        return self.measurer.italic_runs(self.text)

    def is_asian(self, start: int, end: int) -> bool:
        return self.measurer.is_asian(self.text[start:end])


class RichMeasurer:
    """Блок из кусков разного стиля: каждый кусок меряется своим шрифтом, кеглем и общей разрядкой.

    LibreOffice тоже формирует текст по кускам одного стиля, так что слово наполовину жирное
    меряется двумя частями.
    """

    def __init__(self, parts: list[tuple[Span, Measurer]], lang: str | None) -> None:
        self.lang = lang
        self.text = "".join(span.text for span, _ in parts)
        self.parts: list[tuple[int, int, Measurer]] = []
        pos = 0
        for span, measurer in parts:
            self.parts.append((pos, pos + len(span.text), measurer))
            pos += len(span.text)

    def bind(self, text: str) -> RichMeasurer:
        if text != self.text:
            raise ValueError("текст не совпадает с текстом кусков блока")
        return self

    def _over(self, start: int, end: int) -> Iterator[tuple[Measurer, str]]:
        for part_start, part_end, measurer in self.parts:
            if part_start < end and part_end > start:
                yield measurer, self.text[max(start, part_start):min(end, part_end)]

    def width(self, start: int, end: int) -> float:
        return sum(measurer.width(piece) for measurer, piece in self._over(start, end))

    def pitch(self, start: int, end: int, spacing: float) -> float:
        found = [measurer.pitch(piece, spacing) for measurer, piece in self._over(start, end)]
        if found:
            return max(found)
        part = next((measurer for part_start, part_end, measurer in self.parts if part_start <= start < part_end),
                    self.parts[-1][2] if self.parts else None)
        return part.pitch("", spacing) if part else 0.0

    def italic(self) -> list[tuple[int, int, float]]:
        return [(part_start + x, part_start + y, reserve) for part_start, part_end, measurer in self.parts
                for x, y, reserve in measurer.italic_runs(self.text[part_start:part_end])]

    def is_asian(self, start: int, end: int) -> bool:
        return any(measurer.is_asian(piece) for measurer, piece in self._over(start, end))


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


def layout(measurer: Measurer | RichMeasurer, text: str, width: float, spacing: float = 1.0) -> Layout:
    """Раскладывает текст по строкам в рамке шириной width пунктов."""
    bound = measurer.bind(text)
    lines: list[Line] = []
    margin = 1.0
    start: int | None = None  # начало текущей строки
    end = 0  # конец текущей строки вместе с пробелами

    def emit(line_start: int, line_end: int) -> None:
        content_end = _content_end(text, line_start, line_end)
        lines.append(Line(line_start, line_end, bound.width(line_start, content_end),
                          bound.pitch(line_start, content_end if content_end > line_start else line_end, spacing)))

    italic = bound.italic()  # разбор на письменности — один раз на весь текст

    def limit(line_start: int, line_end: int) -> float:
        """Ширина рамки за вычетом запаса для курсива; китайская запятая или точка в конце строки
        может висеть за краем."""
        room = width - max((reserve for run_start, run_end, reserve in italic
                            if run_start < line_end and run_end > line_start), default=0.0)
        if line_end > line_start and text[line_end - 1] in HANGING and bound.is_asian(line_start, line_end):
            room += bound.width(line_end - 1, line_end)
        return room

    acc = 0.0  # ширина строки до текущего слова, вместе с пробелами между словами
    for seg_start, seg_end, hard in _segments(text, bound.lang):
        stop = _content_end(text, seg_start, seg_end)
        content = bound.width(seg_start, stop)  # слово без пробелов после него
        full = content if stop == seg_end else bound.width(seg_start, seg_end)
        if start is None:
            start, acc = seg_start, 0.0
        if start == seg_start:  # первое слово строки встаёт всегда; шире строки — рвётся по буквам
            start = _split_long(bound, text, start, seg_end, width, emit)
            acc = full if start == seg_start else bound.width(start, seg_end)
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
                start = _split_long(bound, text, seg_start, seg_end, width, emit)
                acc = full if start == seg_start else bound.width(start, seg_end)
                end = seg_end
        if hard:
            emit(start, seg_end)
            start = None
    if start is not None:
        emit(start, end)
    height = sum(line.height for line in lines)
    overflow = max([0.0] + [line.width - width for line in lines])
    return Layout(text, lines, width, height, margin, overflow)


def _split_long(measurer: _Bound | RichMeasurer, text: str, start: int, end: int, width: float,
                emit: Callable[[int, int], None]) -> int:
    """Если слово text[start:end] шире строки, отдаёт полные строки по графемам; возвращает начало остатка."""
    if measurer.width(start, _content_end(text, start, end)) <= width:
        return start
    points = [start + point for point in clusters(text[start:end])][1:]
    line_start = start
    last = start
    for point in points:
        too_wide = point > line_start and measurer.width(line_start, _content_end(text, line_start, point)) > width
        if too_wide and last > line_start:
            emit(line_start, last)
            line_start = last
        last = point
    return line_start
