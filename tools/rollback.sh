#!/usr/bin/env bash
# Откат прода на предыдущее выпущенное состояние (release-ветка).
# Использование:
#   tools/rollback.sh            # на предыдущий коммит release-ветки (спросит подтверждение)
#   tools/rollback.sh -y         # без вопроса
#   tools/rollback.sh -y v1.2.3  # на конкретный тег release-ветки
#
# После отката: Pages пересобирается из release, бот перезапускается на откаченном коде.
set -euo pipefail
source "$(dirname "$0")/_common.sh"

YES=0
REF=""
for a in "$@"; do
  case "$a" in
    -y|--yes) YES=1 ;;
    *) REF="$a" ;;
  esac
done

release_sync
CUR_VER="$(git -C "$REL_WT" show HEAD:VERSION 2>/dev/null | tr -d '[:space:]' || echo '?')"
CUR_SHA="$(git -C "$REL_WT" rev-parse --short HEAD)"

if [ -z "$REF" ]; then
  REF="$(git -C "$REL_WT" rev-parse 'HEAD~1' 2>/dev/null || true)"
  [ -n "$REF" ] || die "в release-ветке только один коммит — укажи тег: tools/rollback.sh -y v1.2.3"
fi

TARGET_VER="$(git -C "$REL_WT" show "$REF:VERSION" 2>/dev/null | tr -d '[:space:]' || echo '?')"
TARGET_SHA="$(git -C "$REL_WT" rev-parse --short "$REF" 2>/dev/null || echo '')"
[ -n "$TARGET_SHA" ] || die "не нашёл ref: $REF (доступные теги: $(release_tags | tr '\n' ' '))"

echo "сейчас в проде: v$CUR_VER ($CUR_SHA)"
echo "откатываю на:   v$TARGET_VER ($TARGET_SHA)  [$REF]"
if [ "$YES" != "1" ]; then
  read -r -p "Продолжить? [y/N] " ans
  [ "$ans" = "y" ] || [ "$ans" = "Y" ] || { echo "отменено"; exit 0; }
fi

rollback_to "$REF"
echo
ok "ПРОД ОТКАЧЕН на v$TARGET_VER"
echo "   мини-апп: $PAGES_URL"
echo "   бот:      перезапущен на старом коде"
echo "   когда ошибка исправлена — выпускай НОВУЮ версию: tools/release.sh"
