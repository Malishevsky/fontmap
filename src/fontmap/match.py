"""Подбор замены шрифта оригинала.

Порядок (решение принимается один раз на документ для пары «шрифт оригинала, письменность»):
  1. по имени: сам шрифт есть в пакете;
  2. по имени: известная замена из known.json, если есть профиль — с проверкой ширин
     (шире не больше чем на 1,5 %, уже не больше чем на 3 %);
  3. по профилю: ближайший по ширинам знаков, классу (с засечками / без / моноширинный) и насыщенности;
     при равной близости — чуть более узкий: шире оригинала штрафуется втрое сильнее;
  4. последняя замена для письменности и класса — никогда не «что найдёт fontconfig».
В каждом шаге годятся только начертания, надёжные на этой письменности по замеру LibreOffice.
"""

from __future__ import annotations

import math
from collections.abc import Iterable

from .data import known
from .model import Face, Match
from .profile import ParsedName, Profile, is_style_word, name_key, parse_name

# Известная замена отвергается, если по ширинам расходится больше допуска. Допуск несимметричный:
# замена шире оригинала даёт лишние строки и страницы, а уже — только чуть больше воздуха.
KNOWN_WIDER = 0.015  # шире не больше чем на 1,5 %
KNOWN_NARROWER = 0.03  # уже не больше чем на 3 %
WIDER_PENALTY = 3.0  # во сколько раз «шире на x %» хуже, чем «уже на x %», при выборе по профилю
NEAREST_TOLERANCE = 0.03  # допуск в обе стороны для режима «просто ближайший»
KNOWN_MAX_SPREAD = 0.03  # и знаки по отдельности расходятся в среднем не больше чем на 3 %

NARROWER = "narrower"  # по умолчанию: при равной близости лучше чуть уже оригинала
NEAREST = "nearest"  # просто ближайший по ширине, в обе стороны одинаково
PREFER = (NARROWER, NEAREST)
MIN_COMMON = 8  # меньше общих знаков — профиль по ширинам не сравнить
PROFILE_MAX_SCORE = 0.08  # хуже этого — по профилю ничего не нашлось, идём к последней замене


def family_keys(name: str, parsed: ParsedName) -> list[str]:
    """Ключи семейства по имени шрифта, от длинного к короткому: имя до «-» целиком, затем без слов
    начертания с конца по одному («Times New Roman Bold» → «Times New Roman»: «Roman» — тоже слово
    начертания, но семейство с ним известно), затем семейство разбора имени."""
    words = name.split("+", 1)[-1].split("-")[0].split(",")[0].split()
    keys = [name_key(" ".join(words))]
    while len(words) > 1 and is_style_word(words[-1]):
        words.pop()
        keys.append(name_key(" ".join(words)))
    keys.append(parsed.key)
    return list(dict.fromkeys(keys))


def check_prefer(prefer: str) -> str:
    if prefer not in PREFER:
        raise ValueError(f"prefer должен быть одним из {PREFER}, а не {prefer!r}")
    return prefer


def width_penalty(scale: float, prefer: str = NARROWER) -> float:
    """Насколько плохо отличие ширины. В режиме narrower замена шире оригинала штрафуется втрое сильнее."""
    off = math.log(scale)
    return off * WIDER_PENALTY if off > 0 and prefer == NARROWER else abs(off)


def within_tolerance(scale: float, prefer: str = NARROWER, spread: float = 0.0) -> bool:
    if spread > KNOWN_MAX_SPREAD:
        return False
    if prefer == NEAREST:
        return abs(scale - 1) <= NEAREST_TOLERANCE
    return 1 - KNOWN_NARROWER <= scale <= 1 + KNOWN_WIDER


def style_distance(face: Face, weight: int, italic: bool, width: int, prefer: str = NARROWER) -> float:
    # в режиме narrower из двух ширин начертания, одинаково далёких от нужной, берём более узкую
    wider = face.width - width
    width_cost = wider * 2.0 if wider > 0 and prefer == NARROWER else abs(wider) * 1.5
    return abs(face.weight - weight) / 100 + (3.0 if face.italic != italic else 0.0) + width_cost


def best_style(faces: Iterable[Face], weight: int, italic: bool, width: int, prefer: str = NARROWER) -> Face | None:
    faces = list(faces)
    if not faces:
        return None
    return min(faces, key=lambda face: (style_distance(face, weight, italic, width, prefer), face.face_id))


def compare_widths(profile: Profile, face: Face) -> tuple[float, float, int] | None:
    """Отношение ширин замены к оригиналу на общих знаках: (масштаб, разброс, число знаков)."""
    logs: list[tuple[float, float]] = []
    for char, w_pdf in profile.widths.items():
        w_face = face.widths.get(char)
        if not w_pdf or not w_face or char.isspace():
            continue
        weight = float(profile.counts.get(char, 1)) if profile.counts else 1.0
        if char.isalpha():
            weight *= 2.0  # буквы важнее знаков препинания: их больше в тексте
        logs.append((math.log(w_face / w_pdf), weight))
    if len(logs) < MIN_COMMON:
        return None
    logs.sort()
    total = sum(weight for _, weight in logs)
    acc = 0.0
    median = logs[-1][0]
    for value, weight in logs:
        acc += weight
        if acc >= total / 2:
            median = value
            break
    spread = sum(abs(value - median) * weight for value, weight in logs) / total
    return math.exp(median), spread, len(logs)


class Matcher:
    def __init__(self, faces: list[Face], fallback: dict[str, dict[str, list[str]]], prefer: str = NARROWER) -> None:
        self.prefer = check_prefer(prefer)
        self.faces = faces
        self.fallback_table = fallback
        self.by_family: dict[str, list[Face]] = {}
        for face in faces:
            for key in {name_key(face.family), name_key(face.group), name_key(face.ps_name.split("-")[0])}:
                self.by_family.setdefault(key, []).append(face)
        self.known_index = {name_key(name): entry for name, entry in known().items()}

    # ---- шаг 1 и 2: по имени -------------------------------------------------------------
    def _family(self, family: str, script: str) -> list[Face]:
        return [face for face in self.by_family.get(name_key(family), []) if face.ok_for(script)]

    def by_name(self, name: str, script: str, profile: Profile | None = None,
                prefer: str | None = None) -> Match | None:
        prefer = check_prefer(prefer or self.prefer)
        parsed = parse_name(name)
        if profile:
            weight, italic, width = profile.style()
        else:
            weight, italic, width = parsed.weight or 400, parsed.italic, parsed.width or 5
        keys = family_keys(name, parsed)
        for key in keys:
            faces = [face for face in self.by_family.get(key, []) if face.ok_for(script)]
            if faces:
                face = best_style(faces, weight, italic, width, prefer)
                return self._with_widths(Match(face, "installed"), profile, prefer)
        for key in keys:
            entry = self.known_index.get(key)
            if entry is None:
                continue
            width = width if (profile and profile.width) or parsed.width else entry.get("width", 5)
            for family in entry["replace"].get(script, []) + entry["replace"].get("*", []):
                face = best_style(self._family(family, script), weight, italic, width, prefer)
                if face is None:
                    continue
                match = self._with_widths(Match(face, "known"), profile, prefer)
                compared = profile is not None and compare_widths(profile, face) is not None
                if not compared or within_tolerance(match.scale, prefer, match.spread):
                    return match
            return None
        return None

    @staticmethod
    def _with_widths(match: Match, profile: Profile | None, prefer: str = NARROWER) -> Match:
        if profile is None or not profile.widths:
            return match
        cmp = compare_widths(profile, match.face)
        if cmp is None:
            return match
        scale, spread, _ = cmp
        return Match(match.face, match.how, scale, spread, width_penalty(scale, prefer) + 2 * spread)

    def known_cls(self, name: str) -> str | None:
        for key in family_keys(name, parse_name(name)):
            entry = self.known_index.get(key)
            if entry:
                return entry["cls"]
        return None

    # ---- шаг 3: по профилю ---------------------------------------------------------------
    def by_profile(self, profile: Profile, script: str, limit: int = 5, prefer: str | None = None) -> list[Match]:
        prefer = check_prefer(prefer or self.prefer)
        weight, italic, _width = profile.style()
        cls = profile.cls
        out = []
        for face in self.faces:
            if not face.ok_for(script):
                continue
            cmp = compare_widths(profile, face)
            if cmp is None:
                continue
            scale, spread, _ = cmp
            score = width_penalty(scale, prefer) + 2 * spread
            if cls and face.cls != cls:
                score += 0.05
            score += abs(face.weight - weight) / 4000 + (0.03 if face.italic != italic else 0.0)
            out.append(Match(face, "profile", scale, spread, score))
        out.sort(key=lambda match: (match.score, match.face.face_id))
        return out[:limit]

    # ---- шаг 4: последняя замена -----------------------------------------------------------
    def fallback(self, script: str, cls: str = "sans", weight: int = 400, italic: bool = False, width: int = 5,
                 prefer: str | None = None) -> Face:
        prefer = check_prefer(prefer or self.prefer)
        table = self.fallback_table.get(script) or self.fallback_table.get("*") or {}
        for cls_name in (cls, "sans", "serif", "mono"):
            for family in table.get(cls_name, []):
                face = best_style(self._family(family, script), weight, italic, width, prefer)
                if face is not None:
                    return face
        candidates = [face for face in self.faces if face.ok_for(script)]
        face = best_style(candidates, weight, italic, width, prefer)
        if face is None:
            raise LookupError(f"в пакете нет надёжного шрифта для письменности {script}")
        return face
