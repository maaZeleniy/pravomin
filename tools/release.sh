#!/usr/bin/env bash
# Строгий выпуск «Кодекса офицера».
#
#   1) Подготовка и тест:
#        tools/release.sh prepare X.Y.Z "пункт1; пункт2"
#      Поднимает версию и CHANGELOG, коммитит в main, пушит и публикует
#      точную сборку этого SHA на https://test.kodeks.svodvs.ru/.
#      Дальше владелец проверяет тестовый контур и говорит «да».
#
#   2) Выпуск в прод (только после личной приёмки):
#        tools/release.sh ship X.Y.Z --approve
#      Требует, чтобы тестовый контур отдавал ровно текущий опубликованный main
#      (meta.json), и только тогда собирает артефакты, ставит тег vX.Y.Z,
#      выкладывает их на https://kodeks.svodvs.ru/, перезапускает бота и
#      проверяет прод. При сбое — автоматический откат на предыдущий релиз.
set -euo pipefail
source "$(dirname "$0")/_common.sh"

usage() {
  cat >&2 <<'EOF'
Использование:
  tools/release.sh prepare X.Y.Z "пункт1; пункт2; пункт3"
  tools/release.sh ship X.Y.Z --approve
EOF
  exit 2
}

bump_version() {
  local new="$1" notes="$2"
  python3 - "$new" "$notes" <<'PY'
import datetime, json, re, sys

new, notes = sys.argv[1], sys.argv[2]
items = [x.strip() for x in notes.split(";") if x.strip()] or ["Обновление"]
today = datetime.date.today().isoformat()

open("VERSION", "w").write(new)

try:
    pkg = json.load(open("package.json", encoding="utf-8"))
    pkg["version"] = new
    open("package.json", "w", encoding="utf-8").write(
        json.dumps(pkg, ensure_ascii=False, indent=2) + "\n")
except Exception:
    pass

p = "app/index.html"
s = open(p, encoding="utf-8").read()
s2 = re.sub(r"var APP_VERSION = '[^']+';", "var APP_VERSION = '%s';" % new, s, count=1)
assert s2 != s, "APP_VERSION не найден в app/index.html"
m = re.search(r"\n  var CHANGELOG = \[\n", s2)
assert m, "CHANGELOG[] в приложении не найден"
item_lines = ",\n".join("      '%s'" % i.replace("'", "\\'") for i in items)
entry = "    {v:'%s', d:'%s', items:[\n%s]},\n" % (new, today, item_lines)
s2 = s2[:m.end()] + entry + s2[m.end():]
open(p, "w", encoding="utf-8").write(s2)

entry = "\n## %s — %s\n" % (new, today) + "".join("- %s\n" % i for i in items)
t = open("CHANGELOG.md", encoding="utf-8").read()
if not t.startswith("# Changelog"):
    t = "# Changelog\n" + t
t = t.replace("# Changelog\n", "# Changelog\n" + entry, 1)
open("CHANGELOG.md", "w", encoding="utf-8").write(t)
print("версия и changelog обновлены:", new)
PY
}

release_notes() {
  local ver="$1"
  python3 - "$ver" <<'PY'
import re, sys
ver = sys.argv[1]
text = open("CHANGELOG.md", encoding="utf-8").read()
m = re.search(r"^## %s\b[^\n]*\n(.*?)(?=^## |\Z)" % re.escape(ver), text, re.M | re.S)
print((m.group(1).strip() if m else "Обновление"))
PY
}

MODE="${1:-}"
case "$MODE" in
  prepare)
    NEW="${2:-}"
    NOTES="${3:-}"
    [ -n "$NEW" ] && [ -n "$NOTES" ] || usage
    [[ "$NEW" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "версия должна быть вида X.Y.Z, получено: $NEW"

    [ "$(git rev-parse --abbrev-ref HEAD)" = "main" ] || die "подготовка релиза — только с ветки main"
    if ! git diff --quiet || ! git diff --cached --quiet; then
      die "в рабочей копии есть незакоммиченные изменения — сначала закоммить их"
    fi
    require_published_main || die "main не совпадает с origin/main"
    if [ -n "$(git ls-remote --tags origin "refs/tags/v$NEW")" ]; then
      die "тег v$NEW уже существует на origin — выбери следующий номер"
    fi
    take_deploy_lock

    CUR="$(tr -d '[:space:]' < VERSION)"
    python3 -c '
import sys
def p(v): return tuple(int(x) for x in v.split("."))
if p(sys.argv[2]) <= p(sys.argv[1]):
    print("новая версия (%s) должна быть больше текущей (%s)" % (sys.argv[2], sys.argv[1]))
    sys.exit(1)
' "$CUR" "$NEW" || die "некорректная версия"

    info "подготовка релиза: v$CUR → v$NEW"
    bump_version "$NEW" "$NOTES"

    info "шаг 1/4: полный гейт"
    if ! bash tools/check.sh; then
      git checkout -- VERSION package.json CHANGELOG.md app/index.html 2>/dev/null || true
      die "гейт не пройден — правки версии отменены"
    fi

    info "шаг 2/4: коммит и пуш main"
    git add VERSION package.json CHANGELOG.md app/index.html
    git commit -qm "release v$NEW"
    MAIN_SHA="$(git rev-parse HEAD)"
    if ! git push -q origin main; then
      die "не удалось запушить main; коммит v$NEW остался локально"
    fi
    ok "main: v$NEW ($MAIN_SHA)"

    info "шаг 3/4: тестовая сборка этого же коммита"
    bash tools/preview.sh

    echo
    ok "РЕЛИЗ-КАНДИДАТ v$NEW ГОТОВ К ПРОВЕРКЕ"
    echo "   тест: $TEST_URL"
    echo "   SHA:  $MAIN_SHA"
    echo "   Владелец проверяет тестовый контур и говорит «да»; после этого:"
    echo "   tools/release.sh ship $NEW --approve"
    ;;

  ship)
    NEW="${2:-}"
    shift 2 || true
    [ -n "$NEW" ] || usage
    [[ "$NEW" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "версия должна быть вида X.Y.Z, получено: $NEW"

    APPROVED=0
    for arg in "$@"; do
      case "$arg" in
        --approve) APPROVED=1 ;;
        *) die "неизвестный аргумент: $arg" ;;
      esac
    done
    if [ "$APPROVED" != "1" ] || [ "$#" != "1" ]; then
      die "прод-выпуск требует явного --approve после личной приёмки владельцем"
    fi

    take_deploy_lock
    [ "$(git rev-parse --abbrev-ref HEAD)" = "main" ] || die "выпуск — только с ветки main"
    if ! git diff --quiet || ! git diff --cached --quiet; then
      die "в рабочей копии есть незакоммиченные изменения"
    fi
    require_published_main || die "main не совпадает с origin/main — выпуск остановлен"

    VER="$(tr -d '[:space:]' < VERSION)"
    [ "$VER" = "$NEW" ] || die "VERSION=$VER, а выпускаем $NEW — подготовь релиз через prepare"
    MAIN_SHA="$(git rev-parse HEAD)"
    SHORT="$(git rev-parse --short HEAD)"

    release_sync || die "не удалось синхронизировать release"
    if git -C "$REL_WT" rev-parse -q --verify "refs/tags/v$NEW" >/dev/null 2>&1; then
      die "тег v$NEW уже существует — версия уже выпускалась"
    fi
    PREV_SERVER="$(server_current_release)" || die "не удалось определить текущий релиз на сервере — отказ"
    [ -n "$PREV_SERVER" ] || die "на сервере не найден текущий релиз — отказ"
    NEW_DIR="$PROD_ROOT/releases/v$NEW"
    if remote_retry "test -e '$NEW_DIR'"; then
      die "каталог релиза v$NEW уже есть на сервере — выбери следующий номер или разберись вручную"
    fi

    # Проверяем, что тестовый контур — это ровно текущий main.
    info "сверяю тестовый контур с main ($SHORT)"
    META_JSON="$(fetch_test_meta)"
    [ -n "$META_JSON" ] || die "тестовый контур не отдаёт meta.json"
    TEST_SHA="$(printf '%s' "$META_JSON" | python3 -c 'import json,sys;print(json.load(sys.stdin).get("sha",""))')"
    TEST_VER="$(printf '%s' "$META_JSON" | python3 -c 'import json,sys;print(json.load(sys.stdin).get("version",""))')"
    [ "$TEST_SHA" = "$MAIN_SHA" ] || die "тест не соответствует main: тест=$TEST_SHA main=$MAIN_SHA — перепубликуй тест"
    [ "$TEST_VER" = "$NEW" ] || die "тест отдаёт версию $TEST_VER, а выпускаем $NEW"
    python3 - "$TEST_URL" <<'PY' || die "тестовая сборка без флага превью или недоступна"
import sys, time, urllib.request
url = sys.argv[1]
body = urllib.request.urlopen(url + "?_=" + str(int(time.time() * 1000)), timeout=30).read().decode("utf-8", "replace")
sys.exit(0 if "__PREVIEW__" in body else 1)
PY
    ok "тест подтверждён: v$NEW, sha $MAIN_SHA"

    info "полный гейт перед продом"
    bash tools/check.sh || die "гейт не пройден — в прод не публикую"
    if [ "$(git rev-parse HEAD)" != "$MAIN_SHA" ] || ! git diff --quiet || ! git diff --cached --quiet; then
      die "состав main изменился во время релиза — выпуск остановлен"
    fi
    bash tools/build.sh >/dev/null

    # ---- артефакты: локальный release + тег, пока без пуша ------------------
    info "собираю артефакты релиза в release"
    PREV_REL="$(git -C "$REL_WT" rev-parse HEAD)"
    PREV_REL_VER="$(git -C "$REL_WT" show HEAD:VERSION 2>/dev/null | tr -d '[:space:]' || echo '?')"
    stage_dist
    commit_release "release v$NEW from main@$SHORT" || die "в release нечего публиковать"
    git -C "$REL_WT" tag "v$NEW"

    STAGE="$(mktemp -d)"
    add_cleanup_path "$STAGE"
    cp dist/index.html "$STAGE/index.html"
    cp dist/VERSION "$STAGE/VERSION"
    cp dist/CHANGELOG.md "$STAGE/CHANGELOG.md"
    cp -a dist/bot "$STAGE/bot"
    python3 - "$NEW" "$MAIN_SHA" > "$STAGE/meta.json" <<'PY'
import datetime, json, sys
ver, sha = sys.argv[1], sys.argv[2]
print(json.dumps({
    "version": ver,
    "sha": sha,
    "tag": "v" + ver,
    "built": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
}, ensure_ascii=False))
PY

    rollback_after_fail() {
      local reason="$1"
      local cur=""
      echo
      info "АВТООТКАТ ($reason): возвращаю прод на $PREV_SERVER"
      if remote_switch_link "$PROD_ROOT/releases/$PREV_SERVER" "$PROD_ROOT/current"; then
        if remote_retry "test -d '$PROD_ROOT/releases/$PREV_SERVER/bot'"; then
          remote_switch_link "$PROD_ROOT/releases/$PREV_SERVER/bot" "$BOT_ROOT/current" || true
        fi
        restart_bot >/dev/null 2>&1 || info "бот после отката не подтвердился — проверь журнал"
        cur="$(remote_retry "readlink -f '$PROD_ROOT/current'")" || cur=""
        if [ "$cur" != "$NEW_DIR" ] && remote_retry "test -d '$NEW_DIR'"; then
          remote_retry "rm -rf '$NEW_DIR'" || info "не удалось убрать новый каталог $NEW_DIR — проверь вручную"
        fi
      else
        echo "✗ откат сервера не удался — сайт может остаться на новом релизе" >&2
      fi
      git -C "$REL_WT" reset -q --hard "$PREV_REL" || true
      git -C "$REL_WT" tag -d "v$NEW" >/dev/null 2>&1 || true
      die "релиз v$NEW НЕ выпущен; прод на v$PREV_REL_VER"
    }

    # ---- выкладка на VPS (пока release-ветка и тег только локальные) -------
    if ! deploy_prod "$STAGE" "$NEW"; then rollback_after_fail "выкладка на VPS"; fi
    if ! wait_live_version "$NEW" "$PROD_URL" 60; then rollback_after_fail "живой сайт не отдал новую версию"; fi
    if ! restart_bot; then rollback_after_fail "бот не поднялся"; fi

    # ---- публикация release и тега одной атомарной операцией ----------------
    info "публикую release и тег v$NEW"
    if ! git -C "$REL_WT" push --atomic -q origin release "refs/tags/v$NEW"; then
      rollback_after_fail "не удалось запушить release/тег"
    fi

    # ---- GitHub Release -----------------------------------------------------
    info "создаю GitHub Release"
    NOTES_FILE="$(mktemp)"
    release_notes "$NEW" > "$NOTES_FILE"
    gh release create "v$NEW" --repo "$(repo_slug)" \
      --title "v$NEW" --notes-file "$NOTES_FILE" 2>&1 | tail -1 || info "GitHub Release не создан (не критично)"
    rm -f "$NOTES_FILE"

    echo
    ok "РЕЛИЗ v$NEW ОПУБЛИКОВАН"
    echo "   сайт:  $PROD_URL"
    echo "   тест:  $TEST_URL"
    echo "   бот:   @pravovs_bot (systemd pravomin-bot)"
    echo "   тег:   v$NEW, откат: tools/rollback.sh -y $PREV_SERVER"
    ;;

  *)
    usage
    ;;
esac
