#!/usr/bin/env bash
# Полный гейт перед публикацией. Всё, что здесь падает — в прод не уходит.
# Использование: tools/check.sh   (код выхода 0 = можно публиковать)
#
# Его же гоняет CI (.github/workflows/verify.yml) на каждый пуш в main.
set -uo pipefail
cd "$(dirname "$0")/.."

FAIL=0
step() { echo; echo "== $* =="; }
ok()   { echo "✓ $*"; }
bad()  { echo "✗ $*" >&2; FAIL=1; }
run() { # run "описание" команда...
  local what="$1"; shift
  if "$@"; then ok "$what"; else bad "$what"; fi
}

VER="$(tr -d '[:space:]' < VERSION)"

step "1/8 Python: компиляция бота и утилит"
run "bot/bot_gh.py компилируется" python3 -m py_compile bot/bot_gh.py
for f in tools/*.py tests/*.py; do
  [ -f "$f" ] && run "$f компилируется" python3 -m py_compile "$f"
done

step "2/8 Проверка shell-скриптов"
for f in tools/*.sh; do run "bash -n $f" bash -n "$f"; done

step "3/8 Сборка (tools/build.sh)"
if bash tools/build.sh; then ok "сборка прошла"; else bad "сборка упала"; fi

step "4/8 Банк вопросов"
[ -f tests/validate_bank.py ] && run "validate_bank" python3 tests/validate_bank.py \
  || echo "(tests/validate_bank.py нет — пропуск)"

step "5/8 Тесты бота (unittest)"
if [ -n "$(find tests -maxdepth 1 -name 'test_*.py' -print -quit 2>/dev/null)" ]; then
  run "тесты бота" python3 -m unittest discover -s tests -p 'test_*.py'
else
  echo "(тестов бота нет — пропуск)"
fi

step "6/8 Смоук мини-аппа (jsdom)"
if [ -f tests/test_app.mjs ] && [ -d node_modules/jsdom ]; then
  run "тест мини-аппа" node tests/test_app.mjs
else
  echo "(tests/test_app.mjs или jsdom не установлены — пропуск; npm install)"
fi

step "7/8 Проверка артефактов dist/"
# собираем и превью-вариант, затем возвращаем dist в прод-состояние
if bash tools/build.sh --preview >/tmp/check_preview.log 2>&1; then ok "превью-сборка прошла"; else bad "превью-сборка упала"; fi
python3 - "$VER" <<'ART' || FAIL=1
import json, os, re, sys

ver = sys.argv[1]
problems = []

def need(cond, msg):
    if not cond:
        problems.append(msg)

idx = "dist/index.html"
need(os.path.exists(idx), "нет dist/index.html")
html = open(idx, encoding="utf-8").read() if os.path.exists(idx) else ""
size = os.path.getsize(idx) if os.path.exists(idx) else 0
need(150_000 < size < 1_500_000, "размер dist/index.html вне 150–1500 КБ: %d" % size)
need("__QUESTIONS__" in html, "в сборке нет встроенного банка __QUESTIONS__")
need(("APP_VERSION = '%s'" % ver) in html, "APP_VERSION в сборке != VERSION (%s)" % ver)
# Версия должна сходиться во всех местах, иначе «Что нового» и тег расходятся с продом.
need(str(json.load(open("package.json", encoding="utf-8")).get("version")) == ver,
     "версия в package.json != VERSION")
_ch = open("CHANGELOG.md", encoding="utf-8").read()
_m = re.search(r"^##\s+(\d+\.\d+\.\d+)", _ch, re.M)
need(bool(_m) and _m.group(1) == ver, "верхняя запись CHANGELOG.md != VERSION")
_m2 = re.search(r"\{v:'([0-9]+\.[0-9]+\.[0-9]+)'", html)
need(bool(_m2) and _m2.group(1) == ver, "первая запись «Что нового» в сборке != VERSION")
need("__PREVIEW__" not in html, "в прод-сборку попал флаг превью")
for bad in ("localhost", "127.0.0.1", "TELEGRAM_TOKEN", "SUPABASE_SECRET"):
    need(bad not in html, "в прод-сборке встречается %r" % bad)
_http = [m.group(0) for m in re.finditer(r"http://[^\s\"'<>)]+", html)
         if "www.w3.org" not in m.group(0)]
if _http:
    problems.append("в сборке есть внешний http://: %s" % _http[:3])

need(os.path.exists("dist/preview/index.html"), "нет dist/preview/index.html")
if os.path.exists("dist/preview/index.html"):
    prev = open("dist/preview/index.html", encoding="utf-8").read()
    need("__PREVIEW__" in prev, "превью-сборка без флага window.__PREVIEW__")
    need(("-dev" in prev), "превью-сборка без mark dev")

need(os.path.exists("dist/.nojekyll"), "нет dist/.nojekyll")
need(open("dist/VERSION", encoding="utf-8").read().strip() == ver, "dist/VERSION != VERSION")

bank = json.load(open("dist/bot/bank.json", encoding="utf-8"))
total = bank.get("total") or 0
need(100 <= total <= 1000, "в банке подозрительное число вопросов: %d" % total)
need(len(bank.get("categories") or []) == 6, "в банке не 6 категорий")
need(sum(len(d["questions"]) for c in bank["categories"] for d in c["docs"]) == total,
     "total в банке не совпадает с суммой вопросов")
for name in ("bot/bot_gh.py", "bot/miniapp.json", "bot/sync.json", "CHANGELOG.md"):
    need(os.path.exists("dist/" + name), "нет dist/" + name)
mj = json.load(open("dist/bot/miniapp.json", encoding="utf-8"))
need((mj.get("url") or "").startswith("https://"), "miniapp.url не https")
sy = json.load(open("dist/bot/sync.json", encoding="utf-8"))
need((sy.get("url") or "").startswith("https://") and bool(sy.get("key")), "sync.json неполный")

if problems:
    print("\nПроблемы артефактов:")
    for p in problems:
        print(" - " + p)
    sys.exit(1)
print("артефакты в порядке: v%s, банк %d вопросов, размер index.html %d КБ"
      % (ver, total, size // 1024))
ART
# возвращаем dist в состояние релизной сборки (без превью-флага)
if bash tools/build.sh >/tmp/check_rebuild.log 2>&1; then ok "dist пересобран в релизное состояние"; else bad "пересборка dist упала"; fi

step "8/8 Гигиена репозитория"
if git diff --check >/dev/null 2>&1; then ok "нет проблем с пробелами"; else bad "git diff --check нашёл проблемы"; fi
SECRETS="$(grep -RInE --exclude-dir=.git --exclude-dir=node_modules --exclude-dir=dist \
  --exclude-dir=__pycache__ '(TELEGRAM_TOKEN[[:space:]]*=[[:space:]]*[0-9]{6,}|SUPABASE_SECRET[[:space:]]*=[[:space:]]*eyJ|[0-9]{8,10}:AA[A-Za-z0-9_-]{30,})' \
  . 2>/dev/null || true)"
if [ -n "$SECRETS" ]; then bad "похоже на секреты в репозитории:"; echo "$SECRETS" | head -5; else ok "секретов в файлах не видно"; fi
[ -f bot/token ] && echo "i: локальный bot/token есть, но он в .gitignore"
if git ls-files --error-unmatch bot/token >/dev/null 2>&1; then bad "bot/token закоммичен!"; fi

echo
if [ "$FAIL" != "0" ]; then
  echo "════ ГЕЙТ НЕ ПРОЙДЕН ════" >&2
  exit 1
fi
echo "════ ГЕЙТ ПРОЙДЕН: v$VER можно публиковать ════"
