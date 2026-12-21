# fontmap

Подбор замены шрифтов и вёрстка текста **без LibreOffice**, но так, как сверстает LibreOffice.

Зачем:
- **Конвертер PDF → DOCX/ODT.** Шрифта оригинала нет: модуль подбирает замену той же ширины для каждой письменности, чтобы строки и страницы совпали с оригиналом.
- **CAT-инструмент.** Перевод длиннее или короче оригинала: модуль за доли миллисекунды говорит, сколько строк займёт текст в рамке, и подгоняет разрядку, ширину начертания и кегль так, чтобы текст остался на своём месте.

Судья — LibreOffice: превью и итоговый PDF строит он. Поэтому каждое начертание в пакете проверено рендером в LibreOffice: найдено ли оно по имени, не подставляет ли LibreOffice другие шрифты, совпадают ли ширины и переносы с расчётом модуля. Начертание, не прошедшее проверку на письменности, для неё не выбирается.

## Что внутри

| Часть | Где | Что делает |
|---|---|---|
| Модуль `fontmap` | `src/fontmap/` | класс `FontMap`: подбор замены, ширина текста, строки, подгонка в рамку |
| Данные модуля | `src/fontmap/data/` | `languages.json` — 109 языков перевода Lingvanex и их письменности; `known.json` — известные шрифты оригиналов и их замены; `pack.json` — начертания пакета с замерами LibreOffice (собирается) |
| Сборщик | `src/fontmap_build/` | `fontmap-build`: скачивает шрифты, разбирает их, рендерит образцы в LibreOffice, считает поправки, собирает deb |
| Шрифты | `dist/fontmap-fonts_<версия>_all.deb` | Noto для всех письменностей и CJK, Liberation, Croscore, Carlito, Caladea, DejaVu — 384 файла, 172 МБ |

Шрифты в git не хранятся: они собираются из пакетов Ubuntu 24.04 с закреплёнными версиями (`src/fontmap_build/data/sources.json`) и выходят отдельным deb-пакетом.

## Быстрый старт

```bash
git clone https://github.com/Malishevsky/fontmap.git
cd fontmap
scripts/setup.sh          # системные пакеты (libicu-dev, LibreOffice), uv, зависимости Python
uv run fontmap-build all  # шрифты → замеры LibreOffice → src/fontmap/data/pack.json → dist/*.deb
uv run pytest
uv run fontmap info
```

`scripts/setup.sh --runtime` ставит только то, что нужно модулю (без LibreOffice и сборщика).

## Установка шрифтов

Шрифты нужны **и модулю, и LibreOffice**: модуль считает ширины по тем же файлам, которыми LibreOffice рисует.

```bash
sudo apt install ./dist/fontmap-fonts_0.1.0_all.deb
```

Пакет:
- кладёт шрифты в `/usr/share/fonts/truetype/fontmap/` и обновляет кэш fontconfig;
- кладёт строгий конфиг `/usr/share/fontmap/fonts.conf`, в котором видны **только** шрифты fontmap;
- если на машине есть Collabora Online, обновляет её шаблон (`coolconfig update-system-template`): Collabora рендерит документы в изолированной копии системы и без этого шага шрифтов не увидит.

Без apt — архив `dist/fontmap-fonts-0.1.0.tar.gz` и скрипт в нём:

```bash
tar xzf fontmap-fonts-0.1.0.tar.gz && sudo fontmap-fonts-0.1.0/install-fonts.sh
```

### LibreOffice: только шрифты fontmap

Чтобы вёрстка в LibreOffice совпадала с расчётом модуля, LibreOffice не должен видеть другие копии тех же семейств (например, другую версию Noto из системы). Самое надёжное — запускать его со строгим конфигом:

```bash
FONTCONFIG_FILE=/usr/share/fontmap/fonts.conf soffice --headless --convert-to pdf doc.docx
```

В Docker-образе конвертера:

```dockerfile
COPY fontmap-fonts_0.1.0_all.deb /tmp/
RUN apt-get install -y /tmp/fontmap-fonts_0.1.0_all.deb
ENV FONTCONFIG_FILE=/usr/share/fontmap/fonts.conf
```

В образе Collabora:

```dockerfile
FROM collabora/code:<версия>
COPY fontmap-fonts_0.1.0_all.deb /tmp/
RUN apt-get install -y /tmp/fontmap-fonts_0.1.0_all.deb && coolconfig update-system-template
```

Проверка окружения — нашлись ли файлы и находит ли fontconfig по имени именно наш файл:

```bash
uv run fontmap check          # --deep — ещё и сверить sha256 каждого файла
```

## Как подключить в проект

Модулю нужны только `uharfbuzz` и `pyicu` (для сборки `pyicu` в образе — системные `libicu-dev` и `pkg-config`). Сборщик, fontTools и LibreOffice проекту не нужны.

Вариант 1 — зависимостью из git:

```bash
uv add "fontmap @ git+https://github.com/Malishevsky/fontmap.git@v0.1.0"
```

Вариант 2 — скопировать папку `src/fontmap` в проект целиком (вместе с `data/pack.json`) и добавить `uharfbuzz`, `pyicu` в зависимости.

Модуль ищет шрифты так: аргумент `fonts_dir` → переменная `FONTMAP_FONTS` → `/usr/share/fonts/truetype/fontmap` (deb) → `build/fonts` в репозитории. При загрузке он сверяет паспорт набора шрифтов (`fontmap-fonts.json`) с тем, под который собраны данные, и с `strict=True` падает при расхождении. **Конвертер и CAT-инструмент должны стоять на одной версии fontmap**, иначе расчёт в CAT разойдётся с итоговым PDF.

## Использование

```python
from fontmap import FontMap, Profile

fm = FontMap.load()   # один раз при старте сервиса: доли секунды
```

### Подобрать замену шрифта оригинала

```python
fonts = fm.resolve("ABCDEF+SakkalMajalla-Bold", lang="ar")
fonts.complex          # шрифт для арабского текста
fonts.western          # шрифт для латиницы и цифр в том же тексте
fonts.docx()           # {"ascii": ..., "hAnsi": ..., "eastAsia": ..., "cs": ...} — для w:rFonts
fonts.reasons          # почему выбран каждый: installed / known / profile / fallback
```

`resolve` возвращает `FontSet` — по шрифту на каждый слот LibreOffice и Word: западный (латиница, кириллица, греческий, армянский, грузинский), азиатский (китайский, японский, корейский), сложный (арабский, иврит, индийские, тайский и т. п.). Решение принимается **один раз на документ** для пары «шрифт оригинала, язык»; подгонка потом меняет только разрядку, ширину начертания и кегль.

Порядок подбора для каждого слота:
1. **По имени, сам шрифт** есть в пакете и надёжен для письменности.
2. **По имени, известная замена** из `known.json` (Arial → Liberation Sans, Calibri → Carlito, SimSun → Noto Serif CJK SC...). Если передан профиль, замена сверяется по ширинам.
3. **По профилю** — ближайшая по ширинам знаков, классу (с засечками, без, моноширинный), насыщенности и курсиву.
4. **Последняя замена** для письменности и класса. Никогда не «что найдёт fontconfig».

Вариант иероглифов берётся из языка: `zh-Hans` → SC, `zh-Hant` → TC, `ja` → JP, `ko` → KR.

### Лучше чуть уже, чем чуть шире

По умолчанию (`prefer="narrower"`) из двух одинаково близких замен выбирается более узкая: замена шире оригинала даёт лишние строки и страницы, а уже — только немного больше воздуха. Известная замена принимается, если она шире оригинала не больше чем на 1,5 % или уже не больше чем на 3 %; при подборе по профилю «шире на x %» штрафуется втрое сильнее, чем «уже на x %».

`prefer="nearest"` — просто ближайшая по ширине, в обе стороны одинаково (допуск ±3 %):

```python
fm = FontMap.load(prefer="nearest")                       # для всего сервиса
fonts = fm.resolve("Arial", lang="ru", prefer="nearest")  # или для одного вызова
```

### Профиль шрифта из PDF

Ширины знаков в PDF есть почти всегда, даже у невстроенных шрифтов. По ним подбор надёжнее, чем по имени:

```python
from fontmap.pdf import profiles_from_pdf     # нужен pdfminer.six: uv sync --extra pdf

for name, profile in profiles_from_pdf("manual.pdf").items():
    fonts = fm.resolve(profile=profile, lang="ru")
```

Или собрать профиль самому из уже разобранного PDF:

```python
profile = Profile.from_descriptor("Helvetica-Bold", widths={"a": 556, "b": 611},
                                  flags=0x40000, stem_v=140, counts={"a": 812, "b": 97})
```

`counts` — сколько раз знак встретился в документе: частые знаки весят больше.

### Ширина, строки, подгонка

```python
fm.measure("Never run the pump dry.", fonts, size=10, lang="en")      # ширина в одну строку, пт
fm.line_height(fonts, size=10, lang="en")                             # шаг строк, пт

layout = fm.layout(text, fonts, size=10, width=150, lang="ru")        # как LibreOffice разложит по строкам
layout.count, layout.height, layout.texts()
layout.borderline     # True — какое-то слово влезло или не влезло впритык (запас меньше 1,5 %):
                      # LibreOffice может перенести иначе, лучше оставить запас

fit = fm.fit(text, fonts, size=10, width=150, lang="ru", height=40)   # или max_lines=3; без обоих — одна строка
fit.fits, fit.size, fit.tracking, fit.spacing_pt, fit.fonts, fit.steps
```

`fit` пробует по порядку, от незаметного к заметному:
1. текст как есть;
2. уплотнить разрядку до −4 % кегля;
3. узкий вариант того же семейства (Condensed, Narrow);
4. уменьшить кегль шагами по 0,5 пт, но не больше чем на 12 %.

Если не помогло ничего, возвращается лучшая попытка с `fits=False`. Пределы задаёт `FitPolicy`:

```python
from fontmap import FitPolicy
fm.fit(text, fonts, 10, 150, lang="de", policy=FitPolicy(min_tracking=-0.02, min_scale=0.9))
```

Разрядку в документ: `fit.spacing_pt` → `fo:letter-spacing` в ODT, `w:spacing w:val = spacing_pt × 20` в DOCX.

### Консоль

```bash
uv run fontmap resolve "TimesNewRomanPS-BoldMT" --lang ru
uv run fontmap fit "Никогда не запускайте насос всухую." --font Arial --lang ru --size 10 --width 150
uv run fontmap pdf manual.pdf --lang ar
uv run fontmap --prefer nearest resolve Arial --lang en
```

## Как работает расчёт вёрстки

- **Ширина** — HarfBuzz (тот же движок форм букв, что внутри LibreOffice) × поправка `k`, измеренная в LibreOffice для начертания и письменности. Знаки, которых нет в шрифте, меряются тем шрифтом, который подставляет LibreOffice.
- **Точки переноса** — ICU по правилам Unicode, для тайского, лаосского, кхмерского и бирманского — по словарю; корейский переносится только между словами, как в LibreOffice.
- **Строки** заполняются жадно, выключка влево, без переносов по слогам; пробелы в конце строки не занимают места; слово длиннее строки рвётся по буквам; китайские запятая и точка могут висеть за краем.
- **Шаг строк** — замер LibreOffice для начертания, по самому высокому шрифту в строке.

Ширины слов кэшируются и переиспользуются между вариантами разрядки и кегля. На одном ядре, 2000 разных блоков:

| Случай | На блок | 2000 блоков |
|---|---|---|
| `layout` или `fit`, текст влезает сразу | 0,3 мс | 0,7 с |
| `fit`, нужны узкий вариант и разрядка | 1,2 мс | 2,5 с |
| `fit`, не влезает никак (перебор всех вариантов) | 1,9 мс | 3,8 с |

Загрузка `FontMap.load()` — 0,1 с, подбор шрифта `resolve` — 0,4 мс.

## Сборка пакета

```bash
uv run fontmap-build all         # всё по порядку
uv run fontmap-build fetch       # скачать пакеты шрифтов по версиям из sources.json → build/fonts
uv run fontmap-build scan        # разобрать файлы шрифтов (fontTools) → build/faces.json
uv run fontmap-build render -j 4 # образцы → LibreOffice → PDF → build/raw.jsonl.gz
uv run fontmap-build assemble    # поправки и надёжность → src/fontmap/data/pack.json, build/report.json
uv run fontmap-build package     # dist/fontmap-fonts_<версия>_all.deb и .tar.gz
```

Полная сборка занимает несколько минут: рендер 684 документов (≈14 тыс. страниц) в 4 потока — около двух минут.

**Собирать нужно в том же окружении, что строит превью**: та же версия LibreOffice (или Collabora) и тот же набор шрифтов. Версия LibreOffice записывается в `pack.json` (`env.libreoffice`).

Что меряется. На каждую пару «начертание, письменность» рендерится документ:
- 10 проб — короткие фразы, каждая на широкой странице: из них поправка ширины `k` и её разброс;
- 16 абзацев в колонке 256 пт: число строк сравнивается с расчётом модуля, по ним же шаг строк.

Образцы текста — Всеобщая декларация прав человека на всех 109 языках (проект «UDHR in XML»), для ория и синдхи — статьи Википедии. LibreOffice при сборке видит только шрифты пакета, поэтому любой знак другим шрифтом в PDF — это подстановка.

Сборщик сам определяет по замерам и записывает в `pack.json`:
- `glyph_fallback` — каким шрифтом LibreOffice рисует знаки, которых нет в шрифте (DejaVu Sans);
- `weak_western` — письменности, в тексте которых LibreOffice рисует нейтральные знаки (запятые, точки, цифры) **западным** шрифтом абзаца: индийские, тайская, лаосская, сингальская, корейская, китайская. В арабском и иврите они остаются в шрифте письменности.

Сейчас (LibreOffice 26.8.3): 674 из 684 пар «начертание, письменность» надёжны; поправка ширины `k` — 0,998–1,000; число строк совпало с LibreOffice в 97,7 % абзацев (корейский, китайский, тайский, индийские — 96–100 %, японский — 94 %: правила переноса LibreOffice для японского строже, арабский — 86 % из-за Noto Nastaliq Urdu, который отмечен ненадёжным).

Начертание надёжно на письменности (`ok`), если: LibreOffice нашёл его по имени; чужих знаков не больше 3 %; разброс `k` не больше 1 %; число строк совпало хотя бы в 75 % абзацев. Пороги — в `src/fontmap_build/assemble.py`, отчёт по каждой паре — `build/report.json`. Сырые замеры (`build/raw.jsonl.gz`) позволяют перенастроить пороги без нового рендера: `fontmap-build assemble`.

### Обновить или расширить шрифты

1. Поменять версии или добавить пакет в `src/fontmap_build/data/sources.json` (правила `include`/`exclude` — регулярные выражения по имени файла).
2. При необходимости дописать замены в `src/fontmap/data/known.json` и порядок последних замен в `src/fontmap_build/data/fallback.json`.
3. `uv run fontmap-build all`, поднять версию в `pyproject.toml` и `src/fontmap_build/__init__.py`.
4. Выпустить новый deb **и** новую версию модуля вместе.

## Ограничения

- Не моделируются выключка по ширине, переносы по слогам, табуляция и смешанные кегли в одной строке.
- Для китайского и японского не моделируется дополнительный пробел LibreOffice между иероглифами и латиницей; японские запреты переноса у LibreOffice строже, чем у ICU (прогноз иногда на строку короче).
- Noto Nastaliq Urdu (насталик) не проходит проверку: строка идёт лесенкой и сборщик не может её измерить. Для урду выбирается насх (Noto Naskh Arabic).
- Сканы без шрифтов: по картинке класс шрифта пока не определяется — профиль задаётся вручную (класс, насыщенность), дальше последняя замена.
- Список языков — с сайта Lingvanex (109). Языки продакшн-сервера перевода стоит сверить с `/api/get-languages`.

## Лицензии

Шрифты распространяются под своими лицензиями (SIL OFL, Apache 2.0, лицензия Bitstream Vera для DejaVu); тексты лицензий исходных пакетов кладутся в deb (`/usr/share/doc/fontmap-fonts/`) и в архив (`licenses/`).
