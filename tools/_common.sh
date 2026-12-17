#!/usr/bin/env bash
# Общие функции релизных скриптов «Кодекса офицера».
#
# Контуры:
#   test — test.kodeks.svodvs.ru, точная сборка текущего main (флаг превью);
#   prod — kodeks.svodvs.ru, только артефакты релиза и теги vX.Y.Z.
#
# Файлы на VPS:
#   /srv/pravomin/test/releases/<sha>-<time>/  — тестовые сборки
#   /srv/pravomin/test/current                 — симлинк на активный тест
#   /srv/pravomin/prod/releases/<version>/     — релизные артефакты
#   /srv/pravomin/prod/current                 — симлинк на активный прод
#   /srv/pravomin/bot/current                  — симлинк на bot/ активного релиза
#   /etc/pravomin/bot.env                      — секреты бота (600, root)
#   systemd unit pravomin-bot                  — боевой бот
#
# Ветки:
#   main    — исходники и разработка; пуш ничего не публикует.
#   release — собранные артефакты; обновляется только скриптами.
#   теги vX.Y.Z — на коммитах release; по ним история и GitHub Release.

set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"

REL_WT="${PRAVOMIN_RELEASE_WT:-$(cd "$REPO/.." && pwd)/pravomin-release}"

PROD_URL="https://kodeks.svodvs.ru/"
TEST_URL="https://test.kodeks.svodvs.ru/"
SSH_TARGET="${PRAVOMIN_SSH_TARGET:-root@138.16.227.233}"
SSH_PORT="${PRAVOMIN_SSH_PORT:-2233}"
SSH_OPTS=(-p "$SSH_PORT" -o BatchMode=yes -o ConnectTimeout=20)
PROD_ROOT="/srv/pravomin/prod"
TEST_ROOT="/srv/pravomin/test"
BOT_ROOT="/srv/pravomin/bot"

die()  { echo "✗ $*" >&2; exit 1; }
soft_fail() { echo "✗ $*" >&2; return 1; }
info() { echo "▸ $*"; }
ok()   { echo "✓ $*"; }

repo_slug() {
  local u; u="$(git remote get-url origin)"
  echo "$u" | sed -E 's#.*github\.com[:/]##; s#\.git$##'
}

remote() {
  ssh "${SSH_OPTS[@]}" "$SSH_TARGET" "$@"
}

# Положить каталог на VPS в новый путь (tar по ssh). Путь не должен существовать.
remote_put_tree() {
  local src="$1" dest="$2"
  case "$dest" in
    /srv/pravomin/*) ;;
    *) die "отказ: путь вне /srv/pravomin/: $dest" ;;
  esac
  [ -d "$src" ] || die "нет локального каталога для выгрузки: $src"
  remote "set -e; test ! -e '$dest' || { echo 'уже существует: $dest' >&2; exit 1; }; mkdir -p '$dest'"
  tar -C "$src" -cf - . | remote "set -e; tar -xf - -C '$dest'; chmod -R a+rX '$dest'"
}

# Атомарно переключить симлинк через временное имя.
remote_switch_link() {
  local target="$1" link="$2"
  case "$link" in
    /srv/pravomin/*) ;;
    *) die "отказ: симлинк вне /srv/pravomin/: $link" ;;
  esac
  remote "set -e; ln -sfn '$target' '$link.next'; mv -Tf '$link.next' '$link'"
}

# Рабочая копия release-ветки. Создаётся один раз.
ensure_rel_wt() {
  if [ ! -e "$REL_WT/.git" ]; then
    info "создаю worktree release → $REL_WT"
    git worktree add --force "$REL_WT" release >/dev/null
  fi
}

# Привести release-ветку к origin.
release_sync() {
  ensure_rel_wt
  git -C "$REL_WT" fetch -q --tags origin 2>/dev/null || true
  git -C "$REL_WT" checkout -q release 2>/dev/null || true
  git -C "$REL_WT" reset -q --hard origin/release 2>/dev/null \
    || die "не удалось синхронизировать release-ветку (origin/release не найден?)"
}

# Разложить dist/ в рабочую копию release: там остаются ТОЛЬКО артефакты.
stage_dist() {
  local wt="$REL_WT"
  ( cd "$wt" && git clean -fdxq && git rm -rq --ignore-unmatch . ) >/dev/null 2>&1 || true
  find "$wt" -mindepth 1 -maxdepth 1 ! -name .git -exec rm -rf {} + 2>/dev/null || true
  cp -a "$REPO/dist/." "$wt/"
}

# Закоммитить release-ветку (без пуша). $1 — сообщение. Возвращает 1, если нечего коммитить.
commit_release() {
  local msg="$1"
  ( cd "$REL_WT" && git add -A && git commit -q -m "$msg" ) && return 0
  return 1
}

# Достать APP_VERSION с живого URL. $1 — URL. Печатает версию или "".
fetch_live_version() {
  python3 -c '
import re, sys, time, urllib.request
url = sys.argv[1]
sep = "&" if "?" in url else "?"
req = urllib.request.Request(url + sep + "_=" + str(int(time.time() * 1000)),
                             headers={"Cache-Control": "no-cache", "User-Agent": "pravomin-release"})
try:
    body = urllib.request.urlopen(req, timeout=30).read().decode("utf-8", "replace")
except Exception:
    sys.exit(0)
m = re.search(r"APP_VERSION\s*=\s*[\x27\"]([^\x27\"]+)", body)
print(m.group(1) if m else "", end="")
' "$1"
}

# Ждать, пока на живом URL появится нужная версия. $1 — версия, $2 — URL, $3 — таймаут.
wait_live_version() {
  local want="$1" url="${2:-$PROD_URL}" max="${3:-120}" t0 got
  t0="$(date +%s)"
  info "проверяю живой URL ($url): ожидаю v$want"
  while :; do
    got="$(fetch_live_version "$url")"
    if [ "$got" = "$want" ]; then ok "живой URL отдаёт v$want"; return 0; fi
    if [ $(( $(date +%s) - t0 )) -ge "$max" ]; then
      soft_fail "на живом URL не появилась v$want за ${max}s (сейчас: ${got:-нет ответа})"
      return 1
    fi
    sleep 3
  done
}

# meta.json тестового контура (JSON одной строкой). Пусто, если не открылся.
fetch_test_meta() {
  python3 -c '
import sys, time, urllib.request
url = sys.argv[1] + "meta.json?_=" + str(int(time.time() * 1000))
try:
    print(urllib.request.urlopen(url, timeout=30).read().decode("utf-8", "replace"), end="")
except Exception:
    sys.exit(0)
' "$TEST_URL"
}

test_meta_field() {
  local field="$1"
  fetch_test_meta | python3 -c '
import json, sys
field = sys.argv[1]
try:
    d = json.load(sys.stdin)
    print(d.get(field, ""), end="")
except Exception:
    pass
' "$field"
}

# ---- VPS: тест и прод -------------------------------------------------------

deploy_test() {
  local stage="$1" sha="$2" ver="$3"
  local rid="${sha:0:12}-$(date +%Y%m%d%H%M%S)"
  local dest="$TEST_ROOT/releases/$rid"
  info "выкладываю тестовую сборку v$ver ($sha) → $dest"
  remote_put_tree "$stage" "$dest"
  remote_switch_link "$dest" "$TEST_ROOT/current"
  ok "тестовый контур переключён"
}

# Выложить релиз в прод и переключить прод-сайт и бота. Путь версии уникален.
deploy_prod() {
  local stage="$1" ver="$2"
  local dest="$PROD_ROOT/releases/v$ver"
  info "выкладываю релиз v$ver → $dest"
  remote_put_tree "$stage" "$dest"
  remote_switch_link "$dest" "$PROD_ROOT/current"
  remote_switch_link "$dest/bot" "$BOT_ROOT/current"
  ok "прод-сайт и каталог бота переключены на $dest"
}

# Проверить, что боевой бот жив и в журнале нет явных ошибок за последние секунды.
bot_verify() {
  local max="${1:-30}" t0
  t0="$(date +%s)"
  info "проверяю боевого бота (systemd)"
  while :; do
    if remote "systemctl is-active --quiet pravomin-bot"; then
      local bad
      bad="$(remote "journalctl -u pravomin-bot --since '2 minutes ago' --no-pager 2>/dev/null | grep -E 'Traceback|409' | tail -3" || true)"
      if [ -z "$bad" ]; then
        ok "pravomin-bot активен, ошибок старта нет"
        return 0
      fi
      soft_fail "в журнале бота есть ошибки: $bad"
      return 1
    fi
    if [ $(( $(date +%s) - t0 )) -ge "$max" ]; then
      soft_fail "pravomin-bot не активен за ${max}s"
      return 1
    fi
    sleep 2
  done
}

restart_bot() {
  info "перезапускаю боевого бота"
  remote "systemctl restart pravomin-bot"
  bot_verify 30
}

# Список релизов на сервере (новые сверху).
server_releases() {
  remote "ls -1 '$PROD_ROOT/releases' 2>/dev/null | sort -V -r"
}

# Текущая версия прод-каталога на сервере (по симлинку).
server_current_release() {
  remote "basename \"\$(readlink -f '$PROD_ROOT/current')\" 2>/dev/null" || true
}

# Откатить прод на уже выложенную версию (только сервер, без git-истории).
rollback_server() {
  local ver="$1"
  [ -n "$ver" ] || die "нужна версия для отката"
  case "$ver" in
    v*) dir="$ver" ;;
    *)  dir="v$ver" ;;
  esac
  remote "test -d '$PROD_ROOT/releases/$dir'" || die "на сервере нет релиза $dir"
  remote_switch_link "$PROD_ROOT/releases/$dir" "$PROD_ROOT/current"
  remote_switch_link "$PROD_ROOT/releases/$dir/bot" "$BOT_ROOT/current"
  ok "прод-файлы переключены на $dir"
  restart_bot || true
}

# Release-теги, новые сверху.
release_tags() {
  ensure_rel_wt
  git -C "$REL_WT" fetch -q --tags origin 2>/dev/null || true
  git -C "$REL_WT" tag -l 'v*' --sort=-v:refname
}
