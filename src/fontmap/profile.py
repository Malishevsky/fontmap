"""Профиль шрифта оригинала: что известно о шрифте из PDF, без самого файла шрифта.

Ширины символов берутся из /Widths (или /W у составных шрифтов) — в PDF они есть почти всегда,
даже когда шрифт не встроен. По ним подбирается замена той же ширины.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# Знаки, ширины которых сборщик сохраняет для каждого начертания: по ним сравниваются профили.
GREEK_RESERVED = 0x3A2  # пустая позиция в блоке греческих заглавных
REGULAR_WEIGHT = 400
MIN_FAMILY = 2  # имя семейства короче этого после отрезания хвоста — не семейство
ITALIC_ANGLE = 3  # наклон /ItalicAngle больше этого, градусов, — курсив
# /StemV меньше границы → насыщенность
STEM_WEIGHTS = ((60, 300), (110, 400), (140, 600))

PROFILE_CHARS = "".join(
    [chr(code) for code in range(0x20, 0x7F)]
    + [chr(code) for code in range(0xA0, 0x100)]
    + [chr(code) for code in range(0x410, 0x450)] + ["Ё", "ё"]
    + [chr(code) for code in range(0x391, 0x3CA) if code != GREEK_RESERVED]
)

_SUBSET = re.compile(r"^[A-Z]{6}\+")
_STYLE_WORDS = {
    "black": 900, "heavy": 900, "extrabold": 800, "ultrabold": 800, "bold": 700, "semibold": 600,
    "demibold": 600, "demi": 600, "medium": 500, "regular": 400, "roman": 400, "book": 400, "normal": 400,
    "light": 300, "extralight": 200, "ultralight": 200, "thin": 100,
}
_WIDTH_WORDS = {"ultracondensed": 1, "extracondensed": 2, "condensed": 3, "cond": 3, "narrow": 3,
                "semicondensed": 4, "semiexpanded": 6, "expanded": 7, "extended": 7, "wide": 7}
_DROP_TAIL = ("psmt", "mt", "ps", "std", "lt")


def name_key(name: str) -> str:
    """Ключ имени для сравнения: только буквы и цифры в нижнем регистре."""
    return re.sub(r"[^0-9a-z]", "", name.lower())


@dataclass(frozen=True)
class ParsedName:
    family: str  # имя семейства без начертания: «TimesNewRoman», «Arial Narrow»
    weight: int | None
    italic: bool
    width: int | None  # 1–9 как usWidthClass, None — не указано

    @property
    def key(self) -> str:
        return name_key(self.family)


_GLUED_STYLE = re.compile(r"(?:Semi|Demi|Extra|Ultra)?(?:Bold|Italic|Oblique|Light|Medium|Black|Heavy|Regular)$")


def is_style_word(word: str) -> bool:
    key = name_key(word)
    return key in _STYLE_WORDS or key in ("italic", "oblique", "it")


def parse_name(raw: str) -> ParsedName:
    """Разбирает имя шрифта из PDF: «ABCDEF+TimesNewRomanPS-BoldItalicMT» → TimesNewRoman, 700, курсив.

    Узкие варианты («Arial Narrow», «Roboto Condensed») остаются в имени семейства — это отдельные
    семейства, — но ширина всё равно отмечается.
    """
    name = _SUBSET.sub("", raw.strip())
    parts = re.split(r"[-,]", name, maxsplit=1)
    family, style = parts[0].strip(), (parts[1] if len(parts) > 1 else "")
    words = family.split()
    while len(words) > 1 and is_style_word(words[-1]):  # «Myriad Pro Light», «Arial Bold Italic»
        style = words.pop() + " " + style
    family = " ".join(words)
    for tail in _DROP_TAIL:  # TimesNewRomanPSMT, ArialMT
        if family.lower().endswith(tail) and len(family) > len(tail) + MIN_FAMILY:
            family = family[: -len(tail)]
            break
    while (glued := _GLUED_STYLE.search(family)) and len(family) - len(glued.group()) >= MIN_FAMILY + 1:  # ArialBold
        style = glued.group() + style
        family = family[: glued.start()]
    style_key = name_key(style)
    # «Roman Bold», «Regular Bold»: слово обычной насыщенности уступает любому другому слову начертания
    ranked = sorted(_STYLE_WORDS.items(), key=lambda kv: (kv[1] == REGULAR_WEIGHT, -len(kv[0])))
    weight = next((value for word, value in ranked if word in style_key), None)
    italic = "italic" in style_key or "oblique" in style_key or style_key.endswith("it")
    width_key = style_key + name_key(family)
    width = next((value for word, value in sorted(_WIDTH_WORDS.items(), key=lambda kv: -len(kv[0]))
                  if word in width_key), None)
    return ParsedName(family, weight, italic, width)


@dataclass
class Profile:
    """Что известно о шрифте оригинала.

    widths — ширины знаков в тысячных долях кегля (как /Widths в PDF): {"a": 556, "b": 556, ...}.
    counts — сколько раз знак встретился в документе: частые знаки весят больше при сравнении.
    serif/fixed/italic/weight — из /FontDescriptor (Flags, StemV, FontWeight) или по имени.
    """

    name: str = ""
    widths: dict[str, float] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=dict)
    serif: bool | None = None
    fixed: bool | None = None
    italic: bool | None = None
    weight: int | None = None
    width: int | None = None
    x_height: float | None = None
    cap_height: float | None = None

    @property
    def parsed(self) -> ParsedName:
        return parse_name(self.name)

    @property
    def cls(self) -> str | None:
        if self.fixed:
            return "mono"
        if self.serif is None:
            return None
        return "serif" if self.serif else "sans"

    def style(self) -> tuple[int, bool, int]:
        """Насыщенность, курсив, ширина: из дескриптора, а где его нет — из имени."""
        parsed = self.parsed
        weight = self.weight or parsed.weight or 400
        italic = self.italic if self.italic is not None else parsed.italic
        width = self.width or parsed.width or 5
        return weight, bool(italic), width

    @classmethod
    def from_descriptor(cls, name: str, widths: dict[str, float],  # noqa: PLR0913 — поля /FontDescriptor
                        flags: int = 0, stem_v: float | None = None,
                        font_weight: float | None = None, italic_angle: float = 0.0,
                        x_height: float | None = None, cap_height: float | None = None,
                        counts: dict[str, int] | None = None) -> Profile:
        """Профиль из полей PDF: /Flags (бит 1 — моноширинный, 2 — с засечками, 7 — курсив), /StemV."""
        weight = int(font_weight) if font_weight else _weight_from_stem(stem_v)
        return cls(name=name, widths=dict(widths), counts=dict(counts or {}),
                   serif=bool(flags & 2) if flags else None, fixed=bool(flags & 1) if flags else None,
                   italic=bool(flags & 64) or abs(italic_angle) > ITALIC_ANGLE if flags or italic_angle else None,
                   weight=weight, x_height=x_height, cap_height=cap_height)


def _weight_from_stem(stem_v: float | None) -> int | None:
    """Насыщенность по толщине основного штриха /StemV (приблизительно, для шрифтов без /FontWeight)."""
    if not stem_v:
        return None
    return next((weight for limit, weight in STEM_WEIGHTS if stem_v < limit), 700)
