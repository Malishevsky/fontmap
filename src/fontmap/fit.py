"""Подгонка текста в рамку: что делать, если перевод длиннее оригинала.

Порядок, от незаметного к заметному:
  1. текст как есть;
  2. уплотнить разрядку — до policy.min_tracking (по умолчанию −4 % кегля);
  3. узкий вариант того же семейства (Condensed, Narrow), тоже с уплотнением;
  4. уменьшить кегль шагами по policy.size_step, но не меньше policy.min_scale от исходного (−12 %).
Если не помогло ничего — возвращается лучшая попытка с fits=False и видно, сколько строк лишних.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace

from .layout import layout
from .model import Face, Fit, FontSet, Layout
from .scripts import ASIAN, COMPLEX, runs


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


class Fitter:
    def __init__(self, fontmap):
        self.fm = fontmap

    def _layout(self, text, fonts, size, width, lang, tracking, spacing) -> Layout:
        measurer = self.fm.measurer(fonts, size, lang, tracking)
        return layout(measurer, text, width, spacing)

    def fit(self, text: str, fonts: FontSet | Face, size: float, width: float, lang: str | None = None,
            height: float | None = None, max_lines: int | None = None, spacing: float = 1.0,
            policy: FitPolicy | None = None) -> Fit:
        policy = policy or FitPolicy()
        fonts = fonts if isinstance(fonts, FontSet) else FontSet(western=fonts)
        slot = _main_slot(text, lang)
        main = fonts.slots()[slot] or fonts.western
        variants = [main]
        if policy.condensed:
            variants += [v for v in self.fm.variants(main) if v.width < main.width]
        sizes = [size]
        floor = size * policy.min_scale
        s = size
        while True:
            s = math.floor((s - policy.size_step) / policy.size_step + 1e-9) * policy.size_step
            if s < floor - 1e-9 or s <= 0:
                break
            sizes.append(round(s, 2))
        best: Fit | None = None

        def attempt(use: FontSet, sz: float, tracking: float, k_var: int, k_size: int) -> Fit:
            nonlocal best
            result = self._layout(text, use, sz, width, lang, tracking, spacing)
            limit = self._max_lines(result, height, max_lines)
            fits = result.count <= limit and result.overflow <= 0.01
            steps = [name for name, on in (("tracking", tracking < 0), ("condensed", k_var > 0),
                                           ("size", k_size > 0)) if on]
            out = Fit(fits, use, sz, tracking, result, steps)
            if best is None or (result.count - limit, result.overflow) < (
                    best.layout.count - self._max_lines(best.layout, height, max_lines), best.layout.overflow):
                best = out
            return out

        trackings = _trackings(policy)
        for k_size, sz in enumerate(sizes):
            for k_var, face in enumerate(variants):
                use = fonts if face is main else _with_variant(fonts, slot, face)
                plain = attempt(use, sz, trackings[0], k_var, k_size)
                if plain.fits:
                    return plain
                if len(trackings) == 1:
                    continue
                # самая плотная разрядка не помогла — этот вариант пропускаем; помогла — ищем
                # наименьшее уплотнение делением пополам (чем плотнее, тем короче строки)
                densest = attempt(use, sz, trackings[-1], k_var, k_size)
                if not densest.fits:
                    continue
                lo, hi, found = 1, len(trackings) - 1, densest
                while lo < hi:
                    mid = (lo + hi) // 2
                    probe = attempt(use, sz, trackings[mid], k_var, k_size)
                    if probe.fits:
                        hi, found = mid, probe
                    else:
                        lo = mid + 1
                return found
        return best

    @staticmethod
    def _max_lines(result: Layout, height: float | None, max_lines: int | None) -> int:
        if max_lines is not None:
            return max_lines
        if height is not None and result.lines:
            pitch = max(line.height for line in result.lines)
            return max(1, int((height + 0.01) // pitch))
        return 1
