"""Профили шрифтов прямо из PDF (pdfminer.six).

    for name, profile in profiles_from_pdf("manual.pdf").items():
        print(name, fm.resolve(profile=profile, lang="ru"))
"""

from __future__ import annotations

import logging
from pathlib import Path

from pdfminer.pdfdocument import PDFDocument
from pdfminer.pdfinterp import PDFResourceManager
from pdfminer.pdfpage import PDFPage
from pdfminer.pdfparser import PDFParser
from pdfminer.pdftypes import resolve1

from .profile import Profile

LOG = logging.getLogger(__name__)


def _descriptor_value(desc: dict, key: str) -> float | None:
    value = desc.get(key)
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError) as exc:
        LOG.debug("поле %s шрифта не число: %r (%s)", key, value, exc)
        return None


def profiles_from_pdf(path: str | Path, max_pages: int | None = None) -> dict[str, Profile]:
    """Все шрифты PDF: имя → Profile с ширинами из /Widths (/W) и полями /FontDescriptor."""
    manager = PDFResourceManager(caching=True)
    out: dict[str, Profile] = {}
    with open(path, "rb") as stream:
        doc = PDFDocument(PDFParser(stream))
        for page_no, page in enumerate(PDFPage.create_pages(doc)):
            if max_pages is not None and page_no >= max_pages:
                break
            fonts = resolve1((page.resources or {}).get("Font")) or {}
            for ref in fonts.values():
                spec = resolve1(ref)
                objid = getattr(ref, "objid", None)
                try:
                    font = manager.get_font(objid, spec)
                except Exception as exc:  # noqa: BLE001 — битый шрифт в PDF не должен ронять разбор всего файла
                    LOG.debug("шрифт %s не разобран: %s", objid, exc)
                    continue
                name = (getattr(font, "basefont", None) or getattr(font, "fontname", "") or "").strip()
                if not name or name in out:
                    continue
                widths: dict[str, float] = {}
                for cid, width in (getattr(font, "widths", None) or {}).items():
                    try:
                        char = font.to_unichr(cid)
                    except Exception as exc:  # noqa: BLE001 — у знака нет юникода: его ширина не нужна
                        LOG.debug("знак %s шрифта %s без юникода: %s", cid, objid, exc)
                        continue
                    if char and len(char) == 1 and width:
                        widths.setdefault(char, float(width))
                desc = getattr(font, "descriptor", None) or {}
                out[name] = Profile.from_descriptor(
                    name, widths, flags=int(_descriptor_value(desc, "Flags") or 0),
                    stem_v=_descriptor_value(desc, "StemV"), font_weight=_descriptor_value(desc, "FontWeight"),
                    italic_angle=_descriptor_value(desc, "ItalicAngle") or 0.0,
                    x_height=_descriptor_value(desc, "XHeight"), cap_height=_descriptor_value(desc, "CapHeight"))
    return out
