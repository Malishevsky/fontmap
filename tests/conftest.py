import pytest

from fontmap.api import find_fonts_dir
from fontmap.data import pack_path


@pytest.fixture(scope="session")
def fm():
    """FontMap на собранных данных; без них тесты подбора и вёрстки пропускаются."""
    try:
        find_fonts_dir()
    except FileNotFoundError:
        pytest.skip("нет шрифтов fontmap: fontmap-build all или deb-пакет")
    if not pack_path().exists():
        pytest.skip("нет pack.json: fontmap-build all")
    from fontmap import FontMap
    return FontMap.load(strict=False)
