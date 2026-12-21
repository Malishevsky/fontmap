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
    wide = any(ord(c) > 0xFFFF for c in text)
    with _LOCK:
        it = _iterator(_break_locale(lang))
        it.setText(text)
        out = []
        for pos in it:
            status = it.getRuleStatus()
            out.append((pos, 100 <= status < 200))
    if wide:  # ICU считает в UTF-16: знаки вне BMP занимают две позиции
        to_py = {}
        u16 = 0
        for i, ch in enumerate(text):
            to_py[u16] = i
            u16 += 2 if ord(ch) > 0xFFFF else 1
        to_py[u16] = len(text)
        out = [(to_py[p], hard) for p, hard in out]
    # после «/» перед буквой или цифрой LibreOffice не переносит: «и/или», «makapahimulos/kagawasan»
    out = [(p, hard) for p, hard in out if hard or p == len(text) or not (text[p - 1] == "/" and text[p].isalnum())]
    if _keep_all(lang):
        out = [(p, hard) for p, hard in out if hard or p == len(text) or not (_hangul(text[p - 1]) and _hangul(text[p]))]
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


def _hangul(ch: str) -> bool:
    code = ord(ch)
    return 0xAC00 <= code <= 0xD7A3 or 0x1100 <= code <= 0x11FF or 0x3130 <= code <= 0x318F


def clusters(text: str) -> list[int]:
    """Границы графем (букв с диакритикой) — по ним рвётся слово, не влезающее в строку целиком."""
    with _LOCK:
        it = icu.BreakIterator.createCharacterInstance(icu.Locale("en"))
        it.setText(text)
        points = list(it)
    if any(ord(c) > 0xFFFF for c in text):
        to_py, u16 = {}, 0
        for i, ch in enumerate(text):
            to_py[u16] = i
            u16 += 2 if ord(ch) > 0xFFFF else 1
        to_py[u16] = len(text)
        points = [to_py[p] for p in points]
    return points
