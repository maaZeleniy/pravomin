#!/usr/bin/env bash
# Опубликовать ТЕСТОВУЮ сборку текущего main на:
#     https://maazeleniy.github.io/pravomin/preview/
#
# Это безопасно: прод-файл index.html в release-ветке не трогается, прогресс
# в тестовой сборке хранится отдельно, в Supabase тестовая сборка не пишет.
# Превью можно показывать людям для проверки до релиза.
#
# Использование: tools/preview.sh [--no-check]
#   --no-check  не гонять полный гейт (быстрая итерация по вёрстке)
set -euo pipefail
source "$(dirname "$0")/_common.sh"

NOCHECK=0
[ "${1:-}" = "--no-check" ] && NOCHECK=1

VER="$(tr -d '[:space:]' < VERSION)"
SHA="$(git rev-parse --short HEAD)"
DIRTY=""
git diff --quiet || DIRTY=", есть незакоммиченные правки"

if [ "$NOCHECK" = "0" ]; then
  info "гейт перед превью"
  bash tools/check.sh || die "гейт не пройден — превью не публикую"
fi

info "собираю превью v$VER (main@$SHA$DIRTY)"
bash tools/build.sh --preview
[ -s dist/preview/index.html ] || die "превью-сборка не создана"

release_sync
mkdir -p "$REL_WT/preview"
cp dist/preview/index.html "$REL_WT/preview/index.html"
printf '{"version":"%s","sha":"%s","built":"%s","dirty":%s}\n' \
  "$VER" "$SHA" "$(date '+%F %T')" "$([ -z "$DIRTY" ] && echo false || echo true)" \
  > "$REL_WT/preview/meta.json"

if ( cd "$REL_WT" && git add preview && git commit -qm "preview v$VER main@$SHA $(date '+%F %T')" ); then
  git -C "$REL_WT" push -q origin release || die "не удалось запушить превью"
else
  info "превью не изменилось — пуш не нужен"
fi

pages_wait 360 || die "Pages не собрался"
# живая проверка с повторами: CDN иногда рвёт соединение после свежего деплоя
LIVE_OK=0
for attempt in 1 2 3 4 5; do
  if python3 -c '
import sys, time, urllib.request
url = sys.argv[1] + "?_=" + str(int(time.time() * 1000))
try:
    body = urllib.request.urlopen(urllib.request.Request(
        url, headers={"Cache-Control": "no-cache"}), timeout=30).read().decode("utf-8", "replace")
except Exception as e:
    print("не открывается: %s" % e); sys.exit(1)
if "__PREVIEW__" not in body:
    print("на живом URL нет флага превью"); sys.exit(1)
print("превью живое, %d байт" % len(body))
' "$PREVIEW_URL"; then LIVE_OK=1; break; fi
  [ "$attempt" -lt 5 ] && { info "превью пока не отвечает, повтор через 10s…"; sleep 10; }
done
[ "$LIVE_OK" = "1" ] || die "превью-URL не подтвердился"

ok "ТЕСТОВАЯ СБОРКА: $PREVIEW_URL"
echo "   проверь в браузере/Telegram: категории, раунд, ответы, «Что нового», рейтинг."
echo "   прогресс тестовой сборки не смешивается с настоящим и не пишет в Supabase."
