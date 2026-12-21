"""fontmap — консольная команда для проверки и ручных запросов.

    fontmap info                                       # версия данных, папка шрифтов, сколько надёжных
    fontmap check [--deep]                             # окружение: файлы, хэши, что находит fontconfig
    fontmap resolve "SakkalMajalla-Bold" --lang ar     # чем заменить шрифт оригинала
    fontmap fit "Перевод" --font Arial --lang ru --size 10 --width 120 [--lines 2 | --height 30]
    fontmap pdf manual.pdf --lang ru                   # замены для всех шрифтов PDF (нужен --extra pdf)
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from fontmap import FontMap, FontSet
from fontmap.pdf import profiles_from_pdf

DEV_FONTS = Path(__file__).resolve().parents[2] / "build" / "fonts"  # шрифты после fontmap-build fetch


def _fonts_line(fonts: FontSet) -> str:
    parts = [f"{slot}: {face}" for slot, face in fonts.slots().items() if face is not None]
    return "; ".join(parts)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fontmap", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    default_fonts = os.environ.get("FONTMAP_FONTS") or (str(DEV_FONTS) if DEV_FONTS.is_dir() else None)
    parser.add_argument("--fonts", default=default_fonts,
                        help="папка шрифтов (по умолчанию FONTMAP_FONTS, build/fonts репозитория или системные папки)")
    parser.add_argument("--prefer", choices=["narrower", "nearest"], default="narrower",
                        help="замена при равной близости: чуть уже оригинала (по умолчанию) или просто ближайшая")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("info")
    check = sub.add_parser("check")
    check.add_argument("--deep", action="store_true", help="сверить sha256 каждого файла")
    res = sub.add_parser("resolve")
    res.add_argument("name")
    res.add_argument("--lang", default="en")
    res.add_argument("--text")
    fit = sub.add_parser("fit")
    fit.add_argument("text")
    fit.add_argument("--font", required=True, help="шрифт оригинала (имя из PDF)")
    fit.add_argument("--lang", default="en")
    fit.add_argument("--size", type=float, required=True)
    fit.add_argument("--width", type=float, required=True)
    fit.add_argument("--height", type=float)
    fit.add_argument("--lines", type=int)
    pdf = sub.add_parser("pdf")
    pdf.add_argument("path")
    pdf.add_argument("--lang", default="en")
    args = parser.parse_args(argv)

    fm = FontMap.load(fonts=args.fonts, prefer=args.prefer)
    if args.cmd == "info":
        ok = sum(1 for face in fm.faces for stats in face.scripts.values() if stats.trusted)
        measured = sum(len(f.scripts) for f in fm.faces)
        print(json.dumps({"version": fm.version, "fonts": args.fonts or "системные папки", "faces": len(fm.faces),
                          "missing": len(fm.problems),
                          "measured": measured, "ok": ok, "env": fm.pack.get("env")}, ensure_ascii=False, indent=1))
    elif args.cmd == "check":
        problems = fm.check(deep=args.deep)
        for p in problems:
            print(p)
        print("всё в порядке" if not problems else f"проблем: {len(problems)}")
        return 1 if problems else 0
    elif args.cmd == "resolve":
        fonts = fm.resolve(args.name, lang=args.lang, text=args.text)
        print(_fonts_line(fonts))
        for slot, why in fonts.reasons.items():
            print(f"  {slot}: {why}")
        print("  docx:", fonts.docx())
    elif args.cmd == "fit":
        fonts = fm.resolve(args.font, lang=args.lang, text=args.text)
        result = fm.fit(args.text, fonts, args.size, args.width, lang=args.lang, height=args.height,
                        max_lines=args.lines)
        print(f"влезает: {'да' if result.fits else 'нет'}; кегль {result.size}; "
              f"разрядка {result.tracking:+.3f} кегля ({result.spacing_pt:+.2f} пт); шаги: {result.steps or '—'}")
        print("шрифты:", _fonts_line(result.fonts))
        for text in result.layout.texts():
            print("  |", text)
        if result.layout.borderline:
            print("  внимание: перенос на грани, LibreOffice может разложить иначе")
    elif args.cmd == "pdf":
        for name, profile in profiles_from_pdf(args.path).items():
            fonts = fm.resolve(profile=profile, lang=args.lang)
            print(f"{name}: {_fonts_line(fonts)}  [{', '.join(fonts.reasons.values())}]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
