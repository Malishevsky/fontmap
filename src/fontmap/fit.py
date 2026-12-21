"""Подгонка текста в рамку: что делать, если перевод длиннее оригинала.

Порядок, от незаметного к заметному:
  1. текст как есть;
  2. уплотнить разрядку — до policy.min_tracking (по умолчанию −4 % кегля);
  3. узкий вариант того же семейства (Condensed, Narrow), тоже с уплотнением;
  4. уменьшить кегль шагами по policy.size_step, но не меньше policy.min_scale от исходного (−12 %).
Если не помогло ничего — возвращается лучшая попытка с fits=False и видно, сколько строк лишних.

fit_group — то же для группы блоков (ячейки таблицы, абзацы одного стиля): одна общая ступень для всех,
самая незаметная из тех, на которых влезает каждый блок.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from functools import lru_cache
from typing import TYPE_CHECKING

from .layout import Measurer, RichMeasurer, layout
from .model import Face, Fit, FontSet, Layout, Span
from .scripts import ASIAN, COMPLEX, runs

if TYPE_CHECKING:
    from .api import FontMap


@dataclass(frozen=True)
class FitPolicy:
    min_tracking: float = -0.04  # самая плотная разрядка, доля кегля
    tracking_step: float = 0.005
    condensed: bool = True  # пробовать узкие варианты семейства
    min_scale: float = 0.88  # самый мелкий кегль относительно исходного
    size_step: float = 0.5  # шаг кегля, пт: DOCX хранит кегль в половинах пункта


def _trackings(policy: FitPolicy) -> list[float]:
    steps = round(-policy.min_tracking / policy.tracking_step) if policy.tracking_step else 0
    return [round(-policy.tracking_step * i, 4) for i in range(steps + 1)]


@lru_cache(maxsize=8192)
def _main_slot(text: str, lang: str | None) -> str:
    counts: dict[str, int] = {}
    for run in runs(text, lang):
        counts[run.slot] = counts.get(run.slot, 0) + run.end - run.start
    return max(counts, key=counts.get) if counts else "western"


def _with_variant(fonts: FontSet, slot: str, face: Face) -> FontSet:
    if slot == ASIAN:
        return replace(fonts, asian=face)
    if slot == COMPLEX:
        return replace(fonts, complex=face)
    return replace(fonts, western=face)


def _as_set(fonts: FontSet | Face) -> FontSet:
    return fonts if isinstance(fonts, FontSet) else FontSet(western=fonts)


Block = list[Span]
OVERFLOW_EPS = 0.01  # вылезти за рамку на сотую пункта — ещё влезть (округление)


def _style(span: Span) -> tuple:
    fonts = _as_set(span.fonts)
    return (fonts.western.face_id, fonts.asian.face_id if fonts.asian else None,
            fonts.complex.face_id if fonts.complex else None, span.size)


@dataclass(frozen=True)
class Rung:
    """Ступень подгонки, общая для всех кусков блока. Ступени идут от незаметных к заметным."""

    scale: float  # кегль каждого куска × scale (с округлением до шага кегля)
    tracking: float  # разрядка в долях кегля — одна на все куски
    k_var: int  # 0 — исходные начертания, дальше — всё более узкие у каждого куска
    k_size: int  # 0 — исходный кегль

    @property
    def steps(self) -> list[str]:
        return [name for name, enabled in (("tracking", self.tracking < 0), ("condensed", self.k_var > 0),
                                           ("size", self.k_size > 0)) if enabled]


@dataclass(frozen=True)
class GroupItem:
    """Один блок группы: текст (строка или куски разного стиля) и его рамка."""

    text: str | Block
    width: float
    height: float | None = None
    max_lines: int | None = None


@dataclass
class GroupFit:
    """Общая настройка для группы блоков (ячейки таблицы, абзацы одного стиля) и раскладка каждого."""

    fits: bool  # влезли все блоки
    fonts: FontSet  # шрифты основного стиля группы после подгонки
    size: float  # кегль основного стиля после подгонки
    tracking: float
    steps: list[str]
    items: list[Fit]  # каждый блок с общей настройкой, в том же порядке (у каждого — свои spans)
    failed: list[int] = field(default_factory=list)  # блоки, которые не влезли бы и сами по себе
    scale: float = 1.0  # во сколько раз уменьшен кегль каждого куска

    @property
    def spacing_pt(self) -> float:
        return round(self.tracking * self.size, 3)


class Fitter:
    def __init__(self, font_map: FontMap) -> None:
        self.font_map = font_map
        self._variants: dict[tuple[str, str], list[Face]] = {}

    # ---- блоки ------------------------------------------------------------------------------------

    @staticmethod
    def block(text: str | Block, fonts: FontSet | Face | None, size: float | None) -> Block:
        if isinstance(text, str):
            if fonts is None or size is None:
                raise ValueError("для строки нужны fonts и size; для кусков (Span) — нет")
            return [Span(text, _as_set(fonts), size)]
        return [Span(span.text, _as_set(span.fonts), span.size) for span in text]

    def _narrower(self, span: Span, lang: str | None) -> tuple[str, list[Face]]:
        """Основной слот куска и узкие варианты его начертания, от широких к узким."""
        slot = _main_slot(span.text, lang)
        main = span.fonts.slots()[slot] or span.fonts.western
        key = (main.face_id, slot)
        if key not in self._variants:
            self._variants[key] = [variant for variant in self.font_map.variants(main) if variant.width < main.width]
        return slot, self._variants[key]

    def apply(self, block: Block, rung: Rung, lang: str | None, policy: FitPolicy) -> Block:
        """Куски блока на этой ступени: своё узкое начертание и кегль × scale у каждого."""
        out = []
        for span in block:
            fonts = span.fonts
            if rung.k_var:
                slot, narrow = self._narrower(span, lang)
                if narrow:
                    fonts = _with_variant(fonts, slot, narrow[min(rung.k_var, len(narrow)) - 1])
            size = span.size
            if rung.k_size:
                size = max(policy.size_step, round(span.size * rung.scale / policy.size_step) * policy.size_step)
            out.append(Span(span.text, fonts, round(size, 2)))
        return out

    def measurer(self, block: Block, lang: str | None, tracking: float) -> Measurer | RichMeasurer:
        # соседние куски одного стиля LibreOffice формирует вместе (кернинг на стыке сохраняется)
        merged: Block = []
        for span in block:
            if merged and _style(merged[-1]) == _style(span):
                merged[-1] = Span(merged[-1].text + span.text, span.fonts, span.size)
            else:
                merged.append(span)
        if len(merged) == 1:
            return self.font_map.measurer(merged[0].fonts, merged[0].size, lang, tracking)
        return RichMeasurer([(span, self.font_map.measurer(span.fonts, span.size, lang, tracking))
                             for span in merged], lang)

    # ---- лестница ступеней --------------------------------------------------------------------------

    def ladder(self, blocks: list[Block], lang: str | None, policy: FitPolicy) -> tuple[list[Rung], int]:
        """Все ступени по порядку и сколько ступеней разрядки в каждом блоке (кегль, начертание)."""
        spans = [span for block in blocks for span in block]
        levels = 0
        if policy.condensed:
            levels = max((len(self._narrower(span, lang)[1]) for span in spans), default=0)
        base = max((span.size for span in spans), default=0.0)
        sizes = [base]
        floor = base * policy.min_scale
        size = base
        while base:
            size = math.floor((size - policy.size_step) / policy.size_step + 1e-9) * policy.size_step
            if size < floor - 1e-9 or size <= 0:
                break
            sizes.append(round(size, 2))
        trackings = _trackings(policy)
        rungs = [Rung(rung_size / base if base else 1.0, tracking, k_var, k_size)
                 for k_size, rung_size in enumerate(sizes) for k_var in range(levels + 1) for tracking in trackings]
        return rungs, len(trackings)

    # ---- попытки ------------------------------------------------------------------------------------

    def _try(self, block: Block, item: GroupItem, rung: Rung, lang: str | None, spacing: float,
             policy: FitPolicy) -> Fit:
        spans = self.apply(block, rung, lang, policy)
        text = "".join(span.text for span in spans)
        result = layout(self.measurer(spans, lang, rung.tracking), text, item.width, spacing)
        limit = self._max_lines(result, item.height, item.max_lines)
        fits = result.count <= limit and result.overflow <= OVERFLOW_EPS
        main = max(spans, key=lambda span: len(span.text))
        return Fit(fits, main.fonts, main.size, rung.tracking, result, rung.steps, spans)

    def _excess(self, fit: Fit, item: GroupItem) -> tuple[int, float]:
        return fit.layout.count - self._max_lines(fit.layout, item.height, item.max_lines), fit.layout.overflow

    def _first(self, block: Block, item: GroupItem, rungs: list[Rung], per_block: int,
               lang: str | None, spacing: float, policy: FitPolicy, start: int = 0) -> tuple[int | None, Fit]:
        """Первая ступень (не раньше start), на которой блок влезает, и лучшая попытка, если не влезает нигде.

        Внутри блока (кегль, начертание) чем плотнее разрядка, тем короче строки: если не помогла самая
        плотная — блок пропускается, если помогла — наименьшая нужная ищется делением пополам.
        """
        best: Fit | None = None

        def attempt(i: int) -> Fit:
            nonlocal best
            out = self._try(block, item, rungs[i], lang, spacing, policy)
            if best is None or self._excess(out, item) < self._excess(best, item):
                best = out
            return out

        for group in range(start // per_block, len(rungs) // per_block):
            low, last = max(group * per_block, start), group * per_block + per_block - 1
            first = attempt(low)
            if first.fits:
                return low, first
            if low == last or not attempt(last).fits:
                continue
            low, high = low + 1, last
            while low < high:
                mid = (low + high) // 2
                if attempt(mid).fits:
                    high = mid
                else:
                    low = mid + 1
            return low, self._try(block, item, rungs[low], lang, spacing, policy)
        return None, best

    # ---- точки входа ----------------------------------------------------------------------------------

    def fit(self, text: str | Block, fonts: FontSet | Face | None,  # noqa: PLR0913 — как FontMap.fit
            size: float | None, width: float,
            lang: str | None = None, height: float | None = None, max_lines: int | None = None,
            spacing: float = 1.0, policy: FitPolicy | None = None) -> Fit:
        policy = policy or FitPolicy()
        block = self.block(text, fonts, size)
        rungs, per_block = self.ladder([block], lang, policy)
        _, found = self._first(block, GroupItem(text, width, height, max_lines), rungs, per_block, lang, spacing,
                               policy)
        return found

    def fit_group(self, items: list[GroupItem], fonts: FontSet | Face | None, size: float | None,
                  lang: str | None = None, spacing: float = 1.0, policy: FitPolicy | None = None) -> GroupFit:
        """Одна настройка на всю группу: самая незаметная ступень, на которой влезает каждый блок.

        Блок, который не влезает ни на какой ступени, группу дальше не сжимает: он попадает в failed,
        а остальные блоки получают настройку, нужную им самим.
        """
        policy = policy or FitPolicy()
        blocks = [self.block(item.text, fonts, size) for item in items]
        rungs, per_block = self.ladder(blocks, lang, policy)

        def first(item_no: int, start: int = 0) -> int | None:
            return self._first(blocks[item_no], items[item_no], rungs, per_block, lang, spacing, policy, start)[0]

        need, failed = 0, []
        for item_no in range(len(items)):
            index = first(item_no)
            if index is None:
                failed.append(item_no)
            else:
                need = max(need, index)
        movable = [item_no for item_no in range(len(items)) if item_no not in failed]
        # Ступени не строго упорядочены по ширине (узкое начертание без уплотнения бывает уже исходного
        # с уплотнением), поэтому общая ступень проверяется и при необходимости сдвигается дальше.
        index = need
        while movable:
            later = [first(item_no, index) for item_no in movable]
            if any(i is None for i in later):
                failed += [item_no for item_no, i in zip(movable, later, strict=True) if i is None]
                movable = [item_no for item_no, i in zip(movable, later, strict=True) if i is not None]
                continue
            top = max(later)
            if top == index:
                break
            index = top
        rung = rungs[min(index, len(rungs) - 1)]
        fits = [self._try(block, item, rung, lang, spacing, policy) for block, item in zip(blocks, items, strict=True)]
        spans = [span for fit in fits for span in fit.spans]
        main = max(spans, key=lambda span: len(span.text)) if spans else None
        return GroupFit(not failed and all(fit.fits for fit in fits), main.fonts if main else _as_set(fonts),
                        main.size if main else size, rung.tracking, rung.steps, fits, sorted(failed), rung.scale)

    @staticmethod
    def _max_lines(result: Layout, height: float | None, max_lines: int | None) -> int:
        if max_lines is not None:
            return max_lines
        if height is not None and result.lines:
            pitch = max(line.height for line in result.lines)
            return max(1, int((height + 0.01) // pitch))
        return 1
