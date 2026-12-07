#!/usr/bin/env bash
# Общие функции релизных скриптов. Подключается через source, сама ничего не делает.
#
# Модель веток:
#   main    — исходники и разработка. Пуши сюда ничего не публикуют:
#             GitHub Pages отдаёт ветку release, бот запускается из release.
#   release — только собранные артефакты (index.html, bot/*, preview/).
#             Обновляется ТОЛЬКО скриптами preview.sh / release.sh / rollback.sh.
#
# Публикация всегда идёт через отдельную рабочую копию release-ветки:
#   ../pravomin-release  (git worktree)

set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"

REL_WT="${PRAVOMIN_RELEASE_WT:-$(cd "$REPO/.." && pwd)/pravomin-release}"
PAGES_URL="https://maazeleniy.github.io/pravomin/"
PREVIEW_URL="https://maazeleniy.github.io/pravomin/preview/"

die()  { echo "✗ $*" >&2; exit 1; }
soft_fail() { echo "✗ $*" >&2; return 1; }
info() { echo "▸ $*"; }
ok()   { echo "✓ $*"; }

repo_slug() {
  local u; u="$(git remote get-url origin)"
  echo "$u" | sed -E 's#.*github\.com[:/]([^/]+/[^/]+?)(\.git)?$#\1#'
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

# Разложить dist/ в рабочую копию release: там остаются ТОЛЬКО артефакты,
# каталог preview/ сохраняется от прошлой публикации.
stage_dist() {
  local wt="$REL_WT" keep
  keep="$(mktemp -d)"
  [ -d "$wt/preview" ] && cp -a "$wt/preview" "$keep/"
  ( cd "$wt" && git clean -fdxq && git rm -rq --ignore-unmatch . ) >/dev/null 2>&1 || true
  find "$wt" -mindepth 1 -maxdepth 1 ! -name .git -exec rm -rf {} + 2>/dev/null || true
  cp -a "$REPO/dist/." "$wt/"
  if [ -d "$keep/preview" ]; then
    rm -rf "$wt/preview"
    cp -a "$keep/preview" "$wt/preview"
  fi
  rm -rf "$keep"
}

# Закоммитить release-ветку (без пуша). $1 — сообщение. Возвращает 1, если нечего коммитить.
commit_release() {
  local msg="$1"
  ( cd "$REL_WT" && git add -A && git commit -q -m "$msg" ) && return 0
  return 1
}

# Дождаться, пока GitHub Pages соберёт последний пуш. $1 — таймаут, сек.
pages_wait() {
  local max="${1:-360}" t0 slug json status
  slug="$(repo_slug)"
  t0="$(date +%s)"
  info "жду сборку GitHub Pages (до ${max}s)…"
  while :; do
    json="$(gh api "repos/$slug/pages/builds/latest" 2>/dev/null || echo '{}')"
    status="$(printf '%s' "$json" | python3 -c \
      'import json,sys;print(json.load(sys.stdin).get("status",""))' 2>/dev/null || true)"
    case "$status" in
      built)   ok "Pages собран"; return 0 ;;
      errored) soft_fail "GitHub Pages: ошибка сборки (репозиторий → Settings → Pages)"; return 1 ;;
    esac
    if [ $(( $(date +%s) - t0 )) -ge "$max" ]; then
      soft_fail "Pages не собрался за ${max}s (статус: ${status:-нет ответа})"; return 1
    fi
    sleep 10
  done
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
  local want="$1" url="${2:-$PAGES_URL}" max="${3:-480}" t0 got
  t0="$(date +%s)"
  info "проверяю живой URL ($url): ожидаю v$want"
  while :; do
    got="$(fetch_live_version "$url")"
    if [ "$got" = "$want" ]; then ok "в проде v$want"; return 0; fi
    if [ $(( $(date +%s) - t0 )) -ge "$max" ]; then
      soft_fail "в проде не появилась v$want за ${max}s (сейчас: ${got:-нет ответа})"
      return 1
    fi
    sleep 10
  done
}

# ---- бот ------------------------------------------------------------------

bot_active_runs() {
  local slug; slug="$(repo_slug)"
  gh run list --repo "$slug" --workflow bot.yml --limit 10 \
    --json databaseId,status --jq \
    '.[] | select(.status=="in_progress" or .status=="queued" or .status=="pending") | .databaseId' 2>/dev/null || true
}

# Отменить текущий прогон бота (релиз перезапускает его на новом коде).
bot_cancel_active() {
  local ids id t0; ids="$(bot_active_runs)"
  if [ -z "$ids" ]; then info "активных прогонов бота нет"; return 0; fi
  for id in $ids; do
    info "отменяю прогон бота $id (релиз перезапустит его на новом коде)"
    gh run cancel "$id" --repo "$(repo_slug)" >/dev/null 2>&1 || true
  done
  t0="$(date +%s)"
  while [ -n "$(bot_active_runs)" ]; do
    [ $(( $(date +%s) - t0 )) -ge 120 ] && { info "прогоны не отменились за 120s, продолжаю"; return 0; }
    sleep 5
  done
}

# Запустить бота на свежем release и проверить, что он живой.
# Успех = smoke-шаг завершился успешно (бот прожил 90 секунд и не упал).
bot_canary() {
  local slug t0 id run_status jobs_json verdict
  slug="$(repo_slug)"
  bot_cancel_active
  info "запускаю бота на релизном коде"
  gh workflow run bot.yml --repo "$slug" >/dev/null
  t0="$(date +%s)"; id=""
  while [ -z "$id" ] || [ "$id" = "None" ]; do
    id="$(gh run list --repo "$slug" --workflow bot.yml --limit 1 \
          --json databaseId --jq '.[0].databaseId' 2>/dev/null || true)"
    if [ $(( $(date +%s) - t0 )) -ge 180 ]; then
      soft_fail "новый прогон бота не появился за 180s"; return 1
    fi
    [ -n "$id" ] && [ "$id" != "None" ] && break
    sleep 8
  done
  info "прогон бота $id, жду smoke-шага (бот должен прожить 90 секунд)…"
  t0="$(date +%s)"
  while :; do
    jobs_json="$(gh api "repos/$slug/actions/runs/$id/jobs" 2>/dev/null || echo '{"jobs":[]}')"
    verdict="$(printf '%s' "$jobs_json" | python3 -c '
import json, sys
d = json.load(sys.stdin)
for job in d.get("jobs", []):
    for s in job.get("steps", []):
        if "Smoke" in (s.get("name") or "") and s.get("conclusion"):
            print("SMOKE_" + str(s["conclusion"]).upper()); sys.exit(0)
    if job.get("conclusion"):
        print("JOB_" + str(job["conclusion"]).upper()); sys.exit(0)
print("WAIT")
' 2>/dev/null || echo 'WAIT')"
    case "$verdict" in
      SMOKE_SUCCESS) ok "бот стартовал на релизном коде"; return 0 ;;
      SMOKE_FAILURE|SMOKE_CANCELLED|JOB_FAILURE|JOB_CANCELLED|JOB_TIMED_OUT|JOB_STARTUP_FAILURE)
        echo "✗ бот не стартовал ($verdict); лог: gh run view $id --repo $slug --log" >&2
        return 1 ;;
    esac
    [ $(( $(date +%s) - t0 )) -ge 600 ] && { echo "✗ smoke бота не завершился за 600s" >&2; return 1; }
    sleep 12
  done
}

# ---- откат ----------------------------------------------------------------

# Откатить release-ветку на указанный ref (тег/коммит) и перезапустить всё.
rollback_to() {
  local ref="$1" want
  [ -n "$ref" ] || die "нужен ref для отката"
  release_sync
  git -C "$REL_WT" reset -q --hard "$ref"
  info "откатываю release → $ref ($(git -C "$REL_WT" rev-parse --short HEAD))"
  git -C "$REL_WT" push -q -f origin release
  pages_wait 360 || true
  want="$(git -C "$REL_WT" show HEAD:VERSION 2>/dev/null | tr -d '[:space:]' || true)"
  [ -n "$want" ] && wait_live_version "$want" "$PAGES_URL" 480 || true
  bot_canary || true
  ok "откат выполнен: v${want:-?}"
}

# Release-теги, новые сверху.
release_tags() {
  ensure_rel_wt
  git -C "$REL_WT" fetch -q --tags origin 2>/dev/null || true
  git -C "$REL_WT" tag -l 'v*' --sort=-v:refname
}
