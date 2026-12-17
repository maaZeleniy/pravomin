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
#   /srv/pravomin/prod/releases/vX.Y.Z/        — релизные артефакты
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
SSH_OPTS=(-p "$SSH_PORT" -o BatchMode=yes -o ConnectTimeout=20
          -o ControlMaster=no -o ControlPath=none)
PROD_ROOT="/srv/pravomin/prod"
TEST_ROOT="/srv/pravomin/test"
BOT_ROOT="/srv/pravomin/bot"

die()  { echo "✗ $*" >&2; exit 1; }
soft_fail() { echo "✗ $*" >&2; return 1; }
info() { echo "▸ $*"; }
ok()   { echo "✓ $*"; }

CLEANUP_PATHS=()

cleanup_deploy() {
  local p
  for p in "${CLEANUP_PATHS[@]}"; do
    [ -n "$p" ] && rm -rf "$p" 2>/dev/null || true
  done
}

install_cleanup_trap() {
  trap cleanup_deploy EXIT
}

# Зарегистрировать временный путь, который нужно удалить на выходе.
add_cleanup_path() {
  CLEANUP_PATHS+=("$1")
  install_cleanup_trap
}

repo_slug() {
  local u; u="$(git remote get-url origin)"
  echo "$u" | sed -E 's#.*github\.com[:/]##; s#\.git$##'
}

# Не давать двум публикациям идти одновременно.
take_deploy_lock() {
  if [ "${PRAVOMIN_LOCK_HELD:-0}" = "1" ]; then
    return 0
  fi
  local lock="${TMPDIR:-/tmp}/pravomin-deploy.lock"
  exec 9>"$lock" || die "не удалось открыть lock-файл $lock"
  flock -n 9 || die "уже идёт другая публикация ($lock) — дождись её завершения"
  export PRAVOMIN_LOCK_HELD=1
}

# Проверить, что локальный main — ровно опубликованный origin/main.
require_published_main() {
  local local_sha remote_sha
  git fetch -q origin main || return 1
  local_sha="$(git rev-parse HEAD)"
  remote_sha="$(git rev-parse origin/main)"
  if [ "$local_sha" != "$remote_sha" ]; then
    soft_fail "main ($local_sha) не равен origin/main ($remote_sha) — сначала запушь main"
    return 1
  fi
  return 0
}

remote() {
  ssh "${SSH_OPTS[@]}" "$SSH_TARGET" "$@"
}

# Повтор только для чтения и заведомо идемпотентных операций.
# Действия с неизвестным результатом (перезапуск, финальный mv) не повторяем.
remote_retry() {
  local attempt=1 rc
  while [ "$attempt" -le 3 ]; do
    if remote "$@"; then
      return 0
    else
      rc=$?
    fi
    if [ "$rc" -eq 255 ] && [ "$attempt" -lt 3 ]; then
      sleep 2
      attempt=$((attempt + 1))
      continue
    fi
    return "$rc"
  done
  return 255
}

# Загрузить tar-файл по ssh с повтором (stdin для каждой попытки открывается заново).
remote_tar() {
  local file="$1" cmd="$2" attempt=1 rc
  while [ "$attempt" -le 3 ]; do
    if ssh "${SSH_OPTS[@]}" "$SSH_TARGET" "$cmd" < "$file"; then
      return 0
    else
      rc=$?
    fi
    if [ "$rc" -eq 255 ] && [ "$attempt" -lt 3 ]; then
      sleep 2
      attempt=$((attempt + 1))
      continue
    fi
    return "$rc"
  done
  return 255
}

# Положить каталог на VPS: сначала во временный путь, затем атомарно в целевой.
# Целевой путь не должен существовать.
remote_put_tree() {
  local src="$1" dest="$2" tmp tarfile
  case "$dest" in
    /srv/pravomin/*) ;;
    *) soft_fail "отказ: путь вне /srv/pravomin/: $dest"; return 1 ;;
  esac
  if [ ! -d "$src" ]; then
    soft_fail "нет локального каталога для выгрузки: $src"
    return 1
  fi
  tmp="${dest}.incoming.$$"
  if ! remote_retry "set -e; test ! -e '$dest'; mkdir -p '$tmp'"; then
    soft_fail "не удалось подготовить каталог на сервере: $dest"
    return 1
  fi
  tarfile="$(mktemp)"
  add_cleanup_path "$tarfile"
  if ! tar -C "$src" -cf "$tarfile" .; then
    rm -f "$tarfile"
    remote_retry "rm -rf '$tmp'" >/dev/null 2>&1 || true
    soft_fail "не удалось собрать архив $src"
    return 1
  fi
  if ! remote_tar "$tarfile" "set -e; tar -xf - -C '$tmp'"; then
    rm -f "$tarfile"
    remote_retry "rm -rf '$tmp'" >/dev/null 2>&1 || true
    soft_fail "не удалось выгрузить $src"
    return 1
  fi
  rm -f "$tarfile"
  if ! remote "set -e; chmod -R a+rX '$tmp'; mv -T '$tmp' '$dest'"; then
    remote_retry "rm -rf '$tmp'" >/dev/null 2>&1 || true
    soft_fail "не удалось атомарно включить $dest"
    return 1
  fi
  return 0
}

# Атомарно переключить симлинк через временное имя.
remote_switch_link() {
  local target="$1" link="$2"
  case "$link" in
    /srv/pravomin/*) ;;
    *) soft_fail "отказ: симлинк вне /srv/pravomin/: $link"; return 1 ;;
  esac
  case "$target" in
    /srv/pravomin/*) ;;
    *) soft_fail "отказ: цель симлинка вне /srv/pravomin/: $target"; return 1 ;;
  esac
  if ! remote_retry "set -e; ln -sfn '$target' '$link.next'; mv -Tf '$link.next' '$link'"; then
    soft_fail "не удалось переключить симлинк $link"
    return 1
  fi
  return 0
}

# Рабочая копия release-ветки. Создаётся один раз.
ensure_rel_wt() {
  if [ ! -e "$REL_WT/.git" ]; then
    info "создаю worktree release → $REL_WT"
    git worktree add --force "$REL_WT" release >/dev/null || return 1
  fi
  return 0
}

# Привести release-ветку к origin (любая ошибка — явный отказ).
release_sync() {
  ensure_rel_wt || { soft_fail "не удалось создать worktree release"; return 1; }
  git -C "$REL_WT" fetch -q --tags origin || { soft_fail "не удалось получить origin"; return 1; }
  git -C "$REL_WT" checkout -q release || { soft_fail "не удалось перейти на release"; return 1; }
  git -C "$REL_WT" reset -q --hard origin/release || { soft_fail "не удалось сбросить release к origin/release"; return 1; }
  if [ "$(git -C "$REL_WT" rev-parse --abbrev-ref HEAD)" != "release" ]; then
    soft_fail "worktree release не на ветке release"
    return 1
  fi
  return 0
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

# ---- VPS: тест и прод -------------------------------------------------------

deploy_test() {
  local stage="$1" sha="$2" ver="$3" rid dest
  rid="${sha:0:12}-$(date +%Y%m%d%H%M%S)"
  dest="$TEST_ROOT/releases/$rid"
  info "выкладываю тестовую сборку v$ver ($sha) → $dest"
  remote_put_tree "$stage" "$dest" || return 1
  remote_switch_link "$dest" "$TEST_ROOT/current" || return 1
  ok "тестовый контур переключён"
  return 0
}

# Выложить релиз в прод и переключить прод-сайт и бота. Путь версии уникален.
deploy_prod() {
  local stage="$1" ver="$2" dest
  dest="$PROD_ROOT/releases/v$ver"
  info "выкладываю релиз v$ver → $dest"
  remote_retry "mkdir -p '$BOT_ROOT'" || return 1
  remote_put_tree "$stage" "$dest" || return 1
  remote_switch_link "$dest" "$PROD_ROOT/current" || return 1
  remote_switch_link "$dest/bot" "$BOT_ROOT/current" || return 1
  ok "прод-сайт и каталог бота переключены на $dest"
  return 0
}

# Проверить, что боевой бот жив и в журнале после рестарта нет явных ошибок.
bot_verify() {
  local since="${1:-}" max="${2:-30}" t0 out
  [ -n "$since" ] || { soft_fail "bot_verify: не передано время старта"; return 1; }
  t0="$(date +%s)"
  info "проверяю боевого бота (systemd)"
  while :; do
    if remote_retry "systemctl is-active --quiet pravomin-bot"; then
      if ! out="$(remote_retry "journalctl -u pravomin-bot --since '$since' --no-pager 2>&1")"; then
        soft_fail "не удалось прочитать журнал бота"
        return 1
      fi
      if printf '%s\n' "$out" | grep -Eq "Traceback|dispatch error|loop error|'http': 409"; then
        soft_fail "в журнале бота после запуска есть ошибки"
        printf '%s\n' "$out" | grep -E "Traceback|dispatch error|loop error|'http': 409" | tail -3 >&2
        return 1
      fi
      ok "pravomin-bot активен, ошибок запуска нет"
      return 0
    fi
    if [ $(( $(date +%s) - t0 )) -ge "$max" ]; then
      soft_fail "pravomin-bot не активен за ${max}s"
      return 1
    fi
    sleep 2
  done
}

restart_bot() {
  local since
  info "перезапускаю боевого бота"
  since="$(remote_retry "date '+%Y-%m-%d %H:%M:%S'")" || { soft_fail "не удалось узнать время на сервере"; return 1; }
  sleep 1
  remote "systemctl restart pravomin-bot" || { soft_fail "systemctl restart pravomin-bot не выполнен"; return 1; }
  sleep 5
  bot_verify "$since" 30 || return 1
  return 0
}

# Перезапустить постоянного тестового бота (если он установлен на сервере).
restart_test_bot() {
  local since out
  if ! remote_retry "systemctl cat pravomin-bot-test.service >/dev/null 2>&1"; then
    info "постоянный тестовый бот на сервере не установлен — пропускаю"
    return 0
  fi
  info "перезапускаю тестового бота"
  since="$(remote_retry "date '+%Y-%m-%d %H:%M:%S'")" || { soft_fail "не удалось узнать время на сервере"; return 1; }
  sleep 1
  remote "systemctl restart pravomin-bot-test" || { soft_fail "systemctl restart pravomin-bot-test не выполнен"; return 1; }
  sleep 5
  if ! remote_retry "systemctl is-active --quiet pravomin-bot-test"; then
    soft_fail "тестовый бот не активен"
    return 1
  fi
  if ! out="$(remote_retry "journalctl -u pravomin-bot-test --since '$since' --no-pager 2>&1")"; then
    soft_fail "не удалось прочитать журнал тестового бота"
    return 1
  fi
  if printf '%s\n' "$out" | grep -Eq "Traceback|dispatch error|loop error|Unauthorized|'http': 401|Network is unreachable"; then
    soft_fail "в журнале тестового бота есть ошибки"
    printf '%s\n' "$out" | grep -E "Traceback|dispatch error|loop error|Unauthorized|'http': 401|Network is unreachable" | tail -3 >&2
    return 1
  fi
  ok "тестовый бот активен, ошибок запуска нет"
  return 0
}

# Список релизов на сервере (новые сверху).
server_releases() {
  remote_retry "ls -1 '$PROD_ROOT/releases' 2>/dev/null | sort -V -r" || return 1
}

# Текущая версия прод-каталога на сервере (по симлинку). Ошибка SSH = ошибка.
server_current_release() {
  local out
  out="$(remote_retry "readlink -f '$PROD_ROOT/current'")" || return 1
  [ -n "$out" ] || return 1
  remote_retry "test -e '$PROD_ROOT/current'" || return 1
  basename "$out"
}

# Откатить прод на уже выложенную версию (только сервер, без git-истории).
rollback_server() {
  local ver="$1" dir
  case "$ver" in
    v*) dir="$ver" ;;
    *)  dir="v$ver" ;;
  esac
  if [[ ! "$dir" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    soft_fail "некорректная версия для отката: $ver"
    return 1
  fi
  if ! remote_retry "test -f '$PROD_ROOT/releases/$dir/bot/bot_gh.py' && test -f '$PROD_ROOT/releases/$dir/VERSION'"; then
    soft_fail "на сервере нет полного релиза $dir"
    return 1
  fi
  remote_switch_link "$PROD_ROOT/releases/$dir" "$PROD_ROOT/current" || return 1
  remote_switch_link "$PROD_ROOT/releases/$dir/bot" "$BOT_ROOT/current" || return 1
  ok "прод-файлы переключены на $dir"
  restart_bot || return 1
  return 0
}

# Release-теги, новые сверху.
release_tags() {
  ensure_rel_wt || return 1
  git -C "$REL_WT" fetch -q --tags origin 2>/dev/null || true
  git -C "$REL_WT" tag -l 'v*' --sort=-v:refname
}
