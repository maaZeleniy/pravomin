#!/usr/bin/env bash
# Собрать артефакты релиза в dist/ — ровно то, что попадает в ветку release
# (а из неё — на GitHub Pages и в GitHub Actions бота).
# Использование: tools/build.sh [--preview]
set -euo pipefail
cd "$(dirname "$0")/.."

VER="$(cat VERSION)"
PREVIEW=0
[ "${1:-}" = "--preview" ] && PREVIEW=1

rm -rf dist
python3 tools/build_data.py

mkdir -p dist/bot
cp app/standalone.html dist/index.html
cp app/questions.json   dist/bot/bank.json
cp bot/bot_gh.py        dist/bot/bot_gh.py
cp bot/miniapp.json     dist/bot/miniapp.json
cp bot/sync.json        dist/bot/sync.json
cp VERSION              dist/VERSION
cp VERSION              dist/bot/VERSION
cp CHANGELOG.md         dist/CHANGELOG.md
: > dist/.nojekyll

if [ "$PREVIEW" = "1" ]; then
  mkdir -p dist/preview
  python3 - "$VER" <<'PY'
import sys
ver = sys.argv[1]
html = open("dist/index.html", encoding="utf-8").read()
flag = ("<script>window.__PREVIEW__={version:'%s-dev',built:'%s'};</script>\n"
        % (ver, __import__("time").strftime("%Y-%m-%d %H:%M")))
marker = "<script>\n(function(){"
assert marker in html, "не найден маркер основного скрипта в index.html"
html = html.replace(marker, flag + marker, 1)
open("dist/preview/index.html", "w", encoding="utf-8").write(html)
print("preview/index.html:", len(html), "байт")
PY
fi

# банк рядом с ботом — для локального запуска и тестов
cp app/questions.json bot/bank.json

echo "dist собран: v$VER, $(du -sh dist | cut -f1)"
