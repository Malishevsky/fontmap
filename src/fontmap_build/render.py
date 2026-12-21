"""Шаг 3 сборки: отрендерить образцы каждым начертанием в LibreOffice и снять замеры с PDF.

На каждую пару (начертание, письменность) — один документ:
  * пробы: короткие фразы, каждая на своей широкой странице, — по ним считается ширина в LibreOffice;
  * абзацы: каждый на своей странице с колонкой фиксированной ширины — число строк и шаг строк.
LibreOffice видит только шрифты пакета (свой fontconfig), поэтому любой знак другим шрифтом
в PDF — это подстановка, а не случайный системный шрифт.
"""

from __future__ import annotations

import gzip
import json
import logging
import os
import shutil
import subprocess
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from xml.sax.saxutils import escape

import pdfplumber

from fontmap.data import languages
from fontmap.linebreak import break_points
from fontmap.scripts import CJK_WS, char_ws, slot_of, ws_of_language

from .paths import BuildPaths, read_json

LOG = logging.getLogger("fontmap.build")

WESTERN_FONT = "Liberation Sans"  # западный шрифт образцов других письменностей: куда LibreOffice кладёт нейтральные знаки
WESTERN_PS = "LiberationSans"
SIZE = 12.0  # кегль образцов, пт
COLUMN = 256.0  # ширина колонки абзацев, пт (ровно 5120 twip)
# Проверка на других кеглях и ширинах: (кегль, колонка) и сколько абзацев на каждый вариант.
# Поправки считаются по основному варианту, а эти абзацы показывают, переносится ли модель на другие размеры.
MIN_PARA_CHARS = 40  # абзац короче — не абзац для проверки переносов
COUNTRY_LEN, SCRIPT_LEN = 2, 4  # части локали ICU: страна (RU) и письменность (Hant)
VARIANTS = ((9.0, 180.0), (10.5, 400.0))
VARIANT_PARAS = 4
MARGIN = 28.0
PROBE_PAGE = 1400.0  # ширина страницы проб: фраза гарантированно в одну строку
PAGE_HEIGHT = 1600.0
MAX_LANGS = 8
PARAS = 16  # абзацев на пару (начертание, письменность)
PARA_CHARS = 420
PROBE_CHARS = 60
PROBES = 10  # проб на пару (начертание, письменность)


@dataclass
class Job:
    face: dict
    ws: str
    probes: list[tuple[str, str]] = field(default_factory=list)  # (язык, текст)
    paras: list[tuple[str, str, float, float]] = field(default_factory=list)  # (язык, текст, кегль, колонка)

    @property
    def name(self) -> str:
        # номер начертания в коллекции TTC входит в имя: иначе все начертания файла пишутся в один документ
        return f"{self.face['id'].replace('.', '_').replace('#', '_')}__{self.ws}"


def _only_ws(text: str, ws: str) -> str:
    """Убирает знаки чужих письменностей: латинские вставки в арабском тексте рендерил бы другой шрифт."""
    cjk = ws if ws in CJK_WS else "Hans"
    kept = "".join(c for c in text if char_ws(c, cjk) in (ws, None))
    return " ".join(kept.split())


def _cut(text: str, lang: str, limit: int) -> str:
    """Обрезает текст по последней точке переноса не дальше limit знаков."""
    if len(text) <= limit:
        return text
    best = 0
    for pos, _ in break_points(text, lang):
        if pos > limit:
            break
        best = pos
    return text[: best or limit].rstrip()


def _chunks(text: str, lang: str, limit: int) -> list[str]:
    """Режет текст на куски не длиннее limit знаков по точкам переноса — пробы ширины."""
    out, start, last = [], 0, 0
    for pos, _ in break_points(text, lang):
        if pos - start > limit and last > start:
            out.append(text[start:last].strip())
            start = last
        last = pos
    return [c for c in out if len(c) >= limit // 3]


def plan(faces: list[dict], samples: dict) -> list[Job]:
    by_ws: dict[str, list[str]] = {}
    for lang in languages():
        by_ws.setdefault(ws_of_language(lang), []).append(lang)
    jobs = []
    for face in faces:
        for ws in sorted({ws_of_language(lang) for lang in face["full"]}):
            langs = [lang for lang in by_ws[ws] if lang in face["full"]][:MAX_LANGS]
            job = Job(face, ws)
            per_lang = max(1, PARAS // len(langs))
            probes_per_lang = max(1, -(-PROBES // len(langs)))
            spare: list[tuple[str, str]] = []
            limit = PROBE_CHARS // 2 if ws in CJK_WS else PROBE_CHARS
            for lang in langs:
                paras = [_only_ws(p, ws) for p in samples[lang]["paras"]]
                paras = [p for p in paras if len(p) >= MIN_PARA_CHARS]
                for p in paras[:per_lang]:
                    job.paras.append((lang, _cut(p, lang, PARA_CHARS), SIZE, COLUMN))
                spare.extend((lang, p) for p in paras[per_lang:] or paras)
                job.probes += [(lang, chunk) for chunk in _chunks(" ".join(paras), lang, limit)][:probes_per_lang]
            for k, (size, column) in enumerate(VARIANTS):
                for lang, p in spare[k * VARIANT_PARAS:(k + 1) * VARIANT_PARAS] or spare[:VARIANT_PARAS]:
                    job.paras.append((lang, _cut(p, lang, PARA_CHARS), size, column))
            jobs.append(job)
    return jobs


def _lang_attrs(lang: str, slot: str) -> str:
    code = languages()[lang]["icu"].replace("_", "-").split("-")
    language = code[0]
    country = code[1] if len(code) > 1 and len(code[1]) == COUNTRY_LEN else None
    script = code[1] if len(code) > 1 and len(code[1]) == SCRIPT_LEN else None
    suffix = {"western": "", "asian": "-asian", "complex": "-complex"}[slot]
    prefix = "fo:" if slot == "western" else "style:"
    attrs = f'{prefix}language{suffix}="{language}"'
    if country:
        attrs += f' {prefix}country{suffix}="{country}"'
    if script:
        attrs += f' {prefix}script{suffix}="{script}"'
        if language == "zh":
            attrs += f' {prefix}country{suffix}="{"CN" if script == "Hans" else "TW"}"'
    return attrs


def fodt(job: Job) -> str:
    """Плоский ODT: пробы и абзацы, каждый на своей странице, шрифт — проверяемое начертание."""
    face = job.face
    slot = slot_of(job.ws)
    lo = face["lo"]
    weight = "bold" if lo["bold"] else "normal"
    style = "italic" if lo["italic"] else "normal"
    def font_attrs(size: float) -> str:
        if slot == "western":
            return f'style:font-name="F" fo:font-size="{size}pt" fo:font-weight="{weight}" fo:font-style="{style}"'
        return (f'style:font-name="W" fo:font-size="{size}pt" fo:font-weight="{weight}" fo:font-style="{style}" '
                f'style:font-name-{slot}="F" style:font-size-{slot}="{size}pt" '
                f'style:font-weight-{slot}="{weight}" style:font-style-{slot}="{style}"')

    para_styles = []
    body = []
    columns = sorted({column for *_, column in job.paras} | {COLUMN})
    items = [("P", lang, text, SIZE, "Probe") for lang, text in job.probes]
    items += [("Q", lang, text, size, f"Column{int(column)}") for lang, text, size, column in job.paras]
    for i, (kind, lang, text, size, master) in enumerate(items):
        name = f"{kind}{i}"
        para_styles.append(
            f'<style:style style:name="{name}" style:family="paragraph" style:master-page-name="{master}">'
            f'<style:paragraph-properties fo:margin-top="0pt" fo:margin-bottom="0pt" fo:margin-left="0pt" '
            f'fo:margin-right="0pt" fo:text-indent="0pt" fo:text-align="start" fo:line-height="100%" '
            f'fo:orphans="0" fo:widows="0" fo:break-before="page" '
            f'style:writing-mode="{"rl-tb" if languages()[lang]["rtl"] else "lr-tb"}"/>'
            f'<style:text-properties {font_attrs(size)} {_lang_attrs(lang, slot)} fo:hyphenate="false"/>'
            f'</style:style>')
        body.append(f'<text:p text:style-name="{name}">{escape(text)}</text:p>')
    layouts = "".join(
        f'<style:page-layout style:name="L{int(c)}"><style:page-layout-properties fo:page-width="{c + 2 * MARGIN}pt" '
        f'fo:page-height="{PAGE_HEIGHT}pt" fo:margin-top="{MARGIN}pt" fo:margin-bottom="{MARGIN}pt" '
        f'fo:margin-left="{MARGIN}pt" fo:margin-right="{MARGIN}pt"/></style:page-layout>' for c in columns)
    masters = "".join(f'<style:master-page style:name="Column{int(c)}" style:page-layout-name="L{int(c)}"/>' for c in columns)
    family = escape(lo["family"])
    return f'''<?xml version="1.0" encoding="UTF-8"?>
<office:document xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"
 xmlns:style="urn:oasis:names:tc:opendocument:xmlns:style:1.0"
 xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0"
 xmlns:fo="urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0"
 xmlns:svg="urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0"
 office:version="1.3" office:mimetype="application/vnd.oasis.opendocument.text">
<office:font-face-decls><style:font-face style:name="F" svg:font-family="&apos;{family}&apos;"/><style:font-face style:name="W" svg:font-family="&apos;{WESTERN_FONT}&apos;"/></office:font-face-decls>
<office:automatic-styles>
<style:page-layout style:name="LP"><style:page-layout-properties fo:page-width="{PROBE_PAGE}pt" fo:page-height="{PAGE_HEIGHT}pt" fo:margin-top="{MARGIN}pt" fo:margin-bottom="{MARGIN}pt" fo:margin-left="{MARGIN}pt" fo:margin-right="{MARGIN}pt"/></style:page-layout>
{layouts}
{"".join(para_styles)}
</office:automatic-styles>
<office:master-styles><style:master-page style:name="Probe" style:page-layout-name="LP"/>{masters}</office:master-styles>
<office:body><office:text>{"".join(body)}</office:text></office:body>
</office:document>
'''


def fontconfig(paths: BuildPaths) -> Path:
    """fontconfig, в котором LibreOffice видит только шрифты пакета."""
    conf_dir = paths.render / "fontconfig"
    conf_dir.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(conf_dir / "cache", ignore_errors=True)
    conf = conf_dir / "fonts.conf"
    conf.write_text(f'''<?xml version="1.0"?>
<!DOCTYPE fontconfig SYSTEM "fonts.dtd">
<fontconfig>
  <dir>{paths.fonts.resolve()}</dir>
  <cachedir>{(conf_dir / "cache").resolve()}</cachedir>
</fontconfig>
''')
    # кэш строится заранее одним процессом, чтобы параллельные LibreOffice не строили его одновременно
    subprocess.run(["fc-cache", "-f"], env=dict(os.environ, FONTCONFIG_FILE=str(conf)), check=True)
    return conf


def soffice() -> str:
    path = shutil.which("soffice") or shutil.which("libreoffice")
    if not path:
        raise RuntimeError("нет LibreOffice (soffice): сборщику нужен тот же LibreOffice, что строит превью")
    return path


def lo_version() -> str:
    out = subprocess.run([soffice(), "--version"], check=False, capture_output=True, text=True, timeout=120).stdout.strip()
    return out.splitlines()[0] if out else "?"


def _convert(files: list[Path], out_dir: Path, conf: Path, timeout: int) -> None:
    with tempfile.TemporaryDirectory(prefix="fontmap-lo-") as profile:
        env = dict(os.environ, FONTCONFIG_FILE=str(conf), SAL_USE_VCLPLUGIN="svp")
        cmd = [soffice(), f"-env:UserInstallation=file://{profile}", "--headless", "--norestore",
               "--convert-to", "pdf:writer_pdf_Export", "--outdir", str(out_dir), *map(str, files)]
        subprocess.run(cmd, env=env, check=False, capture_output=True, timeout=timeout)


def _lines(chars: list[dict], size: float) -> list[dict]:
    """Строки страницы: знаки, сгруппированные по высоте."""
    rows: list[list[dict]] = []
    for ch in sorted(chars, key=lambda c: c["top"]):
        if rows and ch["top"] - rows[-1][0]["top"] < 0.5 * size:
            rows[-1].append(ch)
        else:
            rows.append([ch])
    # верх строки — медиана: огласовки и надстрочные знаки сдвинуты по вертикали
    return [{"top": round(sorted(c["top"] for c in row)[len(row) // 2], 3), "x0": round(min(c["x0"] for c in row), 3),
             "x1": round(max(c["x1"] for c in row), 3), "n": len(row)} for row in rows]


def _base_font(name: str) -> str:
    return name.split("+", 1)[-1]


def measure_pdf(job: Job, pdf: Path) -> dict:
    record = {"face": job.face["id"], "ws": job.ws, "probes": [], "paras": []}
    with pdfplumber.open(pdf) as doc:
        pages = list(doc.pages)
        items = [("probes", lang, text, SIZE, None) for lang, text in job.probes]
        items += [("paras", lang, text, size, column) for lang, text, size, column in job.paras]
        record["pages"] = len(pages)
        if len(pages) != len(items):
            record["error"] = f"страниц {len(pages)}, ожидалось {len(items)}"
            return record
        for page, (kind, lang, text, size, column) in zip(pages, items):
            chars = [c for c in page.chars if c["text"].strip()]
            fonts = Counter(_base_font(c["fontname"]) for c in chars)
            entry = {"lang": lang, "text": text, "fonts": dict(fonts)}
            if kind == "paras":
                entry.update(size=size, column=column)
            if chars:
                lines = _lines(chars, size)
                if kind == "probes":
                    entry["width"] = round(max(c["x1"] for c in chars) - min(c["x0"] for c in chars), 3)
                    entry["lines"] = len(lines)
                else:
                    entry["lines"] = lines
            record[kind].append(entry)
    return record


def render(paths: BuildPaths, workers: int = 4, only: str | None = None, timeout: int = 3600) -> list[dict]:
    faces = read_json(paths.faces)
    if only:
        faces = [f for f in faces if only in f["id"]]
    samples = read_json(paths.samples)["samples"]
    jobs = plan(faces, samples)
    docs = paths.render / "docs"
    pdfs = paths.render / "pdf"
    for d in (docs, pdfs):
        d.mkdir(parents=True, exist_ok=True)
    conf = fontconfig(paths)
    todo = []
    for job in jobs:
        src = docs / f"{job.name}.fodt"
        src.write_text(fodt(job), encoding="utf-8")
        if not (pdfs / f"{job.name}.pdf").exists():
            todo.append(src)
    LOG.info("документов: %d, рендерить: %d, LibreOffice: %s", len(jobs), len(todo), lo_version())
    chunks = [todo[i::workers] for i in range(workers)]
    with ThreadPoolExecutor(workers) as pool:
        list(pool.map(lambda chunk: chunk and _convert(chunk, pdfs, conf, timeout), chunks))
    records = []
    for job in jobs:
        pdf = pdfs / f"{job.name}.pdf"
        if not pdf.exists():
            records.append({"face": job.face["id"], "ws": job.ws, "error": "LibreOffice не создал PDF"})
            continue
        records.append(measure_pdf(job, pdf))
    with gzip.open(paths.raw, "wt", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    LOG.info("замеров: %d, с ошибкой: %d", len(records), sum(1 for r in records if "error" in r))
    return records
