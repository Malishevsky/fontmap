"""Шаг 4 сборки: из замеров LibreOffice посчитать поправки и собрать данные модуля (pack.json)."""

from __future__ import annotations

import gzip
import itertools
import json
import logging
import statistics
from collections import Counter
from datetime import UTC, datetime

from fontmap.api import STATS_FIELDS, face_from_record, glyph_fallback_family
from fontmap.layout import Measurer, layout
from fontmap.model import Face, FontSet, WsStats
from fontmap.profile import name_key
from fontmap.scripts import ASIAN, COMPLEX, WESTERN, slot_of
from fontmap.shaping import Shaper

from . import __version__
from .fetch import MANIFEST
from .paths import BuildPaths, read_json
from .render import COLUMN, SIZE, WESTERN_PS

LOG = logging.getLogger("fontmap.build")

# Пороги надёжности начертания на письменности.
MAX_FALLBACK = 0.03  # доля знаков, взятых LibreOffice из другого шрифта
MAX_SPREAD = 0.01  # разброс поправки ширины по пробам
MIN_AGREE = 0.75  # доля абзацев, где прогноз числа строк совпал с LibreOffice
MIN_SAMPLES = 3
WEAK_SHARE = 0.002  # доля знаков в западном шрифте, с которой письменность считается «нейтральные — в западный»

PACK_KEYS = {field: key for key, field in STATS_FIELDS.items()}


def _read_raw(paths: BuildPaths) -> list[dict]:
    with gzip.open(paths.raw, "rt", encoding="utf-8") as fh:
        return [json.loads(line) for line in fh]


def _main_font(rec: dict) -> tuple[str | None, Counter]:
    fonts: Counter = Counter()
    for item in rec.get("probes", []) + rec.get("paras", []):
        fonts.update(item.get("fonts", {}))
    main = fonts.most_common(1)[0][0] if fonts else None
    return main, fonts


def _is_western(rec: dict, font: str) -> bool:
    """Знак нарисован западным шрифтом образца (а не подставлен): только у азиатских и сложных письменностей."""
    return slot_of(rec["ws"]) != WESTERN and name_key(font).startswith(name_key(WESTERN_PS))


def glyph_fallback(records: list[dict], faces: dict[str, dict]) -> str | None:
    """Каким шрифтом LibreOffice рисует знаки, которых нет в шрифте: самый частый «чужой» шрифт
    в образцах, где само начертание LibreOffice нашёл по имени."""
    others: Counter = Counter()
    for rec in records:
        own = name_key(faces[rec["face"]]["ps_name"])
        main, fonts = _main_font(rec)
        if main is None or name_key(main) != own:
            continue
        for name, n in fonts.items():
            if name_key(name) != own and not _is_western(rec, name):
                others[name] += n
    if not others:
        return None
    ps = name_key(others.most_common(1)[0][0])
    return next((fid for fid, f in faces.items() if name_key(f["ps_name"]) == ps), None)


def _pitch(rec: dict, size: float = SIZE) -> float | None:
    """Шаг строк в долях кегля по абзацам этого кегля."""
    steps = []
    for para in rec.get("paras", []):
        if para.get("size", SIZE) != size:
            continue
        tops = [line["top"] for line in para.get("lines", [])]
        steps += [b - a for a, b in itertools.pairwise(tops)]
    return statistics.median(steps) / size if steps else None


def weak_western(records: list[dict], faces: dict[str, dict]) -> list[str]:
    """Письменности, в тексте которых LibreOffice рисует нейтральные знаки западным шрифтом."""
    shares: dict[str, list[float]] = {}
    for rec in records:
        main, fonts = _main_font(rec)
        if "error" in rec or slot_of(rec["ws"]) == WESTERN or main is None:
            continue
        if name_key(main) != name_key(faces[rec["face"]]["ps_name"]):
            continue
        total = sum(fonts.values()) or 1
        shares.setdefault(rec["ws"], []).append(sum(n for f, n in fonts.items() if _is_western(rec, f)) / total)
    return sorted(ws for ws, values in shares.items() if statistics.median(values) > WEAK_SHARE)


def stats_for(rec: dict, face_rec: dict, shaper: Shaper, fallback_face: tuple[Face, ...], western_faces: dict,
              weak: frozenset[str]) -> tuple[WsStats, dict]:
    """Замер одной пары (начертание, письменность) → WsStats и подробности для отчёта."""
    detail: dict = {"face": rec["face"], "ws": rec["ws"]}
    if "error" in rec:
        detail["error"] = rec["error"]
        return WsStats(trusted=False), detail
    main, fonts = _main_font(rec)
    total = sum(fonts.values()) or 1
    # в PDF у части файлов (старые Noto) к PostScript-имени дописано "-Regular": это то же начертание
    own = name_key(face_rec["ps_name"])
    addressed = main is not None and name_key(main) in {own, own + "regular"}
    western_n = sum(n for f, n in fonts.items() if _is_western(rec, f) and f != main)
    fallback_share = 1 - (fonts.get(main, 0) + western_n) / total if addressed else 1.0
    face = face_from_record(face_rec)
    ratios = []
    for probe in rec.get("probes", []):
        own_only = set(probe.get("fonts", {})) == {main}  # пробы с нейтральными знаками в западном шрифте не берём
        if not own_only or probe.get("lines") != 1 or not probe.get("width"):
            continue
        em, _ = shaper.em_width(face, probe["text"], probe["lang"])
        if em > 0:
            ratios.append(probe["width"] / (em * SIZE))
    k = statistics.median(ratios) if ratios else 1.0
    spread = (max(ratios) - min(ratios)) / 2 if len(ratios) > 1 else 0.0
    pitch = _pitch(rec) or 1.2
    face = face_from_record({**face_rec, "scripts": {rec["ws"]: {"k": k, "pitch": pitch}}})
    slot = slot_of(rec["ws"])
    if slot == WESTERN:
        fonts_used = FontSet(western=face)
    else:
        western = western_faces[face_rec["lo"]["bold"]]
        fonts_used = FontSet(western=western, asian=face if slot == ASIAN else None,
                             complex=face if slot == COMPLEX else None)
    agree_n = 0
    diffs = []
    variant_diffs = []  # абзацы других кеглей и ширин: проверка, что модель переносится на них
    pitch_err = []
    for para in rec.get("paras", []):
        lo_lines = len(para.get("lines", []))
        size, column = para.get("size", SIZE), para.get("column", COLUMN)
        measurer = Measurer(shaper, fonts_used, size, para["lang"], 0.0, fallback_face, weak)
        ours = layout(measurer, para["text"], column)
        if size == SIZE and column == COLUMN:
            agree_n += ours.count == lo_lines
            diffs.append(ours.count - lo_lines)
        else:
            variant_diffs.append(ours.count - lo_lines)
            tops = [line["top"] for line in para.get("lines", [])]
            if len(tops) > 1:
                pitch_err.append(statistics.median(b - a for a, b in itertools.pairwise(tops)) - pitch * size)
    agree = agree_n / len(diffs) if diffs else 0.0
    ok = (addressed and fallback_share <= MAX_FALLBACK and spread <= MAX_SPREAD and agree >= MIN_AGREE
          and len(ratios) >= MIN_SAMPLES)
    detail.update({"main_font": main, "addressed": addressed, "fallback": round(fallback_share, 4),
                   "k": round(k, 5), "spread": round(spread, 5), "probes": len(ratios), "pitch": round(pitch, 4),
                   "agree": round(agree, 3), "line_diffs": diffs, "variant_diffs": variant_diffs,
                   "pitch_err": [round(x, 3) for x in pitch_err], "ok": ok})
    stats = WsStats(scale=round(k, 5), spread=round(spread, 5), pitch=round(pitch, 4), agree=round(agree, 3),
                    fallback=fallback_share > 0, trusted=ok, samples=len(ratios))
    return stats, detail


def _fallback_table(prefs: dict, faces: list[dict]) -> dict:
    ok_groups: dict[str, Counter] = {}
    for face in faces:
        for ws, stats in face["scripts"].items():
            if stats["ok"]:
                ok_groups.setdefault(ws, Counter())[(face["group"], face["cls"])] += 1
    table = {}
    for ws, groups in ok_groups.items():
        want = prefs.get(ws, {})
        table[ws] = {}
        for cls in ("sans", "serif", "mono"):
            ordered = [g for g in want.get(cls, []) if any(grp == g for grp, _ in groups)]
            rest = [g for (g, c), _ in groups.most_common() if c == cls and g not in ordered]
            if ordered or rest:
                table[ws][cls] = ordered + rest
    return table


def assemble(paths: BuildPaths, lo_version: str = "?") -> dict:
    face_recs = {f["id"]: f for f in read_json(paths.faces)}
    records = _read_raw(paths)
    files = read_json(paths.fonts_index)
    manifest = read_json(paths.fonts / MANIFEST)
    shaper = Shaper({path.name: path for path in paths.fonts.iterdir() if path.is_file()})
    fallback_id = glyph_fallback(records, face_recs)
    fallback_face = glyph_fallback_family([face_from_record(f) for f in face_recs.values()], fallback_id)
    weak = weak_western(records, face_recs)
    western_faces = {bold: face_from_record(face_recs[f"LiberationSans-{'Bold' if bold else 'Regular'}.ttf"])
                     for bold in (False, True)}
    details = []
    scripts: dict[str, dict] = {}
    for rec in records:
        stats, detail = stats_for(rec, face_recs[rec["face"]], shaper, fallback_face, western_faces, frozenset(weak))
        # в pack.json поля замера лежат под короткими ключами ("k", "ok") — см. STATS_FIELDS
        record = {PACK_KEYS.get(key, key): value for key, value in stats.__dict__.items()}
        scripts.setdefault(rec["face"], {})[rec["ws"]] = record
        details.append(detail)
    faces = []
    for fid, f in face_recs.items():
        faces.append({
            "id": fid, "file": f["file"], "index": f["index"], "ps_name": f["ps_name"],
            "family": f["lo"]["family"], "bold": f["lo"]["bold"], "italic": f["lo"]["italic"],
            "group": f["typo_family"] or f["lo"]["family"], "weight": f["weight"], "width": f["width"],
            "cls": f["cls"], "upem": f["upem"], "full": f["full"], "widths": f["widths"],
            "scripts": scripts.get(fid, {}),
        })
    pack = {
        "version": __version__,
        "env": {"built": datetime.now(UTC).isoformat(timespec="seconds"), "libreoffice": lo_version,
                "fonts_sha": manifest["fonts_sha"], "sources": read_json(paths.sources)["distro"],
                "size": SIZE, "column": COLUMN},
        "thresholds": {"fallback": MAX_FALLBACK, "spread": MAX_SPREAD, "agree": MIN_AGREE, "samples": MIN_SAMPLES},
        "glyph_fallback": fallback_id,
        "weak_western": weak,
        "fallback": _fallback_table(read_json(paths.fallback_prefs), faces),
        # пакет и версия — чтобы по логу было видно, какой пакет шрифтов поставить
        "files": [{key: f[key] for key in ("file", "sha256", "size", "package", "version")} for f in files],
        "faces": faces,
    }
    paths.pack.write_text(json.dumps(pack, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    report = paths.root / "build" / "report.json"
    report.write_text(json.dumps(details, ensure_ascii=False, indent=1), encoding="utf-8")
    ok = sum(1 for d in details if d.get("ok"))
    LOG.info("пар начертание×письменность: %d, надёжных: %d; запасной шрифт для недостающих знаков: %s; "
             "нейтральные знаки западным шрифтом: %s", len(details), ok, fallback_id, ", ".join(weak) or "нигде")
    return pack
