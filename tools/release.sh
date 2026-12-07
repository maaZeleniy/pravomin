#!/usr/bin/env bash
# РЕЛИЗ В ПРОД: собрать пачку изменений из main, проверить гейтом и опубликовать
# в ветку release. Из неё GitHub Pages отдаёт мини-апп, а GitHub Actions — бота.
#
# Использование: tools/release.sh X.Y.Z "пункт1; пункт2; пункт3"
#
# Что происходит:
#   1) версия поднимается в VERSION, app/index.html, CHANGELOG.md;
#   2) полный гейт (tools/check.sh): данные, тесты бота, смоук мини-аппа, артефакты;
#   3) сборка dist/ и публикация в release-ветку + тег vX.Y.Z;
#   4) проверка живого URL и канареечный запуск бота;
#   5) при любой ошибке — автоматический откат и удаление тега.
#
# Перед релизом полезно: tools/status.sh — что накопилось, tools/preview.sh — глянуть глазами.
set -euo pipefail
source "$(dirname "$0")/_common.sh"

NEW="${1:-}"
NOTES="${2:-}"
[ -n "$NEW" ] || die 'usage: tools/release.sh X.Y.Z "пункт1; пункт2"'
[[ "$NEW" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "версия должна быть вида X.Y.Z, получено: $NEW"

CUR="$(tr -d '[:space:]' < VERSION)"
python3 -c '
import sys
def p(v): return tuple(int(x) for x in v.split("."))
if p(sys.argv[2]) <= p(sys.argv[1]):
    print("новая версия (%s) должна быть больше текущей (%s)" % (sys.argv[2], sys.argv[1]))
    sys.exit(1)
' "$CUR" "$NEW" || die "некорректная версия"

[ "$(git rev-parse --abbrev-ref HEAD)" = "main" ] || die "релиз делается только с ветки main"
if ! git diff --quiet || ! git diff --cached --quiet; then
  die "в рабочей копии есть незакоммиченные изменения — сначала закоммить их"
fi

info "релиз: v$CUR → v$NEW"

# ---- 1. поднять версию в исходниках ---------------------------------------
python3 - "$NEW" "$NOTES" <<'PY'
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

# ---- 2. гейт --------------------------------------------------------------
info "шаг 1/5: полный гейт"
if ! bash tools/check.sh; then
  # откат всех правок версии (рабочая копия была чистой до bump)
  git checkout -- . 2>/dev/null || true
  git clean -fdq dist 2>/dev/null || true
  die "гейт не пройден — релиз не публикую, правки версии отменены"
fi

# ---- 3. коммит main + публикация в release --------------------------------
info "шаг 2/5: коммит в main и публикация артефактов в release"
bash tools/build.sh >/dev/null
git add -A
git commit -qm "release v$NEW"
MAIN_FULL="$(git rev-parse HEAD)"
MAIN_SHA="$(git rev-parse --short HEAD)"

release_sync
PREV_REL="$(git -C "$REL_WT" rev-parse HEAD)"
PREV_VER="$(git -C "$REL_WT" show HEAD:VERSION 2>/dev/null | tr -d '[:space:]' || echo '?')"
stage_dist
commit_release "release v$NEW from main@$MAIN_SHA" || die "в release нечего публиковать"
git -C "$REL_WT" tag -f "v$NEW" >/dev/null
if ! git -C "$REL_WT" push -q origin release; then
  git -C "$REL_WT" tag -d "v$NEW" >/dev/null 2>&1 || true
  git reset -q --hard HEAD~1
  die "не удалось запушить release-ветку"
fi
git -C "$REL_WT" push -q -f origin "v$NEW" || true
git push -q origin main
ok "release-ветка и тег v$NEW отправлены (main@$MAIN_SHA)"

# ---- 4. проверка живого прода --------------------------------------------
info "шаг 3/5: проверяю GitHub Pages"
if ! pages_wait 420; then
  PAGES_FAILED=1
elif ! wait_live_version "$NEW" "$PAGES_URL" 480; then
  PAGES_FAILED=1
else
  PAGES_FAILED=0
fi

rollback_now() {
  echo
  info "АВТООТКАТ на v$PREV_VER ($(echo "$PREV_REL" | cut -c1-7))"
  git -C "$REL_WT" reset -q --hard "$PREV_REL"
  git -C "$REL_WT" push -q -f origin release || true
  git -C "$REL_WT" tag -d "v$NEW" >/dev/null 2>&1 || true
  git -C "$REL_WT" push -q origin ":refs/tags/v$NEW" 2>/dev/null || true
  pages_wait 360 || true
  bot_canary || true
  if [ "$(git rev-parse HEAD)" = "$MAIN_FULL" ]; then
    git reset -q --hard HEAD~1
    git push -q -f origin main || true
    info "коммит релиза в main отменён"
  fi
  echo
  die "релиз v$NEW откачен. Прод на v$PREV_VER. Разберись с ошибкой и выпусти следующий номер версии."
}

[ "$PAGES_FAILED" = "0" ] || rollback_now

# ---- 5. канарейка бота ----------------------------------------------------
info "шаг 4/5: перезапускаю бота на новом коде и жду smoke"
bot_canary || rollback_now
ok "бот жив на v$NEW"

# ---- 6. GitHub Release ----------------------------------------------------
info "шаг 5/5: GitHub Release"
NOTES_FILE="$(mktemp)"
printf '%s\n' "${NOTES:-Обновление}" | tr ';' '\n' | sed 's/^[[:space:]]*//; s/^/• /' > "$NOTES_FILE"
gh release create "v$NEW" --repo "$(repo_slug)" \
  --title "v$NEW" --notes-file "$NOTES_FILE" 2>&1 | tail -1 || info "GitHub Release не создан (не критично)"
rm -f "$NOTES_FILE"

echo
ok "РЕЛИЗ v$NEW ОПУБЛИКОВАН"
echo "   мини-апп: $PAGES_URL"
echo "   бот:      @pravovs_bot (перезапущен на v$NEW)"
echo "   тег:      v$NEW, откат: tools/rollback.sh"
