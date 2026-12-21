"""Шаг 1 сборки: скачать пакеты шрифтов с закреплёнными версиями и отобрать файлы."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import subprocess
import tarfile
import urllib.request
from pathlib import Path

from .paths import BuildPaths, read_json

LOG = logging.getLogger("fontmap.build")
MANIFEST = "fontmap-fonts.json"  # отпечаток набора шрифтов, кладётся рядом с ними
FONT_EXT = (".ttf", ".otf", ".ttc")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _download(name: str, version: str, debs: Path) -> Path:
    def matching() -> list[Path]:  # в имени файла эпоха версии записана как %3a
        return [d for d in sorted(debs.glob(f"{name}_*.deb")) if f"_{version}_" in d.name.replace("%3a", ":")]

    if matching():
        return matching()[0]
    LOG.info("скачиваю %s=%s", name, version)
    subprocess.run(["apt-get", "download", f"{name}={version}"], cwd=debs, check=True)
    found = matching()
    if not found:
        raise RuntimeError(f"после apt-get download нет {name}={version} в {debs}")
    return found[0]


def _download_archive(archive: dict, archives: Path) -> Path:
    """Архив шрифтов по url; sha256 сверяется и у скачанного, и у уже лежащего в кэше."""
    target = archives / archive["url"].rsplit("/", 1)[-1]
    if not target.exists():
        LOG.info("скачиваю %s", archive["url"])
        partial = target.with_name(target.name + ".part")
        with urllib.request.urlopen(archive["url"], timeout=300) as response, partial.open("wb") as out:
            shutil.copyfileobj(response, out)
        partial.rename(target)
    if sha256(target) != archive["sha256"]:
        target.unlink()
        raise RuntimeError(f"sha256 архива {target.name} не совпадает с sources.json")
    return target


def _unpack_archive(archive_file: Path, unpack: Path) -> None:
    if archive_file.suffix == ".deb":
        subprocess.run(["dpkg-deb", "-x", str(archive_file), str(unpack)], check=True)
        return
    with tarfile.open(archive_file) as tar:
        tar.extractall(unpack, filter="data")


def _wanted(file_name: str, package: dict, sources: dict) -> bool:
    if not file_name.lower().endswith(FONT_EXT):
        return False
    if any(re.search(p, file_name) for p in package.get("include", [])):
        return True
    if package.get("include"):
        return False
    if any(re.search(p, file_name) for p in sources.get("keep", [])):
        return True
    return not any(re.search(p, file_name) for p in sources.get("exclude", []))


def fetch(paths: BuildPaths) -> list[dict]:
    """Скачивает архивы и пакеты из sources.json, кладёт отобранные файлы в build/fonts, пишет build/fonts.json.

    Архивы идут первыми и важнее пакетов: файл пакета с именем, которое уже дал архив, не берётся.
    """
    sources = read_json(paths.sources)
    paths.debs.mkdir(parents=True, exist_ok=True)
    if paths.fonts.exists():
        shutil.rmtree(paths.fonts)
    paths.fonts.mkdir(parents=True)
    files: list[dict] = []
    seen: dict[str, tuple[str, bool]] = {}  # имя файла → sha256 и пришёл ли он из архива
    replaced = 0
    archives = paths.cache / "archives"
    archives.mkdir(parents=True, exist_ok=True)
    for package in [*sources.get("archives", []), *sources["packages"]]:
        unpack = paths.cache / "unpack" / package["name"]
        if unpack.exists():
            shutil.rmtree(unpack)
        unpack.mkdir(parents=True)
        if "url" in package:
            _unpack_archive(_download_archive(package, archives), unpack)
        else:
            deb = _download(package["name"], package["version"], paths.debs)
            subprocess.run(["dpkg-deb", "-x", str(deb), str(unpack)], check=True)
        for src in sorted(unpack.rglob("*")):
            if not src.is_file() or src.is_symlink() or not _wanted(src.name, package, sources):
                continue
            digest = sha256(src)
            if src.name in seen:
                known, from_archive = seen[src.name]
                if known != digest and not from_archive:
                    raise RuntimeError(f"два разных файла с именем {src.name}")
                replaced += known != digest
                continue
            seen[src.name] = (digest, "url" in package)
            shutil.copy2(src, paths.fonts / src.name)
            files.append({"file": src.name, "sha256": digest, "size": src.stat().st_size,
                          "package": package["name"], "version": package["version"]})
    paths.fonts_index.write_text(json.dumps(files, ensure_ascii=False, indent=1))
    # паспорт набора шрифтов: модуль при загрузке сверяет его с данными, под которые собран
    fonts_sha = hashlib.sha256("".join(f"{f['file']}:{f['sha256']}\n" for f in sorted(files, key=lambda f: f["file"]))
                               .encode()).hexdigest()[:16]
    (paths.fonts / MANIFEST).write_text(json.dumps(
        {"fonts_sha": fonts_sha, "distro": sources["distro"], "files": len(files)}, indent=1))
    total = sum(f["size"] for f in files) / 2**20
    LOG.info("шрифтов: %d файлов, %.0f МБ; файлов пакетов, заменённых файлами архивов: %d", len(files), total, replaced)
    return files
