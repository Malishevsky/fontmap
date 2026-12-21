"""Шаг 2 сборки: разобрать файлы шрифтов — имена, класс, метрики, покрытие языков, ширины символов."""

from __future__ import annotations

import json
import logging

from fontTools.ttLib import TTCollection, TTFont

from fontmap.profile import PROFILE_CHARS
from fontmap.scripts import language_chars, ws_of_language

from .paths import BuildPaths, read_json

LOG = logging.getLogger("fontmap.build")
# PANOSE bSerifStyle: 2..10 — засечки разных видов, 11..13 — рубленые
PANOSE_SERIF, PANOSE_SANS = range(2, 11), (11, 12, 13)
MIN_COVERAGE = 0.5  # язык покрыт, если в шрифте есть хотя бы половина его букв
# покрытие языка считается полным с этого уровня: в образцах бывают редкие знаки (кавычки, тире другой формы)
FULL_COVERAGE = 0.995


def _name(font: TTFont, *ids: int) -> str:
    table = font["name"]
    for name_id in ids:
        for plat, enc, lang in ((3, 1, 0x409), (1, 0, 0), (3, 1, None)):
            for rec in table.names:
                if rec.nameID == name_id and rec.platformID == plat and rec.platEncID == enc and (
                        lang is None or rec.langID == lang):
                    return rec.toUnicode().strip()
    return ""


def _cls(family: str, font: TTFont) -> str:
    low = family.lower()
    if font["post"].isFixedPitch or " mono" in low or low.endswith("mono"):
        return "mono"
    if "serif" in low and "sans" not in low:
        return "serif"
    if any(w in low for w in ("naskh", "nastaliq", "tinos", "caladea", "times")):
        return "serif"
    if any(w in low for w in ("sans", "kufi", "arimo", "carlito", "liberation sans")):
        return "sans"
    os2 = font["OS/2"]
    serif_style = getattr(os2.panose, "bSerifStyle", 0)
    return "sans" if serif_style in PANOSE_SANS else "serif" if serif_style in PANOSE_SERIF else "sans"


def _face(font: TTFont, file: str, index: int, digest: str, samples: dict[str, set[str]]) -> dict:
    os2, head, hhea = font["OS/2"], font["head"], font["hhea"]
    upem = head.unitsPerEm
    cmap = font.getBestCmap() or {}
    family = _name(font, 1)
    style = _name(font, 2) or "Regular"
    typo_family = _name(font, 16, 1)
    low_style = style.lower()
    italic = bool(os2.fsSelection & 1) or "italic" in low_style or "oblique" in low_style
    bold = low_style.startswith("bold")
    hmtx = font["hmtx"].metrics
    widths = {}
    for ch in PROFILE_CHARS:
        glyph = cmap.get(ord(ch))
        if glyph is not None:
            widths[ch] = round(hmtx[glyph][0] * 1000 / upem, 1)
    coverage = {}
    for lang, chars in samples.items():
        covered = sum(1 for c in chars if ord(c) in cmap)
        share = covered / len(chars)
        if share >= MIN_COVERAGE:
            coverage[lang] = round(share, 4)
    return {
        "id": f"{file}#{index}" if index else file,
        "file": file, "index": index, "sha256": digest,
        "ps_name": _name(font, 6), "family": family, "style": style,
        "typo_family": typo_family, "typo_style": _name(font, 17, 2),
        # как назвать начертание в документе: семейство ID1 + флаги жирный/курсив (модель RIBBI Word и LibreOffice)
        "lo": {"family": family, "bold": bold, "italic": italic},
        "weight": os2.usWeightClass, "width": os2.usWidthClass, "italic": italic,
        "cls": _cls(typo_family or family, font), "fixed": bool(font["post"].isFixedPitch),
        "upem": upem,
        "metrics": {
            "hhea": [hhea.ascent, hhea.descent, hhea.lineGap],
            "typo": [os2.sTypoAscender, os2.sTypoDescender, os2.sTypoLineGap],
            "win": [os2.usWinAscent, os2.usWinDescent],
            "x_height": getattr(os2, "sxHeight", 0) or 0,
            "cap_height": getattr(os2, "sCapHeight", 0) or 0,
            "use_typo": bool(os2.fsSelection & (1 << 7)),
        },
        "coverage": coverage,
        "full": sorted(lang for lang, share in coverage.items() if share >= FULL_COVERAGE),
        "widths": widths,
    }


def scan(paths: BuildPaths) -> list[dict]:
    files = read_json(paths.fonts_index)
    samples_doc = read_json(paths.samples)["samples"]
    samples = {lang: language_chars(" ".join(s["paras"]), ws_of_language(lang)) for lang, s in samples_doc.items()}
    faces = []
    for entry in files:
        path = paths.fonts / entry["file"]
        fonts = TTCollection(str(path)).fonts if path.suffix.lower() == ".ttc" else [TTFont(str(path), lazy=True)]
        for index, font in enumerate(fonts):
            try:
                faces.append(_face(font, entry["file"], index, entry["sha256"], samples))
            except Exception as exc:  # noqa: BLE001 — битый файл не должен ронять сборку: он просто не попадёт в пакет
                LOG.warning("пропускаю %s#%d: %s", entry["file"], index, exc)
    paths.faces.write_text(json.dumps(faces, ensure_ascii=False))
    LOG.info("начертаний: %d", len(faces))
    return faces
