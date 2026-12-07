#!/usr/bin/env bash
# Что сейчас накопилось к релизу и что в проде. Быстрый обзор для решения
# «пора собирать пачку или ещё подождать».
# Использование: tools/status.sh
set -euo pipefail
source "$(dirname "$0")/_common.sh"

VER="$(tr -d '[:space:]' < VERSION)"
BRANCH="$(git rev-parse --abbrev-ref HEAD)"
DIRTY="$(git status --porcelain | head -20)"

echo "════ СОСТОЯНИЕ ПРОЕКТА ════"
echo "ветка:        $BRANCH"
echo "версия main:  v$VER"
if [ -n "$DIRTY" ]; then
  echo "рабочая копия: ЕСТЬ неприкоммиченные изменения"
else
  echo "рабочая копия: чисто"
fi

release_sync
REL_VER="$(git -C "$REL_WT" show HEAD:VERSION 2>/dev/null | tr -d '[:space:]' || echo '?')"
REL_SHA="$(git -C "$REL_WT" rev-parse --short HEAD)"
echo "в release:    v$REL_VER ($REL_SHA)  ← это сейчас в проде"

# с какого коммита main собран текущий прод
BASE_SHA="$(git -C "$REL_WT" log -1 --format=%B | grep -oE 'main@[0-9a-f]+' | head -1 | cut -d@ -f2 || true)"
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
  echo "Связь release с main не найдена (первый релиз нового конвейера?)."
  git log --oneline -5
fi

echo
echo "──── последние релизы (теги release-ветки) ────"
release_tags | head -5 | while read -r t; do
  [ -n "$t" ] && echo "  $t  $(git -C "$REL_WT" log -1 --format='%ad %s' --date=short "$t" 2>/dev/null)"
done
[ -z "$(release_tags | head -1)" ] && echo "  (тегов нового конвейера ещё нет)"

echo
echo "──── живой прод ────"
LIVE="$(fetch_live_version "$PAGES_URL")"
echo "  мини-апп: ${LIVE:-нет ответа}  ($PAGES_URL)"
PREVIEW="$(fetch_live_version "$PREVIEW_URL")"
if [ -n "$PREVIEW" ]; then
  PREV_LOG="$(git -C "$REL_WT" log -1 --format='%h %ad %s' --date=short -- preview/ 2>/dev/null || true)"
  echo "  превью:   v$PREVIEW  ($PREVIEW_URL)"
  [ -n "$PREV_LOG" ] && echo "            опубликовано: $PREV_LOG"
else
  echo "  превью:   не опубликовано"
fi

echo
echo "──── бот ────"
gh run list --repo "$(repo_slug)" --workflow bot.yml --limit 2 \
  --json status,conclusion,createdAt,displayTitle \
  --jq '.[] | "  " + (.status) + " " + ((.conclusion // "")) + "  " + (.createdAt)' 2>/dev/null | head -4 \
  || echo "  (нет данных от GitHub API)"

echo
echo "Дальше:  tools/preview.sh  — показать тестовую сборку"
echo "         tools/release.sh X.Y.Z \"пункты; через; точку с запятой\"  — выпустить"
echo "         tools/check.sh     — прогнать гейт отдельно"
