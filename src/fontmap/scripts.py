"""Письменности: какой письменностью написан текст и в какой слот шрифта её кладёт LibreOffice.

Письменность (ws) — ключ подбора шрифтов: Latn, Cyrl, Grek, Arab, Hebr, Deva, Thai, ...
Иероглифы делятся по варианту: Hans, Hant, Jpan, Kore — у одного знака в них разное начертание,
и шрифт выбирается по языку, а не по самому знаку.

LibreOffice (и Word) держат у текста три шрифта: западный, азиатский и сложный (CTL).
Каждая письменность попадает ровно в один слот; в DOCX это w:rFonts ascii/hAnsi, eastAsia и cs.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from functools import lru_cache

import icu

from .data import languages

ASIAN = "asian"
COMPLEX = "complex"
WESTERN = "western"

CJK_WS = ("Hans", "Hant", "Jpan", "Kore")
COMPLEX_WS = ("Arab", "Hebr", "Ethi", "Deva", "Beng", "Guru", "Gujr", "Orya", "Taml", "Telu", "Knda", "Mlym",
              "Sinh", "Thai", "Laoo", "Khmr", "Mymr", "Tibt", "Syrc", "Thaa")  # Ethi: замерено, LO берёт CTL-шрифт
RTL_WS = ("Arab", "Hebr", "Syrc", "Thaa")
# письменности ICU, которые для подбора шрифта сводятся к одной: кана и ханьцзы — к варианту иероглифов
_HAN = ("Hani", "Bopo")
_NEUTRAL = ("Zyyy", "Zinh", "Zzzz")


def slot_of(script: str) -> str:
    """Слот шрифта LibreOffice для письменности: western, asian или complex."""
    if script in CJK_WS:
        return ASIAN
    if script in COMPLEX_WS:
        return COMPLEX
    return WESTERN


def ws_of_language(lang: str) -> str:
    """Письменность языка перевода (код Lingvanex: en, ru, zh-Hans, ...)."""
    info = languages().get(lang) or languages().get(lang.split("-")[0])
    if info is None:
        raise KeyError(f"нет языка {lang!r} в таблице языков")
    return info["ws"]


def icu_locale(lang: str | None) -> str:
    if not lang:
        return "en"
    info = languages().get(lang) or languages().get(lang.split("-")[0])
    return info["icu"] if info else lang.replace("-", "_")


def is_rtl(lang: str) -> bool:
    info = languages().get(lang) or languages().get(lang.split("-")[0])
    return bool(info and info["rtl"])


@lru_cache(maxsize=4096)
def _icu_script(char: str) -> str:
    return icu.Script.getScript(ord(char)).getShortName()


def _cjk_variant(lang: str | None, has_kana: bool, has_hangul: bool) -> str:
    if lang:
        script = ws_of_language(lang) if (lang in languages() or lang.split("-")[0] in languages()) else None
        if script in CJK_WS:
            return script
    if has_kana:
        return "Jpan"
    if has_hangul:
        return "Kore"
    return "Hans"


@dataclass(frozen=True)
class Run:
    """Кусок текста одной письменности: text[start:end]."""

    script: str
    start: int
    end: int

    @property
    def slot(self) -> str:
        return slot_of(self.script)


def char_ws(char: str, cjk: str) -> str | None:
    """Письменность знака; None — нейтральный знак (пробел, цифра, знак препинания)."""
    code = _icu_script(char)
    if code in _NEUTRAL:
        return None
    if code in _HAN or code in ("Hira", "Kana"):
        return cjk
    if code == "Hang":
        return "Kore"
    return code


WEAK_SPACES = False  # пробелы внутри текста таких письменностей остаются в её шрифте


WEAK_LIMIT = 0x100  # в западный шрифт уходят только нейтральные знаки ASCII и Latin-1: «» · × цифры, ,.()


def _goes_western(char: str, current: str | None, weak_western: frozenset[str]) -> bool:
    return (current in weak_western and ord(char) < WEAK_LIMIT and _icu_script(char) == "Zyyy"
            and (WEAK_SPACES or not char.isspace()))


@lru_cache(maxsize=32768)
def runs(text: str, lang: str | None = None, weak_western: frozenset[str] = frozenset()) -> tuple[Run, ...]:
    """Делит текст на куски по письменностям (результат кэшируется: вёрстка спрашивает одно и то же часто).

    Нейтральные знаки (пробелы, цифры, пунктуация) приклеиваются к предыдущему куску, а в начале
    текста — к следующему, как это делает LibreOffice. Вариант иероглифов берётся из языка, а без
    языка — по кане (японский) и хангылю (корейский), иначе упрощённый китайский.

    weak_western — письменности, в тексте которых LibreOffice рисует нейтральные знаки (запятую,
    точку, цифры) западным шрифтом: так он делает, например, в корейском и телугу, но не в арабском.
    Список меряет сборщик, он лежит в pack.json.
    """
    if not text:
        return ()
    has_kana = any(_icu_script(char) in ("Hira", "Kana") for char in text)
    has_hangul = any(_icu_script(char) == "Hang" for char in text)
    cjk = _cjk_variant(lang, has_kana, has_hangul)
    default = None
    if lang:
        if lang in languages() or lang.split("-")[0] in languages():
            default = ws_of_language(lang)
    out: list[Run] = []
    current: str | None = None
    start = 0
    for i, char in enumerate(text):
        script = char_ws(char, cjk)
        if script is None and _goes_western(char, current, weak_western):
            script = "Latn"
        if script is None or script == current:
            continue
        if current is None:
            current = script
            continue
        out.append(Run(current, start, i))
        current, start = script, i
    out.append(Run(current or default or "Latn", start, len(text)))
    return tuple(out)


def scripts_of(text: str, lang: str | None = None) -> list[str]:
    """Письменности текста в порядке появления, без повторов."""
    seen: list[str] = []
    for run in runs(text, lang):
        if run.script not in seen:
            seen.append(run.script)
    return seen


LETTER_CATEGORIES = ("Lu", "Ll", "Lt", "Lm", "Lo", "Mn", "Mc", "Nd")


def language_chars(text: str, script: str | None = None) -> set[str]:
    """Знаки, по которым проверяется покрытие языка шрифтом: буквы, диакритика и цифры.

    Со script — только знаки этой письменности: латинские вставки в кхмерском тексте идут в западный
    шрифт, и от шрифта письменности их не требуют.
    """
    cjk = script if script in CJK_WS else "Hans"
    return {char for char in text if unicodedata.category(char) in LETTER_CATEGORIES
            and (script is None or char_ws(char, cjk) == script)}
