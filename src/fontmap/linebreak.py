"""Где можно переносить строку: правила Unicode (UAX #14) из ICU, как в LibreOffice.

Для тайского, лаосского, кхмерского и бирманского ICU ищет границы слов по словарю: пробелов
между словами там нет.
"""

from __future__ import annotations

import threading
from functools import lru_cache

import icu

from .data import languages
from .scripts import icu_locale

BMP_LAST = 0xFFFF  # ICU считает позиции в UTF-16: знаки дальше занимают две
# статус правила ICU для обязательного переноса (UBRK_LINE_HARD): 100..199
HARD_BREAK_FIRST, HARD_BREAK_END = 100, 200
# слоги хангыля, чамо и совместимые чамо
HANGUL_RANGES = ((0xAC00, 0xD7A3), (0x1100, 0x11FF), (0x3130, 0x318F))

_LOCK = threading.Lock()


@lru_cache(maxsize=64)
def _iterator(locale: str) -> icu.BreakIterator:
    return icu.BreakIterator.createLineInstance(icu.Locale(locale))


def break_points(text: str, lang: str | None = None) -> list[tuple[int, bool]]:
    """Позиции, после которых можно перенести строку: [(индекс, обязательный ли перенос)].

    Последняя позиция — конец текста. Обязательный перенос — после перевода строки.
    """
    if not text:
        return []
    wide = any(ord(char) > BMP_LAST for char in text)
    with _LOCK:
        breaker = _iterator(_break_locale(lang))
        breaker.setText(text)
        out = []
        for pos in breaker:
            status = breaker.getRuleStatus()
            out.append((pos, HARD_BREAK_FIRST <= status < HARD_BREAK_END))
    if wide:  # ICU считает в UTF-16: знаки вне BMP занимают две позиции
        to_py = {}
        u16 = 0
        for i, char in enumerate(text):
            to_py[u16] = i
            u16 += 2 if ord(char) > BMP_LAST else 1
        to_py[u16] = len(text)
        out = [(to_py[pos], hard) for pos, hard in out]
    # после «/» перед буквой или цифрой LibreOffice не переносит: «и/или», «makapahimulos/kagawasan»
    out = [(pos, hard) for pos, hard in out
           if hard or pos == len(text) or not (text[pos - 1] == "/" and text[pos].isalnum())]
    if _keep_all(lang):
        out = [(pos, hard) for pos, hard in out
               if hard or pos == len(text) or not (_hangul(text[pos - 1]) and _hangul(text[pos]))]
    return out


def _break_locale(lang: str | None) -> str:
    locale = icu_locale(lang)
    info = (languages().get(lang) or languages().get(lang.split("-")[0])) if lang else None
    return f"{locale}@lb={info['lb']}" if info and info.get("lb") else locale


def _keep_all(lang: str | None) -> bool:
    """Корейский LibreOffice переносит только между словами; ICU 74 режим keep-all для строк не умеет."""
    if not lang:
        return False
    info = languages().get(lang) or languages().get(lang.split("-")[0])
    return bool(info and info.get("breaks") == "keep-all")


def _hangul(char: str) -> bool:
    code = ord(char)
    return any(first <= code <= last for first, last in HANGUL_RANGES)


def clusters(text: str) -> list[int]:
    """Границы графем (букв с диакритикой) — по ним рвётся слово, не влезающее в строку целиком."""
    with _LOCK:
        breaker = icu.BreakIterator.createCharacterInstance(icu.Locale("en"))
        breaker.setText(text)
        points = list(breaker)
    if any(ord(char) > BMP_LAST for char in text):
        to_py, u16 = {}, 0
        for i, char in enumerate(text):
            to_py[u16] = i
            u16 += 2 if ord(char) > BMP_LAST else 1
        to_py[u16] = len(text)
        points = [to_py[pos] for pos in points]
    return points
