"""Подбор замены шрифтов и вёрстка текста без LibreOffice, по замерам LibreOffice.

Замеры (data/pack.json) сняты на определённых версиях шрифтов и LibreOffice: список файлов с пакетами
и версиями — pack.json, ключ files. Шрифты на машине должны быть те же; каких не хватает, FontMap.load()
пишет в лог, и начертания без файла в подборе не участвуют.

    fm = FontMap.load()
    fonts = fm.resolve("TimesNewRomanPS-BoldMT", lang="ru")
    fit = fm.fit("Никогда не запускайте насос всухую.", fonts, size=10, width=150, lang="ru")
"""

from .api import FontMap, FontsMismatchError
from .fit import FitPolicy, GroupFit, GroupItem
from .model import Face, Fit, FontSet, Layout, Line, Match, Span, WsStats
from .profile import Profile, parse_name
from .scripts import runs, scripts_of, slot_of, ws_of_language

__all__ = [
           "Face",
           "Fit",
           "FitPolicy",
           "FontMap",
           "FontSet",
           "FontsMismatchError",
           "GroupFit",
           "GroupItem",
           "Layout",
           "Line",
           "Match",
           "Profile",
           "Span",
           "WsStats",
           "parse_name",
           "runs",
           "scripts_of",
           "slot_of",
           "ws_of_language",
]
