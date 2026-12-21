"""fontmap-build — сборка пакета: шрифты → разбор → рендер в LibreOffice → данные модуля → deb.

    fontmap-build all              # всё по порядку
    fontmap-build fetch            # скачать пакеты шрифтов (версии в src/fontmap_build/data/sources.json)
    fontmap-build scan             # разобрать файлы шрифтов
    fontmap-build render -j 4      # отрендерить образцы в LibreOffice (PDF кэшируются в build/render/pdf)
    fontmap-build assemble         # посчитать поправки, записать src/fontmap/data/pack.json
    fontmap-build package          # dist/: deb-пакет шрифтов и архив для install-fonts.sh
"""

from __future__ import annotations

import argparse
import logging
import shutil
import sys
import time
from pathlib import Path

from .paths import BuildPaths

LOG = logging.getLogger("fontmap.build")


def _root() -> Path:
    return Path(__file__).resolve().parents[2]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fontmap-build", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("step", choices=["all", "fetch", "scan", "render", "assemble", "package", "clean"])
    parser.add_argument("-j", "--jobs", type=int, default=4, help="сколько LibreOffice запускать параллельно")
    parser.add_argument("--only", help="рендерить только начертания, в id которых есть эта строка (отладка)")
    parser.add_argument("--fresh", action="store_true", help="рендерить заново, не используя готовые PDF")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    paths = BuildPaths(_root())
    started = time.time()

    from .render import lo_version

    steps = ["fetch", "scan", "render", "assemble", "package"] if args.step == "all" else [args.step]
    for step in steps:
        LOG.info("== %s", step)
        if step == "clean":
            shutil.rmtree(paths.root / "build", ignore_errors=True)
            shutil.rmtree(paths.dist, ignore_errors=True)
        elif step == "fetch":
            from .fetch import fetch
            fetch(paths)
        elif step == "scan":
            from .scan import scan
            scan(paths)
        elif step == "render":
            from .render import render
            if args.fresh:
                shutil.rmtree(paths.render / "pdf", ignore_errors=True)
            render(paths, workers=args.jobs, only=args.only)
        elif step == "assemble":
            from .assemble import assemble
            assemble(paths, lo_version())
        elif step == "package":
            from .package import package
            package(paths)
    LOG.info("готово за %.0f с", time.time() - started)
    return 0


if __name__ == "__main__":
    sys.exit(main())
