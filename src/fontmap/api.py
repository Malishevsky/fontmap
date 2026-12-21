"""FontMap — точка входа: подбор замены шрифта и вёрстка текста по замерам LibreOffice."""

from __future__ import annotations

import hashlib
import logging
import shutil
import subprocess
from pathlib import Path

from .data import load_pack
from .fit import FitPolicy, Fitter, GroupFit, GroupItem
from .layout import Measurer, layout
from .match import NARROWER, Matcher, check_prefer
from .model import Face, Fit, FontSet, Layout, Match, Span, WsStats
from .profile import Profile, parse_name
from .scripts import ASIAN, COMPLEX, WESTERN, scripts_of, slot_of, ws_of_language
from .shaping import Shaper

LOG = logging.getLogger(__name__)

MAX_WEIGHT_STEP = 100  # другая ширина семейства — с насыщенностью не дальше соседней
PROFILE_ACCEPT = 0.08  # подбор по ширинам принят, если его оценка не хуже этой
# где искать шрифты, если папку не указали
SYSTEM_DIRS = (Path("/usr/share/fonts"), Path("/usr/local/share/fonts"), Path.home() / ".local/share/fonts")


class FontsMismatchError(RuntimeError):
    """Шрифтов на диске нет или они не те, под которые сняты замеры."""


# ключи замера в pack.json, которые называются иначе, чем поля WsStats
STATS_FIELDS = {"k": "scale", "ok": "trusted"}


def stats_from_record(stats: dict) -> WsStats:
    """Замер письменности из записи pack.json: {"k": ..., "spread": ..., "ok": ...} → WsStats."""
    return WsStats(**{STATS_FIELDS.get(key, key): value for key, value in stats.items()})


def face_from_record(rec: dict) -> Face:
    """Начертание из записи pack.json (или faces.json сборщика)."""
    scripts = {script: stats_from_record(stats) for script, stats in rec.get("scripts", {}).items()}
    lo_names = rec.get("lo") or {"family": rec["family"], "bold": rec["bold"], "italic": rec["italic"]}
    return Face(face_id=rec["id"], file=rec["file"], index=rec.get("index", 0), ps_name=rec["ps_name"],
                family=lo_names["family"], bold=lo_names["bold"], italic=lo_names["italic"],
                group=rec.get("group") or rec.get("typo_family") or lo_names["family"],
                weight=rec["weight"], width=rec["width"], cls=rec["cls"], upem=rec["upem"],
                scripts=scripts, widths=rec.get("widths", {}), full=frozenset(rec.get("full", [])))


def glyph_fallback_family(faces: list[Face], face_id: str | None) -> tuple[Face, ...]:
    """Все начертания семейства запасного шрифта той же ширины: DejaVu Sans, Bold, Oblique, BoldOblique."""
    base = next((face for face in faces if face.face_id == face_id), None)
    if base is None:
        return ()
    return tuple(face for face in faces
                 if face.group == base.group and face.width == base.width and face.cls == base.cls)


def locate_fonts(files: list[dict], where: str | Path | None = None, deep: bool = False
                 ) -> tuple[dict[str, Path], list[str]]:
    """Файлы шрифтов данных модуля на диске: имя → путь, и список проблем (нет файла, другая версия).

    Шрифт ищется по имени файла в папке where (с подпапками), без неё — в системных папках шрифтов; версия
    проверяется по размеру, а при deep — по sha256.
    """
    dirs = [Path(where)] if where else [folder for folder in SYSTEM_DIRS if folder.is_dir()]
    wanted = {rec["file"]: rec for rec in files}
    found: dict[str, Path] = {}
    for top in dirs:
        for path in sorted(top.rglob("*")):
            if path.name in wanted and path.name not in found and path.is_file():
                found[path.name] = path
    problems = []
    for name, rec in wanted.items():
        path = found.get(name)
        if path is None:
            problems.append(f"нет файла {name} (пакет {rec.get('package', '?')})")
        elif rec.get("size") and path.stat().st_size != rec["size"]:
            problems.append(f"другая версия {path}: размер {path.stat().st_size}, ожидался {rec['size']}")
        elif deep and hashlib.sha256(path.read_bytes()).hexdigest() != rec["sha256"]:
            problems.append(f"другая версия {path}: хэш не совпадает")
    return found, problems


class FontMap:
    """Подбор шрифтов и вёрстка текста по замерам LibreOffice.

    fm = FontMap.load()
    fonts = fm.resolve("ABCDEF+SakkalMajalla-Bold", lang="ar")       # чем заменить шрифт оригинала
    fit = fm.fit("Перевод фразы", fonts, size=10, width=120, lang="ru")  # как уместить перевод в рамку
    """

    def __init__(self, pack: dict, fonts: str | Path | None = None, strict: bool = False, prefer: str = NARROWER,
                 deep: bool = False) -> None:
        self.pack = pack
        self.version = pack["version"]
        self.fonts_dir = fonts
        self.paths, self.problems = locate_fonts(pack.get("files", []), fonts, deep)
        if self.problems:
            packages = sorted({problem.split("пакет ")[-1].rstrip(")")
                               for problem in self.problems if "пакет " in problem})
            message = (f"шрифты не совпадают с замерами ({len(self.problems)}): " + "; ".join(self.problems[:5])
                       + (f"; не хватает пакетов: {', '.join(packages)}" if packages else ""))
            if strict:
                raise FontsMismatchError(message)
            LOG.warning("%s — начертания без файла в подборе не участвуют", message)
        # начертания, файла которых нет, из подбора исключаются: замена — только шрифтом, который есть на диске
        records = [rec for rec in pack["faces"] if rec["file"] in self.paths]
        self.faces = [face_from_record(rec) for rec in records]
        self._by_id = {face.face_id: face for face in self.faces}
        self.matcher = Matcher(self.faces, pack.get("fallback", {}), check_prefer(prefer))
        self.shaper = Shaper(self.paths)
        fallback_id = pack.get("glyph_fallback")
        self.glyph_fallback = glyph_fallback_family(self.faces, fallback_id)
        self.weak_western = frozenset(pack.get("weak_western", []))
        self._fitter = Fitter(self)

    @classmethod
    def load(cls, pack: str | Path | None = None, fonts: str | Path | None = None, strict: bool = False,
             prefer: str = NARROWER, deep: bool = False) -> FontMap:
        """Загружает замеры и находит файлы шрифтов.

        pack   — путь к pack.json; по умолчанию данные внутри модуля.
        fonts  — папка шрифтов (с подпапками); по умолчанию системные папки (/usr/share/fonts и т. д.).
        strict — падать, если какого-то шрифта нет или он другой версии. По умолчанию — нет: предупреждение
                 в лог (какие файлы и пакеты), а начертания без файла в подборе не участвуют.
        deep   — сверять sha256 файлов, а не только размер (медленнее: читает все файлы).
        prefer — какую ошибку по ширине предпочитать при подборе замены:
                 "narrower" (по умолчанию) — при равной близости чуть уже оригинала: замена шире
                 даёт лишние строки и страницы; "nearest" — просто ближайшая по ширине.
                 Можно переопределить в каждом вызове подбора.
        """
        return cls(load_pack(Path(pack) if pack else None), fonts, strict, prefer, deep)

    @property
    def prefer(self) -> str:
        return self.matcher.prefer

    @prefer.setter
    def prefer(self, value: str) -> None:
        self.matcher.prefer = check_prefer(value)

    # ---- начертания ---------------------------------------------------------------------------
    def face(self, face_id: str) -> Face:
        return self._by_id[face_id]

    def families(self) -> list[str]:
        return sorted({face.group for face in self.faces})

    def variants(self, face: Face) -> list[Face]:
        """Другие ширины того же семейства и курсива, от узких к широким, с ближайшей насыщенностью."""
        # узкие варианты бывают отдельным семейством: «Liberation Sans» → «Liberation Sans Narrow»
        def related(other: Face) -> bool:
            return other.group == face.group or (other.group.startswith(face.group + " ")
                                                 and other.width < face.width)

        same = [other for other in self.faces
                if related(other) and other.italic == face.italic and other.face_id != face.face_id]
        by_width: dict[int, Face] = {}
        for other in sorted(same, key=lambda other: (abs(other.weight - face.weight), other.face_id)):
            if other.weight != face.weight and abs(other.weight - face.weight) > MAX_WEIGHT_STEP:
                continue
            by_width.setdefault(other.width, other)
        return [by_width[width] for width in sorted(by_width, reverse=True)]

    def coverage(self, face: Face, lang: str) -> bool:
        """Покрывает ли начертание все буквы языка (по образцу текста на этом языке)."""
        return lang in face.full

    # ---- подбор -------------------------------------------------------------------------------
    @staticmethod
    def _ws(lang: str | None, script: str | None) -> str:
        return script or (ws_of_language(lang) if lang else "Latn")

    def by_name(self, name: str, lang: str | None = None, script: str | None = None,
                profile: Profile | None = None, prefer: str | None = None) -> Match | None:
        """Замена по имени шрифта из PDF: сам шрифт или известная замена. None — имя не знаем."""
        return self.matcher.by_name(name, self._ws(lang, script), profile, prefer)

    def by_profile(self, profile: Profile, lang: str | None = None, script: str | None = None, limit: int = 5,
                   prefer: str | None = None) -> list[Match]:
        """Ближайшие по ширинам знаков начертания, лучшие первыми."""
        return self.matcher.by_profile(profile, self._ws(lang, script), limit, prefer)

    def fallback(self, lang: str | None = None, script: str | None = None, cls: str = "sans", weight: int = 400,
                 italic: bool = False, width: int = 5, prefer: str | None = None) -> Face:
        """Последняя замена для письменности и класса шрифта."""
        return self.matcher.fallback(self._ws(lang, script), cls, weight, italic, width, prefer)

    def match(self, name: str | None = None, profile: Profile | None = None, lang: str | None = None,
              script: str | None = None, prefer: str | None = None) -> Match:
        """Замена для одной письменности: имя → известная замена → профиль → последняя замена."""
        script = self._ws(lang, script)
        name = name or (profile.name if profile else "")
        if name:
            found = self.matcher.by_name(name, script, profile, prefer)
            if found:
                return found
        if profile and profile.widths:
            ranked = self.matcher.by_profile(profile, script, 1, prefer)
            if ranked and ranked[0].score <= PROFILE_ACCEPT:
                return ranked[0]
        if profile:
            weight, italic, width = profile.style()
            cls = profile.cls
        else:
            parsed = parse_name(name)
            weight, italic, width, cls = parsed.weight or 400, parsed.italic, parsed.width or 5, None
        cls = cls or (self.matcher.known_cls(name) if name else None) or "sans"
        return Match(self.matcher.fallback(script, cls, weight, italic, width, prefer), "fallback")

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
        for script in needed:
            slot = slot_of(script)
            if slot in slots:
                continue
            try:
                slots[slot] = self.match(name, profile, script=script, prefer=prefer)
            except LookupError as exc:
                # редкая письменность (готская, руны) без замеренного шрифта: её знаки LibreOffice наберёт
                # запасным шрифтом, а слот возьмёт шрифт другой письменности текста
                LOG.debug("письменность %s пропущена: %s", script, exc)
        if WESTERN not in slots:
            slots[WESTERN] = self.match(name, profile, script="Latn", prefer=prefer)
        reasons = {slot: f"{match.how}: {match.face}" for slot, match in slots.items()}
        return FontSet(western=slots[WESTERN].face, asian=slots[ASIAN].face if ASIAN in slots else None,
                       complex=slots[COMPLEX].face if COMPLEX in slots else None, reasons=reasons)

    # ---- вёрстка ------------------------------------------------------------------------------
    def measurer(self, fonts: FontSet | Face, size: float, lang: str | None = None, tracking: float = 0.0) -> Measurer:
        return Measurer(self.shaper, fonts, size, lang, tracking, self.glyph_fallback, self.weak_western)

    def measure(self, text: str | list[Span], fonts: FontSet | Face | None = None, size: float | None = None,
                lang: str | None = None, tracking: float = 0.0) -> float:
        """Ширина текста в одну строку, пт — как в LibreOffice. text — строка или куски (Span)."""
        block = self._fitter.block(text, fonts, size)
        joined = "".join(span.text for span in block)
        return self._fitter.measurer(block, lang, tracking).bind(joined).width(0, len(joined))

    def line_height(self, fonts: FontSet | Face, size: float, lang: str | None = None, text: str | None = None,
                    spacing: float = 1.0) -> float:
        """Шаг строк, пт: по самому высокому шрифту, который понадобится тексту (или языку)."""
        sample = text or {"Latn": "Ag"}.get(self._ws(lang, None), "")
        if not sample:
            fonts = fonts if isinstance(fonts, FontSet) else FontSet(western=fonts)
            script = self._ws(lang, None)
            return fonts.face_for(script).pitch(script) * size * spacing
        return self.measurer(fonts, size, lang).pitch(sample, spacing)

    def layout(self, text: str | list[Span], fonts: FontSet | Face | None = None, size: float | None = None,
               width: float | None = None, lang: str | None = None, tracking: float = 0.0,
               spacing: float = 1.0) -> Layout:
        """Строки текста в рамке шириной width пт — как их разложит LibreOffice. text — строка или куски."""
        if width is None:
            raise TypeError("нужна ширина рамки width")
        block = self._fitter.block(text, fonts, size)
        joined = "".join(span.text for span in block)
        return layout(self._fitter.measurer(block, lang, tracking), joined, width, spacing)

    def fit(self, text: str | list[Span], fonts: FontSet | Face | None = None,  # noqa: PLR0913 — рамка и политика
            size: float | None = None,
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
        """Проблемы окружения: нет файлов, другие версии, fontconfig находит по имени не наш файл."""
        problems = (list(locate_fonts(self.pack.get("files", []), self.fonts_dir, deep=deep)[1]) if deep
                    else list(self.problems))
        if shutil.which("fc-match"):
            reliable = {(face.family, face.bold, face.italic): face for face in self.faces
                        if any(stats.trusted for stats in face.scripts.values())}
            for face in reliable.values():
                pattern = f"{face.family}:weight={200 if face.bold else 80}:slant={100 if face.italic else 0}"
                out = subprocess.run(["fc-match", "-f", "%{file}", pattern],  # noqa: S603 — fc-match без оболочки
                                     check=False, capture_output=True, text=True).stdout
                if Path(out).name != face.file:
                    problems.append(f"fontconfig по имени «{face}» находит {out or 'ничего'}, а не {face.file}")
        return problems
