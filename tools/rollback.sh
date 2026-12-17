#!/usr/bin/env bash
# Откат прода на уже выложенный релиз на VPS.
# Использование:
#   tools/rollback.sh            # на предыдущий релиз (спросит подтверждение)
#   tools/rollback.sh -y         # без вопроса
#   tools/rollback.sh -y v1.4.2  # на конкретную версию
#
# Переключает сайт и каталог бота на сервере, перезапускает systemd-бота.
# Ветку main не меняет: после исправления выпускается новая версия.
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

take_deploy_lock
CURRENT="$(server_current_release)"
[ -n "$CURRENT" ] || die "не удалось определить текущий релиз на сервере"

if [ -z "$REF" ]; then
  REF="$(server_releases | awk -v cur="$CURRENT" 'found{print; exit} $0==cur{found=1}')"
  [ -n "$REF" ] || die "на сервере нет предыдущего релиза — укажи версию: tools/rollback.sh -y v1.4.2"
fi
if [[ ! "$REF" =~ ^v?[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  die "некорректная версия для отката: $REF (ожидается vX.Y.Z)"
fi
case "$REF" in
  v*) DIR="$REF" ;;
  *)  DIR="v$REF" ;;
esac

remote_retry "test -d '$PROD_ROOT/releases/$DIR'" || die "на сервере нет релиза $DIR"

CUR_VER="$(remote_retry "cat '$PROD_ROOT/current/VERSION' 2>/dev/null" || echo '?')"
TARGET_VER="$(remote_retry "cat '$PROD_ROOT/releases/$DIR/VERSION' 2>/dev/null" || echo '?')"

echo "сейчас в проде: v$CUR_VER ($CURRENT)"
echo "откатываю на:   v$TARGET_VER ($DIR)"
if [ "$YES" != "1" ]; then
  read -r -p "Продолжить? [y/N] " ans
  [ "$ans" = "y" ] || [ "$ans" = "Y" ] || { echo "отменено"; exit 0; }
fi

rollback_server "$DIR"
ok "ПРОД ОТКАЧЕН на v$TARGET_VER"
echo "   сайт: $PROD_URL"
echo "   бот:  перезапущен на файлах откаченного релиза"
