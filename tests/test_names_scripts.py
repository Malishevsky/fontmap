"""Разбор имён шрифтов из PDF и письменностей текста — без шрифтов и собранных данных."""

import pytest

from fontmap import parse_name, runs, scripts_of, slot_of, ws_of_language
from fontmap.data import known, languages
from fontmap.linebreak import break_points


@pytest.mark.parametrize("raw, family, weight, italic, width", [
    ("ABCDEF+TimesNewRomanPS-BoldItalicMT", "TimesNewRoman", 700, True, None),
    ("Arial-BoldMT", "Arial", 700, False, None),
    ("ArialMT", "Arial", None, False, None),
    ("ArialNarrow-Bold", "ArialNarrow", 700, False, 3),
    ("Calibri,Bold", "Calibri", 700, False, None),
    ("CalibriBoldItalic", "Calibri", 700, True, None),
    ("MinionPro-BoldIt", "MinionPro", 700, True, None),
    ("Myriad Pro Light", "Myriad Pro", 300, False, None),
    ("Helvetica-Oblique", "Helvetica", None, True, None),
    ("SegoeUI-Semibold", "SegoeUI", 600, False, None),
    ("Times New Roman-Bold", "Times New", 700, False, None),  # «Roman» обычной насыщенности уступает «Bold»
])
def test_parse_pdf_font_name(raw, family, weight, italic, width):
    parsed = parse_name(raw)
    assert (parsed.family, parsed.weight, parsed.italic, parsed.width) == (family, weight, italic, width)


def test_lingvanex_languages_have_script_and_locale():
    langs = languages()
    assert len(langs) == 109
    for code, info in langs.items():
        assert info["ws"] and info["icu"], code
    assert ws_of_language("zh-Hant") == "Hant"
    assert ws_of_language("sr") == "Cyrl"


def test_runs_follow_libreoffice_slots():
    text = "Version 2.0 — نسخة جديدة (2024) и русский 日本語のテキスト"
    got = [(r.script, text[r.start:r.end]) for r in runs(text)]
    assert got == [("Latn", "Version 2.0 — "), ("Arab", "نسخة جديدة (2024) "), ("Cyrl", "и русский "),
                   ("Jpan", "日本語のテキスト")]
    assert [slot_of(ws) for ws, _ in got] == ["western", "complex", "western", "asian"]


def test_han_variant_comes_from_language():
    assert scripts_of("中文和English", "zh-Hant") == ["Hant", "Latn"]
    assert scripts_of("中文", "ja") == ["Jpan"]
    assert scripts_of("中文") == ["Hans"]
    assert scripts_of("한국어 text") == ["Kore", "Latn"]


def test_thai_breaks_by_dictionary_without_spaces():
    text = "มนุษย์ทั้งหลายเกิดมามีอิสระ"
    points = [p for p, _ in break_points(text, "th")]
    assert len(points) >= 4 and points[-1] == len(text)


def test_hard_break_after_newline():
    assert (6, True) in break_points("first\nsecond", "en")


def test_known_fonts_have_replacements():
    for name, entry in known().items():
        assert entry["replace"].get("*"), name
        assert entry["cls"] in ("sans", "serif", "mono"), name


def test_ethiopic_goes_to_complex_slot():
    # замерено: LibreOffice берёт для эфиопского шрифт и кегль слота CTL
    assert slot_of("Ethi") == "complex"


def test_no_break_after_slash_before_letter():
    text = "права и/или свободы"
    points = [p for p, _ in break_points(text, "ru")]
    assert text.index("/") + 1 not in points


def test_japanese_strict_breaks():
    text = "人類の良心を踏みにじった野蛮行為"
    points = [p for p, _ in break_points(text, "ja")]
    assert text.index("っ") not in points  # не перед маленькой каной
