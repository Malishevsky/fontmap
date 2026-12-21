"""fontmap — подбор замены шрифтов и вёрстка текста без LibreOffice, по замерам LibreOffice.

    from fontmap import FontMap
    fm = FontMap.load()
    fonts = fm.resolve("TimesNewRomanPS-BoldMT", lang="ru")
    fit = fm.fit("Никогда не запускайте насос всухую.", fonts, size=10, width=150, lang="ru")
"""

from .api import FontMap, FontsMismatch
from .fit import FitPolicy, GroupFit, GroupItem
from .model import Face, Fit, FontSet, Layout, Line, Match, Span, WsStats
from .profile import Profile, parse_name
from .scripts import runs, scripts_of, slot_of, ws_of_language

__version__ = "0.1.0"

__all__ = [
           "Face",
           "Fit",
           "FitPolicy",
           "FontMap",
           "FontSet",
           "FontsMismatch",
           "GroupFit",
           "GroupItem",
           "Layout",
           "Line",
           "Match",
           "Profile",
           "Span",
           "WsStats",
           "__version__",
           "parse_name",
           "runs",
           "scripts_of",
           "slot_of",
           "ws_of_language",
]
