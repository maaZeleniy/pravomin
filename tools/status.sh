#!/usr/bin/env bash
# Что сейчас накопилось к релизу и что в проде и тесте. Краткий обзор.
# Использование: tools/status.sh
set -euo pipefail
source "$(dirname "$0")/_common.sh"

VER="$(tr -d '[:space:]' < VERSION)"
BRANCH="$(git rev-parse --abbrev-ref HEAD)"
HEAD_SHA="$(git rev-parse --short HEAD)"
DIRTY="$(git status --porcelain | head -20)"

echo "════ СОСТОЯНИЕ ПРОЕКТА ════"
echo "ветка:        $BRANCH"
echo "версия main:  v$VER ($HEAD_SHA)"
if [ -n "$DIRTY" ]; then
  echo "рабочая копия: ЕСТЬ неприкоммиченные изменения"
else
  echo "рабочая копия: чисто"
fi

git fetch -q origin release 2>/dev/null || true
REL_REF="origin/release"
REL_VER="$(git show "$REL_REF:VERSION" 2>/dev/null | tr -d '[:space:]' || echo '?')"
REL_SHA="$(git rev-parse --short "$REL_REF" 2>/dev/null || echo '?')"
echo "в release:    v$REL_VER ($REL_SHA)"

# с какого коммита main собран текущий релиз
BASE_SHA="$(git log -1 --format=%B "$REL_REF" 2>/dev/null | grep -oE 'main@[0-9a-f]+' | head -1 | cut -d@ -f2 || true)"
echo
if [ -n "$BASE_SHA" ] && git cat-file -e "${BASE_SHA}^{commit}" 2>/dev/null; then
  N="$(git rev-list --count "${BASE_SHA}..HEAD" 2>/dev/null || echo 0)"
  if [ "$N" = "0" ]; then
    echo "С момента последнего релиза в main новых коммитов нет."
  else
    echo "После релиза накопилось коммитов: $N"
    git log --oneline "${BASE_SHA}..HEAD" | head -15
    echo
    echo "Изменённые файлы (кратко):"
    git diff --stat "${BASE_SHA}..HEAD" | tail -12
  fi
else
  echo "Связь release с main не найдена."
  git log --oneline -5
fi

echo
echo "──── релизы на сервере ────"
CURRENT_SERVER="$(server_current_release || true)"
echo "  активный: ${CURRENT_SERVER:-нет данных}"
server_releases | head -8 | while read -r r; do
  [ -n "$r" ] || continue
  mark=" "
  if [ "$r" = "$CURRENT_SERVER" ]; then mark="*"; fi
  v="$(remote_retry "cat '$PROD_ROOT/releases/$r/VERSION' 2>/dev/null" || echo '?')"
  echo "  $mark $r  (VERSION: $v)"
done

echo
echo "──── живой прод ────"
LIVE="$(fetch_live_version "$PROD_URL")"
echo "  сайт:  ${LIVE:-нет ответа}  ($PROD_URL)"
PROD_META="$(python3 -c '
import sys, time, urllib.request
try:
    print(urllib.request.urlopen(sys.argv[1] + "meta.json?_=" + str(int(time.time()*1000)), timeout=15).read().decode())
except Exception:
    pass
' "$PROD_URL")"
[ -n "$PROD_META" ] && echo "  meta:  $PROD_META"

echo
echo "──── тестовый контур ────"
META="$(fetch_test_meta)"
if [ -n "$META" ]; then
  echo "  meta:  $META"
  T_SHA="$(printf '%s' "$META" | python3 -c 'import json,sys;print(json.load(sys.stdin).get("sha",""))')"
  T_VER="$(printf '%s' "$META" | python3 -c 'import json,sys;print(json.load(sys.stdin).get("version",""))')"
  echo "  сборка: v$T_VER, sha ${T_SHA:-?}  ($TEST_URL)"
  if [ "$T_SHA" = "$(git rev-parse HEAD)" ]; then
    echo "  ✓ тест совпадает с текущим main"
  else
    echo "  ! тест НЕ совпадает с текущим main — опубликуй: tools/preview.sh"
  fi
else
  echo "  не опубликован ($TEST_URL)"
fi

echo
echo "──── бот на VPS ────"
remote_retry "systemctl is-active pravomin-bot 2>/dev/null | sed 's/^/  systemd: /'" || echo "  systemd: не установлен/не активен"
remote_retry "systemctl show pravomin-bot -p ActiveEnterTimestamp --value 2>/dev/null | sed 's/^/  запущен: /'" || true
remote_retry "cat '$BOT_ROOT/current/VERSION' 2>/dev/null | sed 's/^/  VERSION: /'" || true

echo
echo "Дальше:  tools/preview.sh  — опубликовать тестовую сборку текущего main"
echo "         tools/release.sh prepare X.Y.Z \"пункты; через; точку с запятой\"  — релиз-кандидат + тест"
echo "         tools/release.sh ship X.Y.Z --approve  — выпустить проверенный тест в прод"
echo "         tools/check.sh     — прогнать гейт отдельно"
