# VPS «Кодекса офицера»

Сервер: `138.16.227.233`, SSH-порт `2233`, root только по ключу.
Домены и DNS — зона `svodvs.ru` в AdminVPS (A `@`, `www`, `*` → `138.16.227.233`).

## Контуры

| Контур | Адрес | Откуда берётся |
|---|---|---|
| Прод | `https://kodeks.svodvs.ru/` | каталог `/srv/pravomin/prod/releases/vX.Y.Z` (артефакт тега `vX.Y.Z`) |
| Тест | `https://test.kodeks.svodvs.ru/` | сборка точного коммита `main`, `meta.json` с версией и SHA |
| Корень | `https://svodvs.ru/` | 301 на `kodeks.svodvs.ru` |

## Файлы на сервере

```text
/srv/pravomin/prod/releases/vX.Y.Z/   index.html, VERSION, CHANGELOG.md, bot/, meta.json
/srv/pravomin/prod/current            симлинк на активный прод
/srv/pravomin/test/releases/<id>/     index.html (превью), meta.json, robots.txt
/srv/pravomin/test/current            симлинк на активный тест
/srv/pravomin/bot/current             симлинк на bot/ активного релиза
/etc/pravomin/bot.env                 секреты бота (600, root)
/etc/systemd/system/pravomin-bot.service
/etc/nginx/sites-available/pravomin   конфиг из deploy/nginx-pravomin.conf
/srv/pravomin/test/current/bot        код тестового бота (обновляется preview.sh)
/etc/pravomin/bot-test.env            токен @pleskovdev_test_bot, BOT_TEST_MODE=1, MINIAPP_URL теста (600, root)
/etc/systemd/system/pravomin-bot-test.service
```

`/etc/pravomin/bot.env`:

```text
TELEGRAM_TOKEN=...        # токен @pravovs_bot
SUPABASE_SECRET=...       # ключ Supabase для состояния/отзывов бота
MINIAPP_URL=https://kodeks.svodvs.ru/
GH_REPO=maaZeleniy/pravomin
# GITHUB_TOKEN=...        # нужен для переноса отзывов в GitHub issues (issues:write)
```

На этом VPS `api.telegram.org` резолвится в `149.154.166.110`, который недоступен
(таймаут), поэтому в `/etc/hosts` закреплён рабочий IP:
`149.154.167.220 api.telegram.org`. Если бот перестанет получать обновления —
проверь этот IP и доступность `curl --resolve api.telegram.org:443:149.154.167.220 https://api.telegram.org/`.

Сертификат Let's Encrypt: `/etc/letsencrypt/live/svodvs.ru/` на 4 имени
(`svodvs.ru`, `www.svodvs.ru`, `kodeks.svodvs.ru`, `test.kodeks.svodvs.ru`), продлевается certbot.

## Что где лежит в репозитории

- `deploy/pravomin-bot.service` — systemd-юнит боевого бота;
- `deploy/nginx-pravomin.conf` — nginx-конфиг;
- `tools/preview.sh` — тестовая сборка текущего `main` на тестовый контур;
- постоянный тестовый бот `@pleskovdev_test_bot` (`pravomin-bot-test`) — безопасный режим
  `BOT_TEST_MODE=1`, без записи в прод-таблицы; меню ведёт на `test.kodeks.svodvs.ru`;
- `tools/release.sh prepare X.Y.Z "пункты"` — версия + CHANGELOG + коммит в `main` + тест;
- `tools/release.sh ship X.Y.Z --approve` — выпуск ровно проверенного SHA в прод;
- `tools/rollback.sh` — откат прода на уже выложенный релиз;
- `tools/status.sh` — состояние main, теста, прода и бота.

Секреты в git не хранятся. После переноса бота workflow `bot.yml` удалён из репозитория:
два процесса на одном токене Telegram конфликтуют (409).
