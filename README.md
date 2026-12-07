# Правовой минимум ВС РФ — мини-апп

Telegram Mini App тренажёра по правовой подготовке военнослужащих.
Открывается в боте @pravovs_bot.

## Бот (резервный интерфейс)

Бот @pravovs_bot работает в GitHub Actions этого же репозитория (`bot/bot_gh.py`,
workflow `.github/workflows/bot.yml`). Состояние — в ветке `bot-state/state.json`,
секрет — `TELEGRAM_TOKEN`. Локальный запуск: `python3 bot/bot_gh.py --poll`
(нужен `TELEGRAM_TOKEN` в окружении).

Основной интерфейс — мини-апп выше. Прогресс синхронизируется между ботом и
мини-аппом через канал ntfy.sh (`bot/sync.json`).
