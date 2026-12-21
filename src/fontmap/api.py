"""FontMap — точка входа модуля."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import subprocess
from pathlib import Path

from .data import load_pack
from .fit import FitPolicy, Fitter, GroupFit, GroupItem
from .layout import Measurer, layout
from .match import NARROWER, Matcher, check_prefer
from .model import Face, Fit, FontSet, Layout, Match, Span, WsStats
from .profile import Profile
from .scripts import ASIAN, COMPLEX, WESTERN, scripts_of, slot_of, ws_of_language
from .shaping import Shaper

LOG = logging.getLogger("fontmap")

SYSTEM_FONTS = Path("/usr/share/fonts/truetype/fontmap")  # сюда ставит шрифты deb-пакет fontmap-fonts
DEV_FONTS = Path(__file__).resolve().parents[2] / "build" / "fonts"  # после fontmap-build в репозитории
MANIFEST = "fontmap-fonts.json"


class FontsMismatch(RuntimeError):
    """Шрифты на диске не те, под которые собраны данные модуля."""


def face_from_record(rec: dict) -> Face:
    """Начертание из записи pack.json (или faces.json сборщика)."""
    scripts = {ws: WsStats(**stats) for ws, stats in rec.get("scripts", {}).items()}
    lo = rec.get("lo") or {"family": rec["family"], "bold": rec["bold"], "italic": rec["italic"]}
    return Face(id=rec["id"], file=rec["file"], index=rec.get("index", 0), ps_name=rec["ps_name"],
                family=lo["family"], bold=lo["bold"], italic=lo["italic"],
                group=rec.get("group") or rec.get("typo_family") or lo["family"],
                weight=rec["weight"], width=rec["width"], cls=rec["cls"], upem=rec["upem"],
                scripts=scripts, widths=rec.get("widths", {}), full=frozenset(rec.get("full", [])))


def glyph_fallback_family(faces: list[Face], face_id: str | None) -> tuple[Face, ...]:
    """Все начертания семейства запасного шрифта той же ширины: DejaVu Sans, Bold, Oblique, BoldOblique."""
    base = next((f for f in faces if f.id == face_id), None)
    if base is None:
        return ()
    return tuple(f for f in faces if f.group == base.group and f.width == base.width and f.cls == base.cls)


def find_fonts_dir(explicit: str | Path | None = None) -> Path:
    for candidate in (explicit, os.environ.get("FONTMAP_FONTS"), SYSTEM_FONTS, DEV_FONTS):
        if candidate and Path(candidate).is_dir():
            return Path(candidate)
    raise FileNotFoundError("не найдены шрифты fontmap: установите deb-пакет fontmap-fonts, "
                            "укажите папку в FONTMAP_FONTS или соберите пакет: fontmap-build all")


class FontMap:
    """Подбор шрифтов и вёрстка текста по замерам LibreOffice.

    fm = FontMap.load()
    fonts = fm.resolve("ABCDEF+SakkalMajalla-Bold", lang="ar")       # чем заменить шрифт оригинала
    fit = fm.fit("Перевод фразы", fonts, size=10, width=120, lang="ru")  # как уместить перевод в рамку
    """

    def __init__(self, pack: dict, fonts_dir: Path, strict: bool = True, prefer: str = NARROWER):
        self.pack = pack
        self.version = pack["version"]
        self.fonts_dir = fonts_dir
        self.faces = [face_from_record(rec) for rec in pack["faces"]]
        self._by_id = {f.id: f for f in self.faces}
        self.matcher = Matcher(self.faces, pack.get("fallback", {}), check_prefer(prefer))
        self.shaper = Shaper(fonts_dir)
        fallback_id = pack.get("glyph_fallback")
        self.glyph_fallback = glyph_fallback_family(self.faces, fallback_id)
        self.weak_western = frozenset(pack.get("weak_western", []))
        self._fitter = Fitter(self)
        self._check_manifest(strict)

    @classmethod
    def load(cls, pack: str | Path | None = None, fonts_dir: str | Path | None = None, strict: bool = True,
             prefer: str = NARROWER) -> FontMap:
        """Загружает данные модуля и находит шрифты.

        pack      — путь к pack.json; по умолчанию данные внутри модуля.
        fonts_dir — папка шрифтов; по умолчанию FONTMAP_FONTS, затем /usr/share/fonts/truetype/fontmap
                    (deb-пакет), затем build/fonts в репозитории.
        strict    — падать, если версия шрифтов на диске не совпадает с данными (иначе только предупреждение).
        prefer    — какую ошибку по ширине предпочитать при подборе замены:
                    "narrower" (по умолчанию) — при равной близости чуть уже оригинала: замена шире
                    даёт лишние строки и страницы; "nearest" — просто ближайшая по ширине.
                    Можно переопределить в каждом вызове подбора.
        """
        return cls(load_pack(Path(pack) if pack else None), find_fonts_dir(fonts_dir), strict, prefer)

    @property
    def prefer(self) -> str:
        return self.matcher.prefer

    @prefer.setter
    def prefer(self, value: str) -> None:
        self.matcher.prefer = check_prefer(value)

    def _check_manifest(self, strict: bool) -> None:
        manifest = self.fonts_dir / MANIFEST
        expected = self.pack.get("env", {}).get("fonts_sha")
        if not manifest.exists() or not expected:
            message = f"в {self.fonts_dir} нет {MANIFEST}: версию шрифтов не проверить"
        else:
            got = json.loads(manifest.read_text(encoding="utf-8")).get("fonts_sha")
            if got == expected:
                return
            message = f"шрифты в {self.fonts_dir} ({got}) не совпадают с данными модуля ({expected})"
        if strict and manifest.exists():
            raise FontsMismatch(message)
        LOG.warning(message)

    # ---- начертания ---------------------------------------------------------------------------
    def face(self, face_id: str) -> Face:
        return self._by_id[face_id]

    def families(self) -> list[str]:
        return sorted({f.group for f in self.faces})

    def variants(self, face: Face) -> list[Face]:
        """Другие ширины того же семейства и курсива, от узких к широким, с ближайшей насыщенностью."""
        # узкие варианты бывают отдельным семейством: «Liberation Sans» → «Liberation Sans Narrow»
        def related(f: Face) -> bool:
            return f.group == face.group or (f.group.startswith(face.group + " ") and f.width < face.width)

        same = [f for f in self.faces if related(f) and f.italic == face.italic and f.id != face.id]
        by_width: dict[int, Face] = {}
        for f in sorted(same, key=lambda f: (abs(f.weight - face.weight), f.id)):
            if f.weight != face.weight and abs(f.weight - face.weight) > 100:
                continue
            by_width.setdefault(f.width, f)
        return [by_width[w] for w in sorted(by_width, reverse=True)]

    def coverage(self, face: Face, lang: str) -> bool:
        """Покрывает ли начертание все буквы языка (по образцу текста на этом языке)."""
        return lang in face.full

    # ---- подбор -------------------------------------------------------------------------------
    @staticmethod
    def _ws(lang: str | None, ws: str | None) -> str:
        return ws or (ws_of_language(lang) if lang else "Latn")

    def by_name(self, name: str, lang: str | None = None, ws: str | None = None,
                profile: Profile | None = None, prefer: str | None = None) -> Match | None:
        """Замена по имени шрифта из PDF: сам шрифт или известная замена. None — имя не знаем."""
        return self.matcher.by_name(name, self._ws(lang, ws), profile, prefer)

    def by_profile(self, profile: Profile, lang: str | None = None, ws: str | None = None, limit: int = 5,
                   prefer: str | None = None) -> list[Match]:
        """Ближайшие по ширинам знаков начертания, лучшие первыми."""
        return self.matcher.by_profile(profile, self._ws(lang, ws), limit, prefer)

    def fallback(self, lang: str | None = None, ws: str | None = None, cls: str = "sans", weight: int = 400,
                 italic: bool = False, width: int = 5, prefer: str | None = None) -> Face:
        """Последняя замена для письменности и класса шрифта."""
        return self.matcher.fallback(self._ws(lang, ws), cls, weight, italic, width, prefer)

    def match(self, name: str | None = None, profile: Profile | None = None, lang: str | None = None,
              ws: str | None = None, prefer: str | None = None) -> Match:
        """Замена для одной письменности: имя → известная замена → профиль → последняя замена."""
        ws = self._ws(lang, ws)
        name = name or (profile.name if profile else "")
        if name:
            found = self.matcher.by_name(name, ws, profile, prefer)
            if found:
                return found
        if profile and profile.widths:
            ranked = self.matcher.by_profile(profile, ws, 1, prefer)
            if ranked and ranked[0].score <= 0.08:
                return ranked[0]
        if profile:
            weight, italic, width = profile.style()
            cls = profile.cls
        else:
            from .profile import parse_name
            parsed = parse_name(name)
            weight, italic, width, cls = parsed.weight or 400, parsed.italic, parsed.width or 5, None
        cls = cls or (self.matcher.known_cls(name) if name else None) or "sans"
        return Match(self.matcher.fallback(ws, cls, weight, italic, width, prefer), "fallback")

    def resolve(self, name: str | None = None, profile: Profile | None = None, lang: str | None = None,
                text: str | None = None, prefer: str | None = None) -> FontSet:
        """Шрифты для текста на языке lang вместо шрифта оригинала: по одному на слот LibreOffice.

        Решение принимается один раз на документ для шрифта оригинала и языка; подгонка потом
        меняет только разрядку, ширину начертания и кегль.
        """
        needed = [self._ws(lang, None)] if lang else []
        if text:
            needed += scripts_of(text, lang)
        needed = list(dict.fromkeys(needed)) or ["Latn"]
        slots: dict[str, Match] = {}
        for ws in needed:
            slot = slot_of(ws)
            if slot not in slots:
                slots[slot] = self.match(name, profile, ws=ws, prefer=prefer)
        if WESTERN not in slots:
            slots[WESTERN] = self.match(name, profile, ws="Latn", prefer=prefer)
        reasons = {slot: f"{m.how}: {m.face}" for slot, m in slots.items()}
        return FontSet(western=slots[WESTERN].face, asian=slots[ASIAN].face if ASIAN in slots else None,
                       complex=slots[COMPLEX].face if COMPLEX in slots else None, reasons=reasons)

    # ---- вёрстка ------------------------------------------------------------------------------
    def measurer(self, fonts: FontSet | Face, size: float, lang: str | None = None, tracking: float = 0.0) -> Measurer:
        return Measurer(self.shaper, fonts, size, lang, tracking, self.glyph_fallback, self.weak_western)

    def measure(self, text: str | list[Span], fonts: FontSet | Face | None = None, size: float | None = None,
                lang: str | None = None, tracking: float = 0.0) -> float:
        """Ширина текста в одну строку, пт — как в LibreOffice. text — строка или куски (Span)."""
        block = self._fitter.block(text, fonts, size)
        joined = "".join(sp.text for sp in block)
        return self._fitter.measurer(block, lang, tracking).bind(joined).width(0, len(joined))

    def line_height(self, fonts: FontSet | Face, size: float, lang: str | None = None, text: str | None = None,
                    spacing: float = 1.0) -> float:
        """Шаг строк, пт: по самому высокому шрифту, который понадобится тексту (или языку)."""
        sample = text or {"Latn": "Ag"}.get(self._ws(lang, None), "")
        if not sample:
            fonts = fonts if isinstance(fonts, FontSet) else FontSet(western=fonts)
            ws = self._ws(lang, None)
            return fonts.face_for(ws).pitch(ws) * size * spacing
        return self.measurer(fonts, size, lang).pitch(sample, spacing)

    def layout(self, text: str | list[Span], fonts: FontSet | Face | None = None, size: float | None = None,
               width: float | None = None, lang: str | None = None, tracking: float = 0.0,
               spacing: float = 1.0) -> Layout:
        """Строки текста в рамке шириной width пт — как их разложит LibreOffice. text — строка или куски."""
        if width is None:
            raise TypeError("нужна ширина рамки width")
        block = self._fitter.block(text, fonts, size)
        joined = "".join(sp.text for sp in block)
        return layout(self._fitter.measurer(block, lang, tracking), joined, width, spacing)

    def fit(self, text: str | list[Span], fonts: FontSet | Face | None = None, size: float | None = None,
            width: float | None = None, lang: str | None = None, height: float | None = None,
            max_lines: int | None = None, spacing: float = 1.0, policy: FitPolicy | None = None) -> Fit:
        """Уместить текст в рамку width × height (или в max_lines строк; без обоих — в одну строку).

        text — строка (тогда нужны fonts и size) или куски Span разного стиля: тогда все куски сжимаются
        одной ступенью — общая разрядка, общий коэффициент кегля, у каждого куска своё узкое начертание.
        Новые куски — в Fit.spans.
        """
        if width is None:
            raise TypeError("нужна ширина рамки width")
        return self._fitter.fit(text, fonts, size, width, lang, height, max_lines, spacing, policy)

    def fit_group(self, items: list[GroupItem | tuple], fonts: FontSet | Face | None = None,
                  size: float | None = None, lang: str | None = None, spacing: float = 1.0,
                  policy: FitPolicy | None = None) -> GroupFit:
        """Уместить группу блоков (заголовки таблицы, ячейки столбца, абзацы одного стиля) одной общей
        настройкой — по самому трудному блоку.

        items — GroupItem или кортежи (text, width[, height[, max_lines]]); text — строка (тогда нужны
        fonts и size) или куски Span.
        """
        items = [i if isinstance(i, GroupItem) else GroupItem(*i) for i in items]
        return self._fitter.fit_group(items, fonts, size, lang, spacing, policy)

    # ---- проверка окружения ---------------------------------------------------------------------
    def check(self, deep: bool = False) -> list[str]:
        """Проблемы окружения: нет файлов, другие хэши, fontconfig находит по имени не наш файл."""
        problems = []
        files = {f["file"]: f["sha256"] for f in self.pack.get("files", [])}
        for name, digest in files.items():
            path = self.fonts_dir / name
            if not path.exists():
                problems.append(f"нет файла {path}")
            elif deep and hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                problems.append(f"другой файл {path}: хэш не совпадает")
        if shutil.which("fc-match"):
            for face in {(f.family, f.bold, f.italic): f for f in self.faces if any(s.ok for s in f.scripts.values())}.values():
                pattern = f"{face.family}:weight={200 if face.bold else 80}:slant={100 if face.italic else 0}"
                out = subprocess.run(["fc-match", "-f", "%{file}", pattern], check=False, capture_output=True, text=True).stdout
                if Path(out).name != face.file:
                    problems.append(f"fontconfig по имени «{face}» находит {out or 'ничего'}, а не {face.file}")
        return problems
