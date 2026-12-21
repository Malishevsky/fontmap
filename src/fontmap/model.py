"""Типы, которые возвращает FontMap."""

from __future__ import annotations

from dataclasses import dataclass, field

from .scripts import ASIAN, COMPLEX, WESTERN, slot_of


@dataclass(frozen=True)
class WsStats:
    """Замер LibreOffice для начертания на одной письменности.

    scale    — во сколько раз ширина в LibreOffice больше ширины HarfBuzz (обычно 1.000 ± 0.003);
    spread   — разброс scale по образцам: чем меньше, тем точнее прогноз;
    pitch    — шаг строк при одинарном интервале в долях кегля;
    agree    — доля абзацев, где прогноз числа строк совпал с LibreOffice;
    fallback — LibreOffice брал часть знаков из другого шрифта;
    trusted  — начертанию можно доверять на этой письменности: LibreOffice нашёл его по имени,
               не подставлял другие шрифты, ширины и переносы совпали.

    В pack.json поля scale и trusted записаны под ключами "k" и "ok" (см. api.stats_from_record).
    """

    scale: float = 1.0
    spread: float = 0.0
    pitch: float = 1.2
    agree: float = 1.0
    fallback: bool = False
    trusted: bool = True
    samples: int = 0


@dataclass(frozen=True)
class Face:
    """Одно начертание из пакета шрифтов."""

    face_id: str
    file: str
    index: int
    ps_name: str
    family: str  # семейство для документа (имя ID1): так его ищут LibreOffice и Word
    bold: bool  # флаг «жирный» в документе
    italic: bool  # флаг «курсив» в документе
    group: str  # семейство целиком со всеми насыщенностями и ширинами (имя ID16): «Noto Sans»
    weight: int
    width: int  # 1–9: 5 — обычная, 3 — узкая (Condensed)
    cls: str  # sans, serif, mono
    upem: int
    scripts: dict[str, WsStats] = field(default_factory=dict, compare=False, hash=False)
    widths: dict[str, float] = field(default_factory=dict, compare=False, hash=False, repr=False)
    full: frozenset[str] = field(default_factory=frozenset, compare=False, hash=False, repr=False)

    def stats(self, script: str) -> WsStats | None:
        return self.scripts.get(script)

    def ok_for(self, script: str) -> bool:
        stats = self.scripts.get(script)
        return bool(stats and stats.trusted)

    def scale(self, script: str) -> float:
        stats = self.scripts.get(script)
        return stats.scale if stats else 1.0

    def pitch(self, script: str) -> float:
        stats = self.scripts.get(script)
        if stats:
            return stats.pitch
        known = [entry.pitch for entry in self.scripts.values()]
        return max(known) if known else 1.2

    def docx(self) -> dict:
        """Как записать начертание в документ: {"family": ..., "bold": ..., "italic": ...}."""
        return {"family": self.family, "bold": self.bold, "italic": self.italic}

    def __str__(self) -> str:
        style = " ".join(x for x, enabled in (("Bold", self.bold), ("Italic", self.italic)) if enabled) or "Regular"
        return f"{self.family} {style}"


@dataclass(frozen=True)
class FontSet:
    """Шрифты для текста: по одному на каждый слот LibreOffice.

    western — латиница, кириллица, греческий, армянский, грузинский (DOCX w:rFonts ascii/hAnsi);
    asian   — китайский, японский, корейский (eastAsia);
    complex — арабский, иврит, индийские, тайский и т. п. (cs).
    """

    western: Face
    asian: Face | None = None
    complex: Face | None = None
    reasons: dict[str, str] = field(default_factory=dict, compare=False, hash=False)

    def face_for(self, script: str) -> Face:
        slot = slot_of(script)
        if slot == ASIAN and self.asian is not None:
            return self.asian
        if slot == COMPLEX and self.complex is not None:
            return self.complex
        return self.western

    def slots(self) -> dict[str, Face | None]:
        return {WESTERN: self.western, ASIAN: self.asian, COMPLEX: self.complex}

    def docx(self) -> dict:
        """Шрифты для w:rFonts: ascii/hAnsi — западный, eastAsia — азиатский, cs — сложный."""
        western = self.western.family
        return {"ascii": western, "hAnsi": western,
                "eastAsia": (self.asian or self.western).family,
                "cs": (self.complex or self.western).family}


@dataclass(frozen=True)
class Match:
    """Найденная замена шрифта оригинала."""

    face: Face
    how: str  # installed (сам шрифт есть), known (известная замена), profile (по ширинам), fallback
    scale: float = 1.0  # ширина замены / ширина оригинала на тех же знаках; 1.03 — замена шире на 3 %
    spread: float = 0.0  # разброс этого отношения по знакам
    score: float = 0.0  # чем меньше, тем ближе

    def __str__(self) -> str:
        return f"{self.face} ({self.how}, ×{self.scale:.3f})"


@dataclass(frozen=True)
class Line:
    start: int
    end: int  # text[start:end], включая пробелы в конце строки
    width: float  # ширина без пробелов в конце, пт
    height: float  # шаг строки, пт


@dataclass(frozen=True)
class Layout:
    """Раскладка текста по строкам в рамке заданной ширины."""

    text: str
    lines: list[Line]
    width: float  # ширина рамки, пт
    height: float  # высота всех строк, пт
    margin: float  # насколько близко самое рискованное решение о переносе к границе (доля ширины)
    overflow: float  # насколько самая длинная строка вылезает за рамку, пт (0 — не вылезает)

    @property
    def borderline(self) -> bool:
        """LibreOffice может перенести по-другому: какое-то слово влезло или не влезло впритык."""
        return self.margin < BORDERLINE

    @property
    def count(self) -> int:
        return len(self.lines)

    def texts(self) -> list[str]:
        return [self.text[line.start:line.end].rstrip() for line in self.lines]


BORDERLINE = 0.015


@dataclass(frozen=True)
class Span:
    """Кусок блока своим стилем: «Внимание:» жирным, дальше обычным, «насос» курсивом.

    Блок — список кусков; текст блока — их тексты подряд. Вёрстка меряет каждый кусок его шрифтом,
    а подгонка сжимает все куски одной ступенью.
    """

    text: str
    fonts: FontSet | Face
    size: float


@dataclass(frozen=True)
class Fit:
    """Как уместить текст в рамку: какие шрифты, кегль и разрядка."""

    fits: bool
    fonts: FontSet
    size: float  # кегль, пт
    tracking: float  # разрядка в долях кегля: -0.02 — уплотнить на 2 % кегля после каждого знака
    layout: Layout
    steps: list[str] = field(default_factory=list)  # что пришлось сделать: tracking, condensed, size
    spans: list[Span] = field(default_factory=list)  # куски блока с новыми шрифтами и кеглями

    @property
    def spacing_pt(self) -> float:
        """Разрядка в пунктах — для fo:letter-spacing в ODT и w:spacing (×20) в DOCX."""
        return round(self.tracking * self.size, 3)
