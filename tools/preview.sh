#!/usr/bin/env bash
# Опубликовать ТЕСТОВУЮ сборку текущего main на https://test.kodeks.svodvs.ru/
#
# Только чистый main. Полный гейт обязателен. Коммит фиксируется в meta.json:
# по нему tools/release.sh проверяет, что в прод уходит именно проверенный SHA.
# Прод не затрагивается, запись в Supabase в тестовой сборке выключена.
#
# Использование: tools/preview.sh
set -euo pipefail
source "$(dirname "$0")/_common.sh"

take_deploy_lock
[ "$(git rev-parse --abbrev-ref HEAD)" = "main" ] || die "тестовая сборка делается только с ветки main"
if ! git diff --quiet || ! git diff --cached --quiet; then
  die "в рабочей копии есть незакоммиченные изменения — сначала закоммить их"
fi
require_published_main || die "main не совпадает с origin/main — тест не публикую"

VER="$(tr -d '[:space:]' < VERSION)"
SHA="$(git rev-parse HEAD)"
SHORT="$(git rev-parse --short HEAD)"

info "гейт перед тестовой сборкой"
bash tools/check.sh || die "гейт не пройден — тест не публикую"
if [ "$(git rev-parse HEAD)" != "$SHA" ] || ! git diff --quiet || ! git diff --cached --quiet; then
  die "состав main изменился во время тестовой сборки — повтори"
fi

info "собираю тестовую сборку v$VER ($SHORT)"
bash tools/build.sh --preview >/dev/null
[ -s dist/preview/index.html ] || die "превью-сборка не создана"

STAGE="$(mktemp -d)"
add_cleanup_path "$STAGE"
cp dist/preview/index.html "$STAGE/index.html"
cp -a dist/bot "$STAGE/bot"
printf 'User-agent: *\nDisallow: /\n' > "$STAGE/robots.txt"
python3 - "$VER" "$SHA" "$SHORT" > "$STAGE/meta.json" <<'PY'
import datetime, json, sys
ver, sha, short = sys.argv[1], sys.argv[2], sys.argv[3]
print(json.dumps({
    "version": ver,
    "sha": sha,
    "short": short,
    "built": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "dirty": False,
}, ensure_ascii=False))
PY

deploy_test "$STAGE" "$SHA" "$VER"

info "проверяю тестовый контур"
python3 - "$TEST_URL" "$SHA" "$VER" <<'PY' || die "тестовый контур не подтвердился"
import json, sys, time, urllib.request
base, sha, ver = sys.argv[1], sys.argv[2], sys.argv[3]
max_wait = 60
t0 = time.time()
last = "нет ответа"
while time.time() - t0 < max_wait:
    try:
        meta = json.loads(urllib.request.urlopen(
            base + "meta.json?_=" + str(int(time.time() * 1000)), timeout=15).read())
        html = urllib.request.urlopen(
            base + "?_=" + str(int(time.time() * 1000)), timeout=30).read().decode("utf-8", "replace")
        last = "meta.sha=%s" % meta.get("sha")
        if meta.get("sha") == sha and meta.get("version") == ver and "__PREVIEW__" in html:
            print("✓ тест отдаёт v%s, sha %s, флаг превью на месте" % (ver, sha[:7]))
            sys.exit(0)
        last = "sha=%s version=%s preview=%s" % (meta.get("sha"), meta.get("version"), "__PREVIEW__" in html)
    except Exception as e:
        last = str(e)
    time.sleep(2)
print("✗ тест не подтвердился за %ds: %s" % (max_wait, last))
sys.exit(1)
PY

if ! restart_test_bot; then
  echo "⚠ тестовый бот не подтвердился — сайт обновлён, но бота проверь/почини отдельно" >&2
fi

echo
ok "ТЕСТОВАЯ СБОРКА: $TEST_URL"
echo "   версия: v$VER, SHA: $SHA"
echo "   проверь в браузере/Telegram: категории, раунд, ответы, «Что нового», рейтинг."
echo "   прогресс тестовой сборки не смешивается с настоящим и не пишет в Supabase."
