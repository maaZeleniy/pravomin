# AGENTS.md

Orientation for AI coding assistants (and humans) working on this project.
Keep it short and true. Full release process: [docs/RELEASE.md](docs/RELEASE.md).

## Что это

Telegram-бот **@pravovs_bot** + мини-апп «Правовой минимум ВС РФ»: тренажёр из 536 вопросов
по 9 категориям и 20 документам, после каждого ответа — разбор и ссылка на норму; у документов есть ссылка на исходник, выжимка и основные моменты, у вопросов — уровень сложности (1 обычный, 2 со звёздочкой, 3 ультра).

Живое: мини-апп https://maazeleniy.github.io/pravomin/ · бот @pravovs_bot ·
тестовая сборка https://maazeleniy.github.io/pravomin/preview/

## Архитектура деплоя (главное)

- `main` — исходники и вся разработка. **Пуш в `main` ничего не публикует.**
- `release` — только собранные артефакты (`index.html`, `bot/bot_gh.py`, `bot/bank.json`, `VERSION`,
  `CHANGELOG.md`, `preview/`). Из неё GitHub Pages отдаёт мини-апп, а бот в GitHub Actions
  запускается с `checkout ref: release`.
- В `release` можно попасть **только** скриптами `tools/preview.sh` / `tools/release.sh` / `tools/rollback.sh`.
  Руками не пушить, не мержить `main` в `release`, не править `release`.
- Теги `vX.Y.Z` — на коммитах `release` (это «что в проде»), по ним же откат.
- Ветка `release` публикуется через отдельный worktree: `/root/workspace/pravomin-release`.

## Раскладка

| Путь | Что |
|---|---|
| `app/index.html` | исходник мини-аппа (один файл, ванильный JS); `app/telegram-web-app.js` — SDK |
| `bot/bot_gh.py` | единственная версия кода бота (Python 3, stdlib; GitHub Actions, long polling) |
| `bot/miniapp.json`, `bot/sync.json` | URL мини-аппа; публичная конфигурация Supabase |
| `data/raw/*.json` (9 категорий) | исходники банка вопросов (правятся руками); у документа обязательны `url`, `summary`, `key_points`, у вопроса — `level` 1–3 |
| `tools/` | сборка, гейт, превью, релиз, откат, статус, локальный сервер |
| `tests/` | валидатор банка, тесты бота, jsdom-смоук мини-аппа |
| `.github/workflows/` | `bot.yml` (прод), `bot-staging.yml` (тестовый бот), `verify.yml` (CI-гейт) |

## Команды

```bash
python3 tools/build.sh            # собрать dist/ + bot/bank.json (нужен для тестов/бота)
python3 tools/serve.py            # локально http://127.0.0.1:8787
bash tools/check.sh               # ГЕЙТ: сборка, данные, тесты, артефакты, гигиена
python3 tests/validate_bank.py    # только контент банка
python3 -m unittest discover -s tests -p 'test_*.py'
node tests/test_app.mjs
tools/status.sh                   # что накопилось к релизу и что в проде
tools/preview.sh                  # опубликовать тестовую сборку (…/preview/)
tools/release.sh X.Y.Z "пункты; через; точку с запятой"   # релиз в прод
tools/rollback.sh [-y] [tag]      # откат прода
```

## Правила

1. **Никаких прямых деплоев.** Не пушить артефакты в `release`, не запускать `gh workflow run`
   «просто так», не менять настройки Pages. Только скрипты выше.
2. **После правок — гейт.** `bash tools/check.sh` должен быть зелёным. Если есть реальные
   изменения в коде/данных — добавь/обнови тест в `tests/`. CI (`verify.yml`) гоняет тот же гейт.
3. **После правок в банке вопросов** — `python3 tools/build_data.py` и проверь
   `python3 tests/validate_bank.py`; в `CHANGELOG.md` / релизные заметки — что изменено.
4. **Секреты не коммитить.** Токен бота — секрет `TELEGRAM_TOKEN` GitHub-репозитория; локальная
   копия лежит в `/root/workspace/pravomin-local/bot/token` (в репозитории `bot/token` в
   `.gitignore`, коммитить нельзя). Сервисный ключ Supabase — секрет `SUPABASE_SECRET`.
   Publishable-ключ Supabase публичный (он и так в приложении).
5. **Прогресс пользователей.** В мини-аппе/боте есть реальные пользователи: не меняй схему хранения
   (ключи localStorage, таблицы Supabase) без миграции и без пометки в changelog.
6. **Тестовая сборка безопасна**: в превью нет записей в Supabase и отдельный namespace прогресса.
7. Не трогать `/root/workspace/pravomin-local` (старая песочница/секреты) и не пытаться
   «починить» прод руками через API.

## Режимы бота

`BOT_TEST_MODE=1` — тестовый режим: выключены синхронизация прогресса, отзывы и оплата.
`BOT_STATE_TABLE=bot_state_stg` — отдельная таблица состояния (staging).
`MINIAPP_URL=...` — переопределить ссылку на мини-апп (staging → preview).
`BOT_BANK=/path/bank.json` — переопределить банк вопросов.

## Что считается «проверенным»

- гейт `tools/check.sh` зелёный (в т.ч. в CI на GitHub);
- тестовая сборка проверена глазами (`tools/preview.sh`);
- правки в банке вопросов проверены по первоисточнику (проверка нормы, а не только вёрстки);
- релиз проходит `tools/release.sh` без авто-отката (живой сайт + smoke бота).
