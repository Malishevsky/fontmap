"""Шаг 5 сборки: deb-пакет шрифтов и архив с install-fonts.sh для систем без apt."""

from __future__ import annotations

import logging
import shutil
import subprocess
import tarfile
from pathlib import Path

from . import __version__
from .fetch import MANIFEST
from .paths import BuildPaths, read_json

LOG = logging.getLogger("fontmap.build")

PACKAGE = "fontmap-fonts"
FONTS_DIR = "usr/share/fonts/truetype/fontmap"
SHARE_DIR = "usr/share/fontmap"
PACKAGING = Path(__file__).resolve().parents[2] / "packaging"


def _strict_conf(fonts_dir: str) -> str:
    """fontconfig, в котором видны только шрифты пакета — для LibreOffice превью и конвертации."""
    return f'''<?xml version="1.0"?>
<!DOCTYPE fontconfig SYSTEM "fonts.dtd">
<!-- LibreOffice с FONTCONFIG_FILE=/usr/share/fontmap/fonts.conf видит только шрифты fontmap:
     вёрстка совпадает с расчётом модуля fontmap и не зависит от других шрифтов в системе. -->
<fontconfig>
  <dir>{fonts_dir}</dir>
  <cachedir>/var/cache/fontmap</cachedir>
  <cachedir prefix="xdg">fontmap</cachedir>
</fontconfig>
'''


def _copyrights(paths: BuildPaths, dest: Path) -> None:
    """Лицензии шрифтов из исходных пакетов: OFL, Apache, Bitstream Vera — распространяются вместе со шрифтами."""
    dest.mkdir(parents=True, exist_ok=True)
    sources = read_json(paths.sources)
    for package in sources["packages"]:
        src = paths.cache / "unpack" / package["name"] / "usr" / "share" / "doc" / package["name"] / "copyright"
        if src.exists():
            shutil.copy2(src, dest / f"{package['name']}.copyright")
    for archive in sources.get("archives", []):  # у архива — файл лицензии внутри или её текст в sources.json
        target = dest / f"{archive['name']}.copyright"
        if "license_file" in archive:
            found = sorted((paths.cache / "unpack" / archive["name"]).rglob(archive["license_file"]))
            if not found:
                raise RuntimeError(f"в архиве {archive['name']} нет {archive['license_file']}")
            shutil.copy2(found[0], target)
        else:
            target.write_text(archive["license"] + "\n", encoding="utf-8")


def _stage(paths: BuildPaths, root: Path) -> None:
    fonts = root / FONTS_DIR
    fonts.mkdir(parents=True)
    for src in sorted(paths.fonts.iterdir()):
        if src.is_file():
            shutil.copy2(src, fonts / src.name)
    share = root / SHARE_DIR
    share.mkdir(parents=True)
    (share / "fonts.conf").write_text(_strict_conf("/" + FONTS_DIR))
    shutil.copy2(paths.fonts / MANIFEST, share / "fontmap-fonts.json")
    _copyrights(paths, root / "usr" / "share" / "doc" / PACKAGE)


def build_deb(paths: BuildPaths) -> Path:
    stage = paths.root / "build" / "deb"
    shutil.rmtree(stage, ignore_errors=True)
    _stage(paths, stage)
    debian = stage / "DEBIAN"
    debian.mkdir()
    size_kb = sum(f.stat().st_size for f in stage.rglob("*") if f.is_file()) // 1024
    manifest = read_json(paths.fonts / MANIFEST)
    (debian / "control").write_text(f"""Package: {PACKAGE}
Version: {__version__}
Architecture: all
Maintainer: fontmap <fontmap@localhost>
Depends: fontconfig
Installed-Size: {size_kb}
Section: fonts
Priority: optional
Description: шрифты fontmap ({manifest['files']} файлов, набор {manifest['fonts_sha']})
 Набор шрифтов, под который собраны данные модуля fontmap: Noto для всех письменностей,
 Liberation, Croscore, Carlito, Caladea, DejaVu. Ставит шрифты в /{FONTS_DIR}
 и строгий fontconfig в /{SHARE_DIR}/fonts.conf.
""")
    for script in ("postinst", "postrm"):
        target = debian / script
        shutil.copy2(PACKAGING / "deb" / script, target)
        target.chmod(0o755)
    paths.dist.mkdir(parents=True, exist_ok=True)
    out = paths.dist / f"{PACKAGE}_{__version__}_all.deb"
    subprocess.run(["dpkg-deb", "--root-owner-group", "-Zxz", "--build", str(stage), str(out)], check=True,
                   capture_output=True)
    return out


def build_tarball(paths: BuildPaths) -> Path:
    stage = paths.root / "build" / "tar" / f"{PACKAGE}-{__version__}"
    shutil.rmtree(stage.parent, ignore_errors=True)
    stage.mkdir(parents=True)
    shutil.copytree(paths.fonts, stage / "fonts")
    _copyrights(paths, stage / "licenses")
    shutil.copy2(PACKAGING / "install-fonts.sh", stage / "install-fonts.sh")
    (stage / "install-fonts.sh").chmod(0o755)
    paths.dist.mkdir(parents=True, exist_ok=True)
    out = paths.dist / f"{PACKAGE}-{__version__}.tar.gz"
    with tarfile.open(out, "w:gz") as tar:
        tar.add(stage, arcname=stage.name)
    return out


def package(paths: BuildPaths) -> list[Path]:
    outputs = [build_deb(paths), build_tarball(paths)]
    for out in outputs:
        LOG.info("%s: %.0f МБ", out, out.stat().st_size / 2**20)
    return outputs
