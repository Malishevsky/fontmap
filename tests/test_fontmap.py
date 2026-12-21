"""Подбор и вёрстка fontmap на замерах (data/pack.json) и шрифтах, на которых они сняты."""

import os
from pathlib import Path

import pytest

from fontmap import FontMap, FontSet, Profile, Span
from fontmap.match import NEAREST, width_penalty, within_tolerance

DEV_FONTS = Path(__file__).resolve().parents[1] / "build" / "fonts"


@pytest.fixture(scope="module")
def fm():
    """Замеры и шрифты, на которых они сняты: FONTMAP_FONTS, build/fonts после fontmap-build fetch или системные
    папки (deb-пакет); без нужных шрифтов — пропуск."""
    fonts = os.environ.get("FONTMAP_FONTS") or (str(DEV_FONTS) if DEV_FONTS.is_dir() else None)
    font_db = FontMap.load(fonts=fonts)
    if font_db.problems:
        pytest.skip(f"шрифты не совпадают с замерами ({len(font_db.problems)}): fontmap-build fetch или FONTMAP_FONTS")
    return font_db


def test_metric_compatible_known_replacement(fm):
    match = fm.by_name("ABCDEF+Arial-BoldMT", lang="ru")
    assert match.how in ("known", "installed")
    assert match.face.group in ("Liberation Sans", "Arimo") and match.face.bold


def test_unknown_name_goes_to_fallback_of_language_script(fm):
    fonts = fm.resolve("TT576t00", lang="ar")
    assert fonts.complex is not None and fonts.complex.ok_for("Arab")
    assert fonts.western.ok_for("Latn")


def test_cjk_variant_follows_language(fm):
    assert "JP" in fm.resolve("MS Mincho", lang="ja").asian.family
    assert "SC" in fm.resolve("SimSun", lang="zh-Hans").asian.family
    assert "TC" in fm.resolve("PMingLiU", lang="zh-Hant").asian.family


def test_profile_finds_same_widths(fm):
    """Профиль из ширин Liberation Serif должен найти Liberation Serif или его метрическую копию Tinos."""
    serif = next(f for f in fm.faces if f.family == "Liberation Serif" and not f.bold and not f.italic)
    profile = Profile(name="Unknown", widths=dict(serif.widths), serif=True)
    best = fm.by_profile(profile, lang="en", limit=1)[0]
    assert best.face.group in ("Liberation Serif", "Tinos") and abs(best.scale - 1) < 0.005


def test_known_replacement_rejected_when_widths_disagree(fm):
    """Имя говорит «Arial», а ширины — как у моноширинного: известная замена не годится."""
    mono = next(f for f in fm.faces if f.family == "Liberation Mono" and not f.bold and not f.italic)
    profile = Profile(name="Arial", widths=dict(mono.widths))
    assert fm.by_name("Arial", lang="en", profile=profile) is None
    assert fm.match(profile=profile, lang="en").face.cls == "mono"


def test_layout_breaks_and_measures(fm):
    fonts = fm.resolve("Arial", lang="en")
    text = "Never run the pump dry. Make sure the suction line is filled with liquid."
    one_line = fm.measure(text, fonts, 12, lang="en")
    result = fm.layout(text, fonts, 12, one_line / 2 + 20, lang="en")
    assert result.count == 2
    assert all(line.width <= result.width for line in result.lines)
    assert abs(result.height - 2 * fm.line_height(fonts, 12, lang="en")) < 0.01


def test_fit_uses_tracking_before_size(fm):
    fonts = fm.resolve("Arial", lang="ru")
    text = "Никогда не запускайте насос всухую."
    width = fm.measure(text, fonts, 10, lang="ru") * 0.985
    result = fm.fit(text, fonts, 10, width, lang="ru")
    assert result.fits and result.size == 10 and result.tracking < 0 and result.steps == ["tracking"]


def test_fit_reports_overflow_when_nothing_helps(fm):
    fonts = fm.resolve("Arial", lang="de")
    result = fm.fit("Donaudampfschifffahrtsgesellschaftskapitän " * 3, fonts, 10, 60, lang="de")
    assert not result.fits and result.layout.count > 1


def test_docx_slots(fm):
    fonts = fm.resolve("Times New Roman", lang="ar")
    assert isinstance(fonts, FontSet)
    slots = fonts.docx()
    assert slots["ascii"] == slots["hAnsi"] == fonts.western.family
    assert slots["cs"] == fonts.complex.family


def test_slightly_narrower_beats_slightly_wider(fm):
    """Две замены на 2 % от оригинала: узкая выигрывает, широкая даст лишние строки."""
    assert width_penalty(0.98) < width_penalty(1.02)
    assert within_tolerance(0.975) and not within_tolerance(1.02)
    base = next(f for f in fm.faces if f.family == "Liberation Sans" and not f.bold and not f.italic)
    narrower = Profile(name="X", widths={c: w / 0.98 for c, w in base.widths.items()})  # оригинал шире на 2 %
    wider = Profile(name="X", widths={c: w / 1.02 for c, w in base.widths.items()})  # оригинал уже на 2 %
    m_narrow = fm.by_profile(narrower, lang="en", limit=50)
    m_wide = fm.by_profile(wider, lang="en", limit=50)
    def score(ms: list) -> float:
        return next(m.score for m in ms if m.face.face_id == base.face_id)
    assert score(m_narrow) < score(m_wide)


def test_nearest_mode_is_symmetric(fm):
    assert abs(width_penalty(0.98, NEAREST) - width_penalty(1 / 0.98, NEAREST)) < 1e-9
    assert within_tolerance(1.02, NEAREST)
    base = next(f for f in fm.faces if f.family == "Liberation Sans" and not f.bold and not f.italic)
    profile = Profile(name="Arial", widths={c: w / 1.02 for c, w in base.widths.items()})  # замена шире на 2 %
    assert fm.by_name("Arial", lang="en", profile=profile, prefer="nearest") is not None
    assert fm.by_name("Arial", lang="en", profile=profile) is None  # по умолчанию шире 1,5 % — не берём


def test_narrow_family_is_a_variant(fm):
    sans = next(f for f in fm.faces if f.family == "Liberation Sans" and not f.bold and not f.italic)
    assert "Liberation Sans Narrow" in {v.group for v in fm.variants(sans)}


def test_fit_switches_to_condensed_when_tracking_is_not_enough(fm):
    fonts = fm.resolve("Arial", lang="ru")
    text = "Никогда не запускайте насос всухую, иначе уплотнение вала выйдет из строя."
    width = fm.measure(text, fonts, 10, lang="ru") * 0.85
    result = fm.fit(text, fonts, 10, width, lang="ru")
    assert result.fits and "condensed" in result.steps and result.size == 10


def test_missing_hyphen_measured_as_plain_hyphen(fm):
    # в Carlito нет U+2010: LibreOffice рисует обычный дефис того же шрифта, а не .notdef
    fonts = fm.resolve("Calibri", lang="en")
    assert abs(fm.measure("pre\u2010war", fonts, 12, lang="en") - fm.measure("pre-war", fonts, 12, lang="en")) < 0.01


def test_italic_keeps_reserve_at_line_end(fm):
    upright = fm.resolve("Arial", lang="en")
    italic = fm.resolve("Arial-ItalicMT", lang="en")
    text = "word " * 40
    width = fm.measure(text.strip(), italic, 12, lang="en") / 3
    lines_it = fm.layout(text, italic, 12, width, lang="en")
    assert all(line.width <= width - 12 * 1.0 / 12 for line in lines_it.lines)
    assert fm.measurer(upright, 12, "en").italic_reserve("word") == 0


def test_spans_of_one_style_match_plain_text(fm):
    fonts = fm.resolve("Arial", lang="ru")
    text = "Никогда не запускайте насос всухую и без жидкости во всасывающей линии."
    spans = [Span(text[:20], fonts, 10), Span(text[20:], fonts, 10)]
    assert abs(fm.measure(spans, lang="ru") - fm.measure(text, fonts, 10, lang="ru")) < 0.05
    assert fm.layout(spans, width=150, lang="ru").count == fm.layout(text, fonts, 10, 150, lang="ru").count


def test_fit_spans_condenses_each_style_to_its_own_narrow_face(fm):
    reg, bold, italic = (fm.resolve(n, lang="ru") for n in ("Arial", "Arial-BoldMT", "Arial-ItalicMT"))
    spans = [Span("Внимание: ", bold, 10), Span("никогда не запускайте ", reg, 10), Span("насос", italic, 10),
             Span(" всухую и без жидкости во всасывающей линии.", reg, 10)]
    fit = fm.fit(spans, width=200, max_lines=2, lang="ru")
    assert fit.fits and "condensed" in fit.steps
    faces = [sp.fonts.western for sp in fit.spans]
    assert [f.bold for f in faces] == [True, False, False, False]
    assert [f.italic for f in faces] == [False, False, True, False]
    assert all("Narrow" in f.family for f in faces)
    assert [sp.text for sp in fit.spans] == [sp.text for sp in spans]


def test_fit_group_uses_one_setting_for_all(fm):
    fonts = fm.resolve("Arial-BoldMT", lang="ru")
    heads = [("Номинальная производительность, м³/ч", 90, None, 2), ("Напор, м", 60, None, 2),
             ("Частота вращения, об/мин", 70, None, 2), ("Масса", 50, None, 2)]
    alone = [fm.fit(t, fonts, 9, w, lang="ru", max_lines=n) for t, w, _, n in heads]
    group = fm.fit_group(heads, fonts, 9, lang="ru")
    assert group.fits and not group.failed
    assert any(f.steps for f in alone) and not all(f.steps for f in alone)  # блоки сами по себе — по-разному
    assert len({(str(f.fonts.western), f.size, f.tracking) for f in group.items}) == 1  # в группе — одинаково
    hopeless = fm.fit_group([*heads, ("Заголовок, который не влезет никак и ни при каких условиях", 30, None, 1)],
                            fonts, 9, lang="ru")
    assert hopeless.failed == [4] and not hopeless.fits
    assert (hopeless.fonts, hopeless.size, hopeless.tracking) == (group.fonts, group.size, group.tracking)


@pytest.mark.parametrize("name, family, bold", [
    ("Times New Roman-Bold", "Liberation Serif", True),
    ("Times New Roman Bold", "Liberation Serif", True),
    ("Times New Roman", "Liberation Serif", False),
    ("Arial Bold Italic", "Liberation Sans", True),
])
def test_family_with_style_word_in_its_name(fm, name, family, bold):
    face = fm.resolve(name).western
    assert (face.family, face.bold) == (family, bold)


def test_script_without_measured_font_does_not_fail(fm):
    """Готские буквы в английской статье: шрифта письменности в замерах нет — подбор не падает."""
    fonts = fm.resolve("Arial", text="Gothic 𐌰𐍄𐍉 word")
    assert fonts.western.family == "Liberation Sans"
    assert fm.measure("Gothic 𐌰𐍄𐍉 word", fonts, size=10) > 0
