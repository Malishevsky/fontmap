#!/usr/bin/env bash
# Окружение для работы с fontmap: системные пакеты, uv, зависимости Python.
#   scripts/setup.sh            — модуль и сборщик (нужен LibreOffice)
#   scripts/setup.sh --runtime  — только модуль (без сборщика и LibreOffice)
set -euo pipefail
cd "$(dirname "$0")/.."

RUNTIME_ONLY=0
[ "${1:-}" = "--runtime" ] && RUNTIME_ONLY=1

SUDO=""
[ "$(id -u)" -ne 0 ] && SUDO="sudo"

# PyICU собирается из исходников: нужны заголовки ICU и pkg-config
PACKAGES=(libicu-dev pkg-config build-essential fontconfig)
if [ "$RUNTIME_ONLY" -eq 0 ]; then
    # сборщик: рендер образцов и deb-пакет шрифтов
    PACKAGES+=(dpkg-dev)
    command -v soffice >/dev/null || PACKAGES+=(libreoffice-writer-nogui)
fi
MISSING=()
for p in "${PACKAGES[@]}"; do dpkg -s "$p" >/dev/null 2>&1 || MISSING+=("$p"); done
if [ "${#MISSING[@]}" -gt 0 ]; then
    echo "ставлю системные пакеты: ${MISSING[*]}"
    $SUDO apt-get update -q
    $SUDO apt-get install -y -q --no-install-recommends "${MISSING[@]}"
fi

if ! command -v uv >/dev/null; then
    echo "ставлю uv"
    curl -LsSf https://astral.sh/uv/install.sh | sh
    export PATH="$HOME/.local/bin:$PATH"
fi

if [ "$RUNTIME_ONLY" -eq 1 ]; then
    uv sync --no-default-groups
else
    uv sync
fi
uv run python -c "import uharfbuzz, icu; print('fontmap: окружение готово, ICU', icu.ICU_VERSION)"
