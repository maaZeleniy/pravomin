#!/usr/bin/env python3
"""Telegram-бот-тренажёр «Правовой минимум ВС РФ» (GitHub Actions variant).

Запускается в GitHub Actions, состояние хранится в Supabase (таблица bot_state),
токен берётся из секрета TELEGRAM_TOKEN. В BOT_TEST_MODE состояние не сохраняется.

Новое в v3:
  • «проблемные» вопросы закрываются: вопрос считается разобранным,
    когда дан верный ответ ДВА раза подряд; счётчик уменьшается и кнопка
    исчезает, когда проблем не осталось;
  • серия дней (сколько дней подряд занимаешься);
  • напоминания вернуться: через 1, 3 и 7 дней без тренировок,
    плюс вечернее напоминание «сохрани серию».

Режимы:
    python3 bot.py --poll
    python3 bot.py --webhook --port 8080 --path /tg
    python3 bot.py --selftest
"""
import copy
import datetime
import json
import os
import random
import ssl
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
PROJ = os.path.dirname(BASE)
# В релизной ветке банк лежит рядом (bot/bank.json), в дереве исходников —
# в app/questions.json после сборки. BOT_BANK позволяет указать файл явно.
def _pick_bank():
    cands = [os.environ.get("BOT_BANK") or "",
             os.path.join(BASE, "bank.json"),
             os.path.join(PROJ, "app", "questions.json")]
    for c in cands:
        if c and os.path.exists(c):
            return c
    return os.path.join(BASE, "bank.json")


DATA_PATH = _pick_bank()
GH_REPO = os.environ.get("GH_REPO", "maaZeleniy/pravomin-bot")
GH_TOKEN = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
GH_BRANCH = os.environ.get("BOT_STATE_BRANCH", "bot-state")
GH_PATH = "state.json"
SUPABASE_SECRET = os.environ.get("SUPABASE_SECRET") or ""
# тестовый (staging) бот: не трогает прогресс, отзывы и оплату
TEST_MODE = os.environ.get("BOT_TEST_MODE") == "1"
# таблица состояния: прод — bot_state, staging — bot_state_stg
STATE_TABLE = os.environ.get("BOT_STATE_TABLE", "bot_state")
CTX = ssl.create_default_context()
ROUND_LIMIT = 10

# через сколько секунд без активности напоминать (1-й, 2-й, 3-й раз)
REMIND_DELAYS = [24 * 3600, 3 * 24 * 3600, 7 * 24 * 3600]
# порог «серия под угрозой»: напоминаем вечером, если сегодня ещё не занимался
STREAK_REMIND_HOUR = 18

with open(DATA_PATH, encoding="utf-8") as _f:
    DATA = json.load(_f)

CATS = {c["id"]: c for c in DATA["categories"]}
QBY_ID = {}
for _c in DATA["categories"]:
    for _d in _c["docs"]:
        for _q in _d["questions"]:
            _item = dict(_q)
            _item["cat"] = _c["id"]
            _item["catTitle"] = _c["title"]
            _item["docShort"] = _d.get("short") or _d["title"]
            _item["docLabel"] = _d.get("label") or _item["docShort"]
            _item["docRedaction"] = _d.get("redaction") or ""
            _item["docRepealed"] = bool(_d.get("repealed"))
            _item["docReplacedBy"] = _d.get("replaced_by") or ""
            QBY_ID[_item["id"]] = _item

QUIZ = {}
STATS = {}

try:
    with open(os.path.join(BASE, "miniapp.json"), encoding="utf-8") as _f:
        MINIAPP_URL = (json.load(_f) or {}).get("url", "").rstrip("/")
except Exception:
    MINIAPP_URL = ""
# staging-бот ведёт на тестовую сборку мини-аппа
MINIAPP_URL = (os.environ.get("MINIAPP_URL") or MINIAPP_URL).rstrip("/")
STATS_LOCK = threading.RLock()


# ---------------------------------------------------------------- utils
def token():
    tok = os.environ.get("TELEGRAM_TOKEN", "").strip()
    if not tok:
        raise SystemExit("TELEGRAM_TOKEN is not set")
    return tok


def esc(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def api(method, params, timeout=30):
    req = urllib.request.Request(
        "https://api.telegram.org/bot%s/%s" % (token(), method),
        data=json.dumps(params, ensure_ascii=False).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=CTX) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raw = e.read(800).decode("utf-8", "replace")
        return {"ok": False, "http": e.code, "body": raw}
    except Exception as e:
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}


def tg_send(chat_id, text, kb=None):
    params = {"chat_id": chat_id, "text": text, "parse_mode": "HTML",
              "disable_web_page_preview": True}
    if kb:
        params["reply_markup"] = kb
    return api("sendMessage", params)


def tg_edit(chat_id, message_id, text, kb=None):
    params = {"chat_id": chat_id, "message_id": message_id, "text": text,
              "parse_mode": "HTML", "disable_web_page_preview": True}
    if kb:
        params["reply_markup"] = kb
    res = api("editMessageText", params)
    if not res.get("ok") and "not modified" not in str(res).lower():
        return tg_send(chat_id, text, kb)
    return res


_STATE = {"sha": None, "dirty": False}


def _gh_api(method, path, payload=None):
    url = "https://api.github.com" + path
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": "Bearer " + GH_TOKEN,
        "Accept": "application/vnd.github+json",
        "User-Agent": "pravomin-bot",
        "Content-Type": "application/json",
    })
    with urllib.request.urlopen(req, timeout=25, context=CTX) as r:
        raw = r.read().decode("utf-8", "replace")
        return json.loads(raw) if raw else {}


def _supabase_state_rest(path, method="GET", body=None, prefer=None):
    """REST к Supabase сервисным ключом: состояние бота не публикуется."""
    if not SB_URL or not SUPABASE_SECRET:
        return None
    headers = {"apikey": SUPABASE_SECRET, "Authorization": "Bearer " + SUPABASE_SECRET,
               "User-Agent": "pravomin-bot"}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    if prefer:
        headers["Prefer"] = prefer
    try:
        req = urllib.request.Request(SB_URL + path, data=data, headers=headers, method=method)
        raw = urllib.request.urlopen(req, timeout=25, context=CTX).read().decode("utf-8", "replace")
        if not raw:
            return True
        try:
            return json.loads(raw)
        except Exception:
            return True
    except Exception:
        return None


def load_stats():
    rows = _supabase_state_rest("/rest/v1/%s?select=uid,state" % STATE_TABLE)
    if not isinstance(rows, list):
        if SUPABASE_SECRET and not TEST_MODE:
            raise RuntimeError("Не удалось загрузить состояние бота; запуск остановлен до повторной попытки")
        return {}
    out = {}
    for r in rows or []:
        try:
            out[str(int(r["uid"]))] = r.get("state") or {}
        except Exception:
            continue
    return out


def save_stats():
    with STATS_LOCK:
        _STATE["dirty"] = True
        _STATE["revision"] = _STATE.get("revision", 0) + 1


def _flush_state():
    if not SUPABASE_SECRET:
        return
    with STATS_LOCK:
        if not _STATE.get("dirty"):
            return
        revision = _STATE.get("revision", 0)
        items = []
        for k, v in (STATS or {}).items():
            try:
                items.append({"uid": int(k), "state": copy.deepcopy(v)})
            except (TypeError, ValueError):
                continue
    if not items:
        return
    # Не удерживаем блокировку обработчика Telegram во время сетевого запроса.
    res = _supabase_state_rest("/rest/v1/%s?on_conflict=uid" % STATE_TABLE, method="POST",
                               body=items,
                               prefer="resolution=merge-duplicates,return=minimal")
    with STATS_LOCK:
        if res is not None and revision == _STATE.get("revision", 0):
            _STATE["dirty"] = False


def state_writer():
    while True:
        time.sleep(20)
        _flush_state()


def today_str():
    return time.strftime("%Y-%m-%d")


def yesterday_str():
    return (datetime.date.today() - datetime.timedelta(days=1)).isoformat()


def user_stats(uid):
    st = STATS.setdefault(str(uid), {})
    st.setdefault("answered", 0)
    st.setdefault("right", 0)
    st.setdefault("perCat", {})
    st.setdefault("perQ", {})
    st.setdefault("rounds", [])
    st.setdefault("dayStreak", 0)
    st.setdefault("lastDay", "")
    st.setdefault("resetAt", 0)
    st.setdefault("remindCount", 0)
    st.setdefault("remindDay", "")
    return st


def touch_activity(uid, chat_id=None):
    """Отметить активность пользователя (сбрасывает напоминания)."""
    st = user_stats(uid)
    st["lastActive"] = int(time.time())
    if chat_id:
        st["chatId"] = chat_id
    st["remindCount"] = 0
    save_stats()
    SYNC_DIRTY[uid] = True


def bump_day_streak(st):
    day = today_str()
    if st.get("lastDay") == day:
        return
    if st.get("lastDay") == yesterday_str():
        st["dayStreak"] = (st.get("dayStreak") or 0) + 1
    else:
        st["dayStreak"] = 1
    st["lastDay"] = day


def kbd(rows):
    return {"inline_keyboard": rows}


# ---------------------------------------------------------------- вопросы
def pool_for(cat_id=None, doc_id=None):
    if not cat_id:
        return list(QBY_ID.values())
    cat = CATS[cat_id]
    if not doc_id:
        out = []
        for d in cat["docs"]:
            for q in d["questions"]:
                out.append(QBY_ID[q["id"]])
        return out
    doc = next((d for d in cat["docs"] if d["id"] == doc_id), None)
    return [QBY_ID[q["id"]] for q in doc["questions"]] if doc else []


def _pq_normalized(pq):
    """Старые записи {a,r} приводим к {a,r,w,since}."""
    if "w" not in pq:
        pq["w"] = max(0, pq.get("a", 0) - pq.get("r", 0))
    if "since" not in pq:
        pq["since"] = 0
    return pq


def is_problem(pq):
    """Вопрос ещё не разобран: была ошибка и нет 2 верных подряд."""
    pq = _pq_normalized(pq)
    return pq.get("w", 0) > 0 and pq.get("since", 0) < 2


def problem_questions(uid, cat_id=None, doc_id=None):
    st = user_stats(uid)
    per = st.get("perQ", {})
    out = []
    for qid, pq in per.items():
        q = QBY_ID.get(qid)
        if not q:
            continue
        if cat_id and q["cat"] != cat_id:
            continue
        if not is_problem(pq):
            continue
        out.append(q)
    return out


def pick_questions(uid, cat_id=None, doc_id=None, limit=ROUND_LIMIT, mode="auto", level=None):
    if mode == "problems":
        pool = problem_questions(uid, cat_id, doc_id)
        if not pool:
            pool = pool_for(cat_id, doc_id)
        if level:
            pool = [q for q in pool if int(q.get("level") or 1) == level]
        random.shuffle(pool)
        return pool[:limit]

    pool = pool_for(cat_id, doc_id)
    if level:
        pool = [q for q in pool if int(q.get("level") or 1) == level]
    st = user_stats(uid)
    per = st.get("perQ", {})
    problems, unseen, rest = [], [], []
    for q in pool:
        pq = per.get(q["id"])
        if pq and is_problem(pq):
            problems.append(q)
        elif not pq or pq.get("a", 0) == 0:
            unseen.append(q)
        else:
            rest.append(q)
    random.shuffle(problems)
    random.shuffle(unseen)
    random.shuffle(rest)
    chosen = (problems + unseen + rest)[:limit]
    random.shuffle(chosen)
    return chosen


def record_answer(uid, q, ok):
    st = user_stats(uid)
    st["answered"] = st.get("answered", 0) + 1
    if ok:
        st["right"] = st.get("right", 0) + 1
    pc = st.setdefault("perCat", {}).setdefault(q["cat"], {"answered": 0, "right": 0})
    pc["answered"] = pc.get("answered", 0) + 1
    if ok:
        pc["right"] = pc.get("right", 0) + 1
    pq = _pq_normalized(st.setdefault("perQ", {}).setdefault(q["id"], {"a": 0, "r": 0}))
    pq["a"] = pq.get("a", 0) + 1
    if ok:
        pq["r"] = pq.get("r", 0) + 1
        pq["since"] = pq.get("since", 0) + 1
    else:
        pq["w"] = pq.get("w", 0) + 1
        pq["since"] = 0
    pq["last"] = int(time.time())
    bump_day_streak(st)
    save_stats()
    SYNC_DIRTY[uid] = True


def problem_count(uid, cat_id=None):
    return len(problem_questions(uid, cat_id))


def resolved_total(uid):
    """Сколько вопросов уже разобрано (были ошибки, сейчас since>=2)."""
    st = user_stats(uid)
    n = 0
    for pq in st.get("perQ", {}).values():
        pq = _pq_normalized(pq)
        if pq.get("w", 0) > 0 and pq.get("since", 0) >= 2:
            n += 1
    return n


# ------------------------------------------------- синхронизация через Supabase
SYNC_PATH = os.path.join(BASE, "sync.json")

APP_VERSION = "dev"
try:
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "VERSION"), encoding="utf-8") as _vf:
        APP_VERSION = _vf.read().strip()
except Exception:
    pass
try:
    with open(SYNC_PATH, encoding="utf-8") as _f:
        SYNC = json.load(_f)
except Exception:
    SYNC = {}
SB_URL = (SYNC.get("url") or "").rstrip("/")
SB_KEY = SYNC.get("key") or ""
SB_HEADERS = {"apikey": SB_KEY, "Authorization": "Bearer " + SB_KEY,
              "User-Agent": "pravomin-bot"}
TEST_UIDS = {999999}
SYNC_DIRTY = {}


def _sb_get(path):
    # states закрыта RLS для publishable-ключа; бот читает её сервисным ключом.
    rows = _supabase_state_rest(path)
    return rows if isinstance(rows, list) else []


def _sb_post(path, rows):
    if not SB_URL or not SB_KEY:
        return False
    try:
        req = urllib.request.Request(
            SB_URL + path,
            data=json.dumps(rows, ensure_ascii=False).encode(),
            headers={"apikey": SB_KEY, "Authorization": "Bearer " + SB_KEY,
                     "Content-Type": "application/json",
                     "Prefer": "return=minimal",
                     "User-Agent": "pravomin-bot"},
            method="POST")
        urllib.request.urlopen(req, timeout=20, context=CTX).read()
        return True
    except Exception:
        return False


FEEDBACK_MSK = 120


def _fb_rest(path, method="GET", body=None, prefer=None):
    """REST к Supabase сервисным ключом (отзывы и служебные данные)."""
    if not SB_URL:
        return None
    sec = os.environ.get("SUPABASE_SECRET") or ""
    if not sec:
        return None
    headers = {"apikey": sec, "Authorization": "Bearer " + sec, "User-Agent": "pravomin-bot"}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    if prefer:
        headers["Prefer"] = prefer
    try:
        req = urllib.request.Request(SB_URL + path, data=data, headers=headers, method=method)
        raw = urllib.request.urlopen(req, timeout=25, context=CTX).read().decode("utf-8", "replace")
        if not raw:
            return True
        try:
            return json.loads(raw)
        except Exception:
            return True
    except Exception:
        return None


def _gh_issue(method, path, payload=None):
    tok = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
    repo = os.environ.get("GH_REPO") or os.environ.get("GITHUB_REPOSITORY") or ""
    if not tok or not repo:
        return None
    try:
        req = urllib.request.Request(
            "https://api.github.com/repos/%s/%s" % (repo, path),
            data=json.dumps(payload, ensure_ascii=False).encode() if payload else None,
            headers={"Authorization": "Bearer " + tok,
                     "Accept": "application/vnd.github+json",
                     "User-Agent": "pravomin-bot",
                     "Content-Type": "application/json"},
            method=method)
        raw = urllib.request.urlopen(req, timeout=25, context=CTX).read().decode()
        return json.loads(raw) if raw else True
    except Exception:
        return None


def feedback_sync():
    if TEST_MODE or not SB_URL or not (os.environ.get("SUPABASE_SECRET") or ""):
        return
    # Новые отзывы — только для ручного разбора. Не запрашиваем свободный
    # текст и ответы: даже без полей профиля они могут содержать личные данные.
    # исправленные/отклонённые -> уведомить автора и закрыть issue
    rows = _fb_rest("/rest/v1/feedback?select=id,uid,status,version,issue_number"
                    "&status=in.(fixed,rejected)&notified=eq.false&limit=5")
    for r in rows if isinstance(rows, list) else []:
        if r.get("status") not in ("fixed", "rejected"):
            continue
        ver = str(r.get("version") or APP_VERSION)
        if ver.count(".") != 2 or not all(v.isascii() and v.isdigit() for v in ver.split(".")):
            ver = APP_VERSION
        if r.get("status") == "fixed":
            text = ("✅ <b>Спасибо за отзыв!</b>\n\nМы проверили и исправили в версии %s. "
                    "Спасибо, что помогаешь делать тренажёр точнее." % ver)
            issue_note = "Исправлено в v%s. Спасибо за репорт!" % ver
        else:
            text = ("🙏 <b>Спасибо за отзыв!</b>\n\nМы проверили: ответ в банке соответствует "
                    "действующей редакции документа. Если кажется иначе — напиши ещё, разберёмся.")
            issue_note = "Проверено: ответ соответствует действующей редакции документа."
        try:
            uid = int(r.get("uid") or 0)
        except Exception:
            uid = 0
        if uid:
            try:
                tg_send(uid, text)
            except Exception:
                pass
        num = r.get("issue_number")
        if type(num) is int and num > 0:
            _gh_issue("POST", "issues/%s/comments" % num, {"body": issue_note})
            _gh_issue("PATCH", "issues/%s" % num, {"state": "closed"})
        _fb_rest("/rest/v1/feedback?id=eq.%s" % r["id"], method="PATCH",
                 body={"notified": True,
                       "resolved_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())},
                 prefer="return=minimal")


def feedback_loop():
    while True:
        try:
            feedback_sync()
        except Exception:
            traceback.print_exc()
        time.sleep(FEEDBACK_MSK)


SUPPORT_TIERS = (25, 50, 100)


def support_view():
    text = ("\u2b50 <b>\u041f\u043e\u0434\u0434\u0435\u0440\u0436\u0430\u0442\u044c \u043f\u0440\u043e\u0435\u043a\u0442</b>\n\n"
            "\u0422\u0440\u0435\u043d\u0430\u0436\u0451\u0440 \u0431\u0435\u0441\u043f\u043b\u0430\u0442\u043d\u044b\u0439. \u0415\u0441\u043b\u0438 \u043e\u043d \u043f\u043e\u043c\u043e\u0433\u0430\u0435\u0442 \u2014 \u043c\u043e\u0436\u0435\u0448\u044c \u043f\u043e\u0434\u0434\u0435\u0440\u0436\u0430\u0442\u044c \u0440\u0430\u0437\u0432\u0438\u0442\u0438\u0435 "
            "\u0437\u0432\u0451\u0437\u0434\u0430\u043c\u0438 Telegram.\n\n"
            "\u0412\u044b\u0431\u0435\u0440\u0438 \u0441\u0443\u043c\u043c\u0443 \u2014 \u043e\u0442\u043a\u0440\u043e\u0435\u0442\u0441\u044f \u0441\u0447\u0451\u0442 \u043d\u0430 \u043e\u043f\u043b\u0430\u0442\u0443:")
    row = [{"text": "%d \u2b50" % n, "callback_data": "sup:%d" % n} for n in SUPPORT_TIERS]
    return text, kbd([row])


def send_support_invoice(chat_id, uid, stars):
    if TEST_MODE:
        tg_send(chat_id, "\U0001f6e0 Тестовый режим: оплата отключена.")
        return {}
    try:
        stars = int(stars)
    except Exception:
        stars = 50
    if stars not in SUPPORT_TIERS:
        stars = 50
    payload = "support:%s:%d:%d" % (uid, stars, int(time.time()))
    return api("sendInvoice", {
        "chat_id": chat_id,
        "title": "\u041f\u043e\u0434\u0434\u0435\u0440\u0436\u043a\u0430 \u0442\u0440\u0435\u043d\u0430\u0436\u0451\u0440\u0430",
        "description": "\u0414\u043e\u0431\u0440\u043e\u0432\u043e\u043b\u044c\u043d\u0430\u044f \u043f\u043e\u0434\u0434\u0435\u0440\u0436\u043a\u0430 \u043f\u0440\u043e\u0435\u043a\u0442\u0430 \u00ab\u041f\u0440\u0430\u0432\u043e\u0432\u043e\u0439 \u043c\u0438\u043d\u0438\u043c\u0443\u043c \u0412\u0421 \u0420\u0424\u00bb \u2014 %d \u0437\u0432\u0451\u0437\u0434." % stars,
        "payload": payload,
        "provider_token": "",
        "currency": "XTR",
        "prices": [{"label": "\u041f\u043e\u0434\u0434\u0435\u0440\u0436\u043a\u0430", "amount": stars}],
        "start_parameter": "support%d" % stars,
    })


def handle_payment(chat_id, uid, sp):
    stars = int(sp.get("total_amount") or 0)
    payload = str(sp.get("invoice_payload") or "")
    row = {"uid": int(uid or 0), "amount": stars, "payload": payload,
           "charge_id": str(sp.get("telegram_payment_charge_id") or ""),
           "provider_payment_charge_id": str(sp.get("provider_payment_charge_id") or "")}
    ok = _sb_post("/rest/v1/donations", [row])
    tg_send(chat_id, "\u2b50 <b>\u0421\u043f\u0430\u0441\u0438\u0431\u043e \u0437\u0430 \u043f\u043e\u0434\u0434\u0435\u0440\u0436\u043a\u0443!</b>\n\n\u041f\u043e\u043b\u0443\u0447\u0435\u043d\u043e %d \u0437\u0432\u0451\u0437\u0434 \u2014 \u044d\u0442\u043e \u043f\u043e\u043c\u043e\u0433\u0430\u0435\u0442 \u0440\u0430\u0437\u0432\u0438\u0432\u0430\u0442\u044c \u0442\u0440\u0435\u043d\u0430\u0436\u0451\u0440." % stars)
    return ok


def _recompute_aggregates(st):
    per = st.setdefault("perQ", {})
    answered = right = 0
    percat = {}
    for qid, pq in per.items():
        answered += int(pq.get("a") or 0)
        right += int(pq.get("r") or 0)
        q = QBY_ID.get(qid)
        if q:
            pc = percat.setdefault(q["cat"], {"answered": 0, "right": 0})
            pc["answered"] += int(pq.get("a") or 0)
            pc["right"] += int(pq.get("r") or 0)
    st["answered"] = answered
    st["right"] = right
    st["perCat"] = percat


def _time_ms(value):
    """WebApp использует миллисекунды, бот исторически сохранял секунды."""
    value = int(value or 0)
    return value * 1000 if value < 10**11 else value


def _merge_rounds(local, remote, newer):
    # Не склеиваем разные раунды с одинаковым счётом за одну минуту:
    # Mini App сохраняет ts, а у старых записей бота его нет.
    first, second = (local, remote) if newer else (remote, local)
    rounds = list(first)
    for entry in second:
        if entry in rounds:
            rounds.remove(entry)
    rounds.extend(second)
    if all(x.get("ts") for x in rounds):
        rounds.sort(key=lambda x: _time_ms(x["ts"]))
    return rounds[-10:]


def _merge_progress(st, row, state):
    """Объединить два снимка v1; этот путь не публикует данные в states."""
    remote_reset = _time_ms(state.get("resetAt"))
    local_reset = _time_ms(st.get("resetAt"))
    if remote_reset < local_reset:
        return st
    # Парсим во временную копию: ошибочная строка не должна очистить историю.
    merged = dict(st)
    merged.setdefault("lastDay", "")
    merged.setdefault("dayStreak", 0)
    per_q = dict(st.get("perQ") or {})
    rounds = st.get("rounds") or []
    if remote_reset > local_reset:
        per_q = {k: v for k, v in per_q.items() if _time_ms(v.get("last")) > remote_reset}
        rounds = [x for x in rounds if _time_ms(x.get("ts")) > remote_reset]
        merged.update(resetAt=remote_reset)
        if not per_q:
            merged.update(lastDay="", dayStreak=0)
    for item in state["perQ"]:
        qid, a, r, w, since, last = item
        if not isinstance(qid, str) or not all(type(v) is int and v >= 0 for v in (a, r, w, since, last)):
            raise ValueError("invalid question")
        old = per_q.get(qid)
        if old is not None:
            # Нельзя складывать итоговые счётчики: снимки могут иметь общую историю.
            # При конфликте оставляем более поздний ответ, не уменьшая число попыток.
            old_time, new_time = _time_ms(old.get("last")), _time_ms(last)
            old_count = old.get("a") or 0
            if new_time < old_time or a < old_count or (new_time == old_time and a == old_count):
                continue
        per_q[qid] = {"a": a, "r": r, "w": w, "since": since, "last": last}

    local_active = _time_ms(st.get("lastActive"))
    remote_active = max(_time_ms(row.get("last_active")), _time_ms(state.get("lastActive")))
    remote_day = str(state.get("lastDay") or "")
    remote_streak = int(state.get("dayStreak") or 0)
    if remote_day > merged["lastDay"]:
        merged.update(lastDay=remote_day, dayStreak=remote_streak)
    elif remote_day == merged["lastDay"]:
        merged["dayStreak"] = max(remote_streak, merged["dayStreak"])
    merged["lastActive"] = max(local_active, remote_active) // 1000
    merged["perQ"] = per_q
    if not all(isinstance(x, dict) for x in state["rounds"]):
        raise ValueError("invalid round")
    merged["rounds"] = _merge_rounds(rounds, state["rounds"][-10:], remote_active > local_active)
    merged["name"] = str(row.get("name") or "").strip()[:32]
    merged["anon"] = bool(row.get("anon"))
    _recompute_aggregates(merged)
    return merged


def _app_per_q_list(st):
    out = []
    for qid, pq in sorted((st.get("perQ") or {}).items()):
        try:
            out.append([str(qid), int(pq.get("a") or 0), int(pq.get("r") or 0),
                        int(pq.get("w") or 0), int(pq.get("since") or 0),
                        _time_ms(pq.get("last") or 0)])
        except (TypeError, ValueError, AttributeError):
            continue
    return out


def _app_rounds(st):
    out = []
    for x in (st.get("rounds") or [])[-10:]:
        if isinstance(x, dict):
            out.append(copy.deepcopy(x))
    return out


def _app_state_from_stats(uid, st, prev_state):
    now_ms = int(time.time() * 1000)
    try:
        prev_ts = int((prev_state or {}).get("ts") or 0)
    except (TypeError, ValueError, AttributeError):
        prev_ts = 0
    return {
        "v": 1,
        "sid": "app",
        "ts": max(now_ms, prev_ts + 1),
        "uid": int(uid),
        "lastActive": _time_ms(st.get("lastActive") or 0),
        "dayStreak": int(st.get("dayStreak") or 0),
        "lastDay": str(st.get("lastDay") or ""),
        "resetAt": _time_ms(st.get("resetAt") or 0),
        "rounds": _app_rounds(st),
        "perQ": _app_per_q_list(st),
    }


def _norm_app_per_q(items):
    out = []
    for item in items if isinstance(items, list) else []:
        try:
            out.append([str(item[0]), int(item[1] or 0), int(item[2] or 0),
                        int(item[3] or 0), int(item[4] or 0), _time_ms(item[5] or 0)])
        except (TypeError, ValueError, IndexError):
            continue
    return sorted(out, key=lambda x: x[0])


def _app_state_differs(proposed, remote):
    """Сравнить значимые для прогресса поля, не реагируя на ts/порядок."""
    if not isinstance(remote, dict):
        return True
    proposed_per = _norm_app_per_q(proposed.get("perQ"))
    remote_per = _norm_app_per_q(remote.get("perQ"))
    proposed_rounds = sorted(
        json.dumps(x, ensure_ascii=False, sort_keys=True)
        for x in (proposed.get("rounds") or []) if isinstance(x, dict))
    remote_rounds = sorted(
        json.dumps(x, ensure_ascii=False, sort_keys=True)
        for x in (remote.get("rounds") or []) if isinstance(x, dict))
    return (proposed_per != remote_per
            or proposed_rounds != remote_rounds
            or _time_ms(proposed.get("resetAt")) != _time_ms(remote.get("resetAt"))
            or _time_ms(proposed.get("lastActive")) // 1000
               != _time_ms(remote.get("lastActive")) // 1000
            or int(proposed.get("dayStreak") or 0) != int(remote.get("dayStreak") or 0)
            or str(proposed.get("lastDay") or "") != str(remote.get("lastDay") or ""))


def _app_state_upsert_payload(uid, st, row, prev_state):
    proposed = _app_state_from_stats(uid, st, prev_state)
    if not _app_state_differs(proposed, prev_state):
        return None
    anon = row.get("anon")
    if anon is None:
        anon = st.get("anon")
    return {
        "p_uid": int(uid),
        "p_state": proposed,
        "p_name": str(row.get("name") or st.get("name") or "").strip()[:32],
        "p_anon": bool(anon),
        "p_answered": int(st.get("answered") or 0),
        "p_correct": int(st.get("right") or 0),
        "p_day_streak": int(st.get("dayStreak") or 0),
        "p_last_active": _time_ms(st.get("lastActive") or 0),
    }


def sync_pull():
    """Двусторонняя синхронизация: states ↔ bot_state."""
    if TEST_MODE:
        return
    rows = _sb_get("/rest/v1/states?select=uid,state,name,anon,answered,correct,day_streak,last_active")
    pending = []
    for row in rows:
        try:
            uid = int(row.get("uid") or 0)
            if not uid or uid in TEST_UIDS:
                continue
            state = row.get("state")
            if (not isinstance(state, dict) or state.get("v") != 1
                    or str(state.get("uid")) != str(uid)
                    or not isinstance(state.get("perQ"), list)
                    or not isinstance(state.get("rounds"), list)):
                continue
            with STATS_LOCK:
                st = STATS.get(str(uid), {})
                merged = _merge_progress(st, row, state)
                if merged != st:
                    user_stats(uid).update(merged)
                    save_stats()
                st_now = user_stats(uid)
                payload = _app_state_upsert_payload(uid, st_now, row, state)
                if payload is not None:
                    pending.append(payload)
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
            continue
    # Сетевую запись делаем вне блокировки, чтобы не держать обработку Telegram.
    for payload in pending:
        _supabase_state_rest("/rest/v1/rpc/state_upsert", method="POST", body=payload)

def sync_loop():
    time.sleep(10)
    while True:
        try:
            sync_pull()
        except Exception:
            pass
        time.sleep(30)


# ---------------------------------------------------------------- экраны
def streak_text(st):
    n = st.get("dayStreak") or 0
    if n <= 0:
        return ""
    return "\n🔥 Серия: <b>%d</b> %s подряд" % (n, "день" if n == 1 else ("дня" if n < 5 else "дней"))


def menu_view(uid=None):
    total = len(QBY_ID)
    text = ("🎓 <b>Правовой минимум ВС РФ</b>\n"
            "Тренажёр по правовой подготовке. Выбери категорию — бот задаёт вопросы, "
            "а после ответа показывает правильный вариант и разбор.\n\n"
            "В банке: <b>%d</b> вопросов.\n"
            "<i>Основной интерфейс — мини-апп. Бот — резервный: если приложение "
            "не открывается, занимайся здесь, прогресс синхронизируется.</i>" % total)
    if uid:
        st = user_stats(uid)
        acc = round(100 * st.get("right", 0) / st["answered"]) if st.get("answered") else 0
        text += "\nОтвечено: %d · верно %d%%" % (st.get("answered", 0), acc)
        text += streak_text(st)
        pc = problem_count(uid)
        resolved = resolved_total(uid)
        if pc:
            text += "\n⚠️ Проблемных: <b>%d</b> (закрываются 2 верными ответами подряд)" % pc
        elif resolved:
            text += "\n✅ Все проблемные разобраны — так держать!"
        text += last_round_text(st)
    rows = []
    if MINIAPP_URL:
        rows.append([{"text": "🎓 Открыть тренажёр", "web_app": {"url": MINIAPP_URL + "/"}}])
    for c in DATA["categories"]:
        rows.append([{"text": "%s %s (%d)" % (
            c.get("icon", ""), c["title"], len(pool_for(c["id"]))),
            "callback_data": "c:" + c["id"]}])
    if uid and problem_count(uid):
        rows.append([{"text": "🔁 Тренировка проблемных (%d)" % problem_count(uid),
                      "callback_data": "p"}])
    rows.append([{"text": "🎯 Экзамен: 10 вопросов", "callback_data": "x"}])
    rows.append([{"text": "📊 Моя статистика", "callback_data": "st"}])
    return text, kbd(rows)


def app_kbd():
    rows = []
    if MINIAPP_URL:
        rows.append([{"text": "🎓 Открыть тренажёр", "web_app": {"url": MINIAPP_URL + "/"}}])
    return kbd(rows)


def start_view(uid=None):
    """Экран /start: коротко и без списка направлений."""
    text = ("⚖️ <b>Правовой минимум ВС РФ</b>\n\n"
            "Тренажёр, чтобы выучить приказы и уверенно знать их.\n\n"
            "• Разбирай вопросы по темам.\n"
            "• Читай пояснения к ошибкам.\n"
            "• Возвращайся к тому, что даётся сложнее.\n"
            "• Проверяй себя экзаменом.\n\n"
            "Жми «Открыть тренажёр» — или выбери «Меню тем», чтобы заниматься прямо в чате.")
    rows = []
    if MINIAPP_URL:
        rows.append([{"text": "🎓 Открыть тренажёр", "web_app": {"url": MINIAPP_URL + "/"}}])
    return text, kbd(rows)


def last_round_text(st):
    rounds = st.get("rounds") or []
    if not rounds:
        return ""
    r = rounds[-1]
    return "\nПоследний раунд: %d/%d" % (r.get("right", 0), r.get("total", 0))


def category_view(uid, cat_id):
    cat = CATS[cat_id]
    n = len(pool_for(cat_id))
    text = "%s <b>%s</b>\n%d вопросов. Выбери документ или всю категорию." % (
        cat.get("icon", ""), esc(cat["title"]), n)
    for d in cat["docs"]:
        t = d.get("label") or d.get("short") or d["title"]
        if d.get("redaction"):
            t += " · " + d["redaction"]
        if d.get("repealed"):
            t += " · утратил силу"
        text += "\n• %s — %d в." % (esc(t), len(d["questions"]))
    pc = problem_count(uid, cat_id)
    if pc:
        text += "\n⚠️ Проблемных здесь: <b>%d</b>." % pc
    rows = []
    for d in cat["docs"]:
        rows.append([{"text": "%s (%d)" % (
            d.get("short") or d["title"], len(d["questions"])),
            "callback_data": "di:%s:%s" % (cat_id, d["id"])}])
    rows.append([{"text": "🎲 Тренировка по теме (10 вопросов)", "callback_data": "d:%s:" % cat_id}])
    if pc:
        rows.append([{"text": "🔁 Проблемные в категории (%d)" % pc,
                      "callback_data": "pc:%s" % cat_id}])
    rows.append([{"text": "‹ Меню", "callback_data": "m"}])
    return text, kbd(rows)


def doc_info_view(uid, cat_id, doc_id):
    cat = CATS[cat_id]
    doc = next((d for d in cat["docs"] if d["id"] == doc_id), None)
    if not doc:
        return category_view(uid, cat_id)
    n = len(doc["questions"])
    lv = {1: 0, 2: 0, 3: 0}
    for q in doc["questions"]:
        lv[int(q.get("level") or 1)] = lv.get(int(q.get("level") or 1), 0) + 1
    text = "<b>%s</b>\n" % esc(doc.get("label") or doc.get("short") or doc["title"])
    if doc.get("redaction"):
        text += "<i>%s</i> · " % esc(doc["redaction"])
    text += "%d вопросов\n" % n
    if doc.get("summary"):
        text += "\n" + esc(doc["summary"])
    kp = doc.get("key_points") or []
    if kp:
        text += "\n\n📌 <b>Основные моменты</b>\n"
        for k in kp:
            text += "• " + esc(k) + "\n"
    rows = []
    if lv.get(1):
        rows.append([{"text": "🎯 Обычные (%d)" % lv[1],
                      "callback_data": "dl:%s:%s:1" % (cat_id, doc_id)}])
    if lv.get(2):
        rows.append([{"text": "⭐ Со звёздочкой (%d)" % lv[2],
                      "callback_data": "dl:%s:%s:2" % (cat_id, doc_id)}])
    if lv.get(3):
        rows.append([{"text": "🔥 Ультра (%d)" % lv[3],
                      "callback_data": "dl:%s:%s:3" % (cat_id, doc_id)}])
    rows.append([{"text": "📚 Все вопросы подряд",
                  "callback_data": "d:%s:%s" % (cat_id, doc_id)}])
    if doc.get("url"):
        rows.append([{"text": "📎 Открыть документ", "url": doc["url"]}])
    rows.append([{"text": "‹ К документам", "callback_data": "c:%s" % cat_id}])
    return text, kbd(rows)


def doc_line(q):
    """Реквизиты документа вопроса: чей, номер, дата и редакция."""
    t = q.get("docLabel") or q.get("docShort") or ""
    if q.get("docRedaction"):
        t += " · " + q["docRedaction"]
    if q.get("docRepealed"):
        t += " · утратил силу"
    return t


def doc_block(q):
    """Подпись документа для HTML-сообщения бота."""
    out = "<i>%s</i>" % esc(doc_line(q))
    if q.get("docRepealed") and q.get("docReplacedBy"):
        out += "\n<i>⚠ заменён: %s</i>" % esc(q["docReplacedBy"])
    return out


def level_suffix(q):
    lv = int(q.get("level") or 1)
    if lv == 2:
        return " · ⭐ со звёздочкой"
    if lv >= 3:
        return " · 🔥 ультра"
    return ""


def question_body(q, i, total):
    return ("<b>Вопрос %d из %d</b>%s\n%s\n\n<b>%s</b>\n\n%s" % (
        i + 1, total, level_suffix(q), doc_block(q), esc(q["q"]),
        "\n".join("%s) %s" % ("АБВГ"[k], esc(o)) for k, o in enumerate(q["options"]))))


def question_view(uid):
    qz = QUIZ.get(uid)
    if not qz:
        return None
    q = qz["qs"][qz["i"]]
    rows = [[{"text": "А", "callback_data": "a:0"},
             {"text": "Б", "callback_data": "a:1"},
             {"text": "В", "callback_data": "a:2"},
             {"text": "Г", "callback_data": "a:3"}]]
    rows.append([{"text": "‹ Меню", "callback_data": "m"}])
    return question_body(q, qz["i"], len(qz["qs"])), kbd(rows)


def answer_view(uid, chosen):
    qz = QUIZ.get(uid)
    q = qz["qs"][qz["i"]]
    ok = chosen == q["answer"]
    text = question_body(q, qz["i"], len(qz["qs"]))
    if ok:
        pq = _pq_normalized(user_stats(uid).get("perQ", {}).get(q["id"], {}))
        if pq.get("w", 0) > 0:
            if pq.get("since", 0) >= 2:
                text += "\n\n✅ <b>Верно!</b> Вопрос разобран и снят с «проблемных»."
            else:
                text += "\n\n✅ <b>Верно!</b> Ещё один верный ответ — и вопрос снимется с проблемных."
        else:
            text += "\n\n✅ <b>Верно!</b>"
    else:
        text += ("\n\n❌ <b>Неверно.</b> Правильный ответ: <b>%s) %s</b>"
                 % ("АБВГ"[q["answer"]], esc(q["options"][q["answer"]])))
    if q.get("explain"):
        text += "\n\n💡 %s" % esc(q["explain"])
    if q.get("source"):
        text += "\n\n<i>Источник: %s</i>" % esc(q["source"])
    last = qz["i"] >= len(qz["qs"]) - 1
    rows = [[{"text": "Дальше ›" if not last else "Результат ›", "callback_data": "n"}]]
    rows.append([{"text": "‹ Меню", "callback_data": "m"}])
    return text, kbd(rows), ok, q


def result_view(uid):
    qz = QUIZ.get(uid)
    total = len(qz["qs"])
    right = qz["right"]
    acc = round(right * 100 / total) if total else 0
    st = user_stats(uid)
    emoji = "🏆" if acc >= 80 else ("👍" if acc >= 50 else "📚")
    text = "%s <b>Результат: %d из %d</b> (%d%%)\n" % (emoji, right, total, acc)
    if acc >= 80:
        text += "Отличная подготовка."
    elif acc >= 50:
        text += "Есть над чем поработать — повтори разборы."
    else:
        text += "Повтори материал и попробуй снова."
    text += streak_text(st)
    problems = problem_questions(uid, qz.get("cat"), qz.get("doc"))
    if problems:
        text += "\n\n⚠️ Проблемных в следующий раз: <b>%d</b>." % len(problems)
    else:
        text += "\n\n✅ Проблемных не осталось — все вопросы разобраны!"
    if qz["wrong"]:
        text += "\n\n<b>Ошибки:</b>\n"
        for q in qz["wrong"][:6]:
            text += "\n• %s\n  ✓ <b>%s</b>" % (esc(q["q"]), esc(q["options"][q["answer"]]))
            if q.get("source"):
                text += "\n  <i>%s</i>" % esc(q["source"])
            text += "\n"
        if len(qz["wrong"]) > 6:
            text += "\n… и ещё %d.\n" % (len(qz["wrong"]) - 6)
    rows = []
    if qz["wrong"]:
        rows.append([{"text": "🔁 Повторить ошибки (%d)" % len(qz["wrong"]), "callback_data": "w"}])
    if problems:
        rows.append([{"text": "⚠️ Тренировка проблемных (%d)" % len(problems), "callback_data": "p"}])
    rows.append([{"text": "🎯 Ещё раз", "callback_data": "r"}])
    rows.append([{"text": "‹ Меню", "callback_data": "m"}])
    return text[:4000], kbd(rows)


def stats_view(uid):
    st = user_stats(uid)
    answered = st.get("answered", 0)
    right = st.get("right", 0)
    acc = round(right * 100 / answered) if answered else 0
    text = "📊 <b>Твоя статистика</b>\n\nОтвечено: <b>%d</b>\nВерно: <b>%d</b> (%d%%)\n" % (
        answered, right, acc)
    text += streak_text(st) + "\n"
    per = st.get("perCat", {})
    lines = []
    for c in DATA["categories"]:
        p = per.get(c["id"])
        if p and p.get("answered"):
            a = p["answered"]
            r = p.get("right", 0)
            lines.append("• %s: %d/%d (%d%%)" % (esc(c["title"]), r, a, round(r * 100 / a)))
    if lines:
        text += "\nПо категориям:\n" + "\n".join(lines)
    pc = problem_count(uid)
    if pc:
        text += "\n\n⚠️ Проблемных: <b>%d</b> — закроются двумя верными ответами подряд." % pc
    else:
        text += "\n\n✅ Проблемных нет."
    resolved = resolved_total(uid)
    if resolved:
        text += "\n♻️ Разобрано вопросов: %d." % resolved
    rounds = (st.get("rounds") or [])[-5:]
    if rounds:
        text += "\n\nПоследние раунды:\n"
        for r in rounds:
            text += "• %s: %d/%d\n" % (r.get("when", ""), r.get("right", 0), r.get("total", 0))
    return text, kbd([[{"text": "‹ Меню", "callback_data": "m"}]])


# ---------------------------------------------------------------- раунды
def start_quiz(uid, cat_id=None, doc_id=None, limit=ROUND_LIMIT, mode="auto", level=None):
    qs = pick_questions(uid, cat_id, doc_id, limit, mode, level)
    if not qs:
        return False
    title = ""
    if cat_id:
        title = CATS[cat_id]["title"]
        if doc_id:
            doc = next((d for d in CATS[cat_id]["docs"] if d["id"] == doc_id), None)
            if doc:
                title = doc.get("short") or doc["title"]
    elif mode == "problems":
        title = "Проблемные"
    else:
        title = "Экзамен"
    if level == 2:
        title += " · ⭐"
    elif level == 3:
        title += " · 🔥 ультра"
    QUIZ[uid] = {"qs": qs, "i": 0, "right": 0, "wrong": [],
                 "cat": cat_id, "doc": doc_id, "mode": mode, "title": title}
    return True


def finish_round(uid):
    qz = QUIZ.get(uid)
    if not qz:
        return
    st = user_stats(uid)
    st.setdefault("rounds", []).append({
        "right": qz["right"], "total": len(qz["qs"]),
        "cat": qz.get("cat"), "title": qz.get("title", ""),
        "when": time.strftime("%d.%m %H:%M"),
    })
    st["rounds"] = (st.get("rounds") or [])[-10:]
    save_stats()
    SYNC_DIRTY[uid] = True


# ---------------------------------------------------------------- напоминания
def reminder_text(st, problems, kind):
    answered = st.get("answered", 0)
    right = st.get("right", 0)
    acc = round(right * 100 / answered) if answered else 0
    tail = ""
    if problems:
        tail = ("\n\n⚠️ Проблемных вопросов: <b>%d</b> — можно закрыть за пару минут."
                % problems)
    if kind == "inactive":
        return ("👋 <b>Пора потренироваться!</b>\n\n"
                "Давно не заходил в тренажёр — самое время освежить знания. "
                "5 минут в день лучше, чем час раз в месяц.\n\n"
                "Прогресс: отвечено %d, верно %d%%.%s" % (answered, acc, tail))
    if kind == "streak":
        n = st.get("dayStreak") or 0
        word = "день" if n == 1 else ("дня" if n < 5 else "дней")
        return ("🔥 <b>Не потеряй серию!</b>\n\n"
                "У тебя %d %s подряд. Один короткий раунд сегодня — и серия сохранится.%s"
                % (n, word, tail))
    return ""


def _personal_destination(uid, chat_id):
    """Не перенаправляем напоминания, если прямой диалог не подтверждён."""
    return type(uid) is int and uid > 0 and type(chat_id) is int and chat_id == uid


def _is_private(chat, uid):
    return chat.get("type") == "private" and _personal_destination(uid, chat.get("id"))


def reminder_loop():
    """Проверяет раз в 5 минут, кому пора напомнить."""
    time.sleep(60)
    while True:
        try:
            now = int(time.time())
            with STATS_LOCK:
                snapshot = {k: dict(v) for k, v in STATS.items()}
            for uid_s, st in snapshot.items():
                try:
                    chat_id = st.get("chatId")
                    if not _personal_destination(int(uid_s), chat_id):
                        continue
                    last = st.get("lastActive")
                    if not last:
                        continue
                    problems = problem_count(int(uid_s))
                    inactive = now - last
                    cnt = st.get("remindCount", 0)
                    kind = None
                    if cnt < len(REMIND_DELAYS) and inactive >= REMIND_DELAYS[cnt]:
                        kind = "inactive"
                    else:
                        # вечернее напоминание о серии
                        day = today_str()
                        if (st.get("dayStreak") or 0) > 0 and st.get("lastDay") != day \
                                and st.get("remindDay") != day \
                                and time.localtime().tm_hour >= STREAK_REMIND_HOUR:
                            kind = "streak"
                    if not kind:
                        continue
                    text = reminder_text(st, problems, kind)
                    rows = []
                    if MINIAPP_URL:
                        rows.append([{"text": "🎓 Продолжить тренировку",
                                      "web_app": {"url": MINIAPP_URL + "/"}}])
                    res = tg_send(chat_id, text, kbd(rows))
                    if res.get("ok"):
                        with STATS_LOCK:
                            cur = user_stats(int(uid_s))
                            if kind == "inactive":
                                cur["remindCount"] = cnt + 1
                                cur["lastRemind"] = now
                            else:
                                cur["remindDay"] = today_str()
                            save_stats()
                except Exception:
                    continue
        except Exception:
            pass
        time.sleep(300)


# ---------------------------------------------------------------- dispatch
HELP = ("Команды:\n"
        "/start — открыть тренажёр\n"
        "/stats — кратко о прогрессе\n"
        "/support — поддержать проект звёздами\n\n"
        "Весь тренажёр — в мини-приложении: темы, экзамен, проблемные вопросы, рейтинг.\n"
        "Версия: %s" % APP_VERSION)


def dispatch(update):
    if "callback_query" in update:
        return on_callback(update["callback_query"])
    if "pre_checkout_query" in update:
        pcq = update.get("pre_checkout_query") or {}
        return api("answerPreCheckoutQuery",
                   {"pre_checkout_query_id": pcq.get("id"), "ok": True})
    msg = update.get("message") or {}
    if not msg:
        return
    chat_id = msg.get("chat", {}).get("id")
    uid = msg.get("from", {}).get("id") or chat_id
    sp = msg.get("successful_payment")
    if sp:
        return handle_payment(chat_id, uid, sp)
    text = (msg.get("text") or "").strip()
    if not text or not _is_private(msg.get("chat") or {}, (msg.get("from") or {}).get("id")):
        return
    touch_activity(uid, chat_id)
    parts = text.split()
    cmd = parts[0].split("@")[0].lower()
    if cmd == "/start":
        if len(parts) > 1 and parts[1].lower() == "support":
            body, kb = support_view()
            return tg_send(chat_id, body, kb)
        body, kb = start_view(uid)
        tg_send(chat_id, body, kb)
    elif cmd in ("/stats", "/progress"):
        st = user_stats(uid)
        answered = st.get("answered", 0)
        right = st.get("right", 0)
        acc = round(right * 100 / answered) if answered else 0
        body = ("📊 <b>Твой прогресс</b>\n\n"
                "Отвечено: <b>%d</b> · верно: <b>%d%%</b>" % (answered, acc))
        tg_send(chat_id, body, app_kbd())
    elif cmd == "/support":
        body, kb = support_view()
        tg_send(chat_id, body, kb)
    elif cmd == "/help":
        tg_send(chat_id, HELP, app_kbd())
    else:
        tg_send(chat_id, "🎓 Тренажёр полностью в приложении: темы, экзамен, рейтинг и статистика.", app_kbd())


def on_callback(cq):
    uid = cq.get("from", {}).get("id")
    msg = cq.get("message") or {}
    chat_id = msg.get("chat", {}).get("id")
    msg_id = msg.get("message_id")
    data = cq.get("data", "") or ""
    api("answerCallbackQuery", {"callback_query_id": cq.get("id"), "text": ""})
    if not _is_private(msg.get("chat") or {}, uid):
        return
    touch_activity(uid, chat_id)

    if data.startswith("sup:"):
        try:
            stars = int(data.split(":", 1)[1])
        except Exception:
            stars = 50
        return send_support_invoice(chat_id, uid, stars)
    if data == "m":
        return tg_send(chat_id, "🎓 Тренажёр полностью в приложении — темы, экзамен и рейтинг.", app_kbd())
    if data.startswith("c:"):
        body, kb = category_view(uid, data.split(":", 1)[1])
        return tg_edit(chat_id, msg_id, body, kb)
    if data == "x":
        if start_quiz(uid, None, None, ROUND_LIMIT, "auto"):
            body, kb = question_view(uid)
            return tg_send(chat_id, body, kb)
        return tg_send(chat_id, *menu_view(uid))
    if data == "p":
        if start_quiz(uid, None, None, ROUND_LIMIT, "problems"):
            body, kb = question_view(uid)
            return tg_send(chat_id, body, kb)
        return tg_send(chat_id, *menu_view(uid))
    if data == "st":
        body, kb = stats_view(uid)
        return tg_send(chat_id, body, kb)
    if data.startswith("pc:"):
        cat_id = data.split(":", 1)[1]
        if start_quiz(uid, cat_id, None, ROUND_LIMIT, "problems"):
            body, kb = question_view(uid)
            return tg_edit(chat_id, msg_id, body, kb)
        body, kb = category_view(uid, cat_id)
        return tg_edit(chat_id, msg_id, body, kb)
    if data.startswith("di:"):
        parts = data.split(":")
        body, kb = doc_info_view(uid, parts[1], parts[2])
        return tg_edit(chat_id, msg_id, body, kb)
    if data.startswith("dl:"):
        parts = data.split(":")
        cat_id, doc_id, level = parts[1], parts[2], int(parts[3])
        if start_quiz(uid, cat_id, doc_id, ROUND_LIMIT, "auto", level):
            body, kb = question_view(uid)
            return tg_edit(chat_id, msg_id, body, kb)
        body, kb = doc_info_view(uid, cat_id, doc_id)
        return tg_edit(chat_id, msg_id, body, kb)
    if data.startswith("d:"):
        parts = data.split(":")
        cat_id = parts[1]
        doc_id = parts[2] if len(parts) > 2 and parts[2] else None
        if start_quiz(uid, cat_id, doc_id, ROUND_LIMIT, "auto"):
            body, kb = question_view(uid)
            return tg_edit(chat_id, msg_id, body, kb)
        body, kb = category_view(uid, cat_id)
        return tg_edit(chat_id, msg_id, body, kb)
    if data.startswith("a:"):
        qz = QUIZ.get(uid)
        if not qz:
            body, kb = menu_view(uid)
            return tg_send(chat_id, body, kb)
        chosen = int(data.split(":", 1)[1])
        q = qz["qs"][qz["i"]]
        if qz.get("answered"):
            return
        qz["answered"] = True
        ok = chosen == q["answer"]
        if ok:
            qz["right"] += 1
        else:
            qz["wrong"].append(q)
        record_answer(uid, q, ok)
        body, kb, _ok, _q = answer_view(uid, chosen)
        return tg_edit(chat_id, msg_id, body, kb)
    if data == "n":
        qz = QUIZ.get(uid)
        if not qz:
            body, kb = menu_view(uid)
            return tg_send(chat_id, body, kb)
        if qz["i"] >= len(qz["qs"]) - 1:
            finish_round(uid)
            body, kb = result_view(uid)
            QUIZ.pop(uid, None)
            return tg_edit(chat_id, msg_id, body, kb)
        qz["i"] += 1
        qz["answered"] = False
        body, kb = question_view(uid)
        return tg_edit(chat_id, msg_id, body, kb)
    if data == "w":
        qz = QUIZ.get(uid)
        wrong = (qz or {}).get("wrong") or []
        if not wrong:
            body, kb = menu_view(uid)
            return tg_send(chat_id, body, kb)
        random.shuffle(wrong)
        QUIZ[uid] = {"qs": wrong[:ROUND_LIMIT], "i": 0, "right": 0, "wrong": [],
                     "cat": qz.get("cat"), "doc": qz.get("doc"), "mode": "retry",
                     "title": "Повтор ошибок"}
        body, kb = question_view(uid)
        return tg_send(chat_id, body, kb)
    if data == "r":
        qz = QUIZ.get(uid) or {}
        if start_quiz(uid, qz.get("cat"), qz.get("doc"), ROUND_LIMIT, "auto"):
            body, kb = question_view(uid)
            return tg_send(chat_id, body, kb)
        body, kb = menu_view(uid)
        return tg_send(chat_id, body, kb)
    body, kb = menu_view(uid)
    return tg_send(chat_id, body, kb)


# ---------------------------------------------------------------- режимы
def pid_alive(other):
    try:
        os.kill(other, 0)
        return True
    except OSError:
        return False


def _has_other_run():
    """Не запускаться, если уже есть активный/стоящий в очереди запуск."""
    try:
        rid = os.environ.get("GITHUB_RUN_ID", "")
        res = _gh_api("GET", "/repos/%s/actions/workflows/bot.yml/runs?per_page=15" % GH_REPO)
        for r in res.get("workflow_runs", []):
            if str(r.get("id")) == str(rid):
                continue
            if r.get("status") in ("in_progress", "queued"):
                return True
    except Exception:
        return False
    return False


def poll_loop():
    offset = 0
    for _u in list(STATS.keys()):
        try:
            SYNC_DIRTY[int(_u)] = True
        except Exception:
            pass
    threading.Thread(target=reminder_loop, daemon=True).start()
    threading.Thread(target=sync_loop, daemon=True).start()
    threading.Thread(target=feedback_loop, daemon=True).start()
    print("bot polling started pid=%d (reminders on)" % os.getpid(), flush=True)
    backoff = 2
    while True:
        try:
            res = api("getUpdates", {"offset": offset, "timeout": 15,
                                     "allowed_updates": ["message", "callback_query",
                                                         "pre_checkout_query"]},
                      timeout=30)
            if not res.get("ok"):
                print("getUpdates:", str(res)[:300], flush=True)
                time.sleep(backoff)
                backoff = min(backoff * 2, 60)
                continue
            backoff = 2
            for upd in res.get("result", []):
                offset = upd["update_id"] + 1
                try:
                    with STATS_LOCK:
                        dispatch(upd)
                except Exception:
                    print("dispatch error:\n" + traceback.format_exc()[:900], flush=True)
                pass
        except KeyboardInterrupt:
            break
        except Exception:
            print("loop error:\n" + traceback.format_exc()[:900], flush=True)
            time.sleep(3)


def webhook_server(port, path):
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            if not self.path.startswith(path):
                self.send_response(404)
                self.end_headers()
                return
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length)
            try:
                dispatch(json.loads(raw.decode("utf-8")))
            except Exception:
                print("webhook dispatch error:\n" + traceback.format_exc()[:900], flush=True)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"ok":true}')

        def log_message(self, *args):
            pass

    threading.Thread(target=reminder_loop, daemon=True).start()
    threading.Thread(target=sync_loop, daemon=True).start()
    threading.Thread(target=feedback_loop, daemon=True).start()
    print("webhook listening on 127.0.0.1:%d%s" % (port, path), flush=True)
    HTTPServer(("127.0.0.1", port), Handler).serve_forever()


def selftest():
    uid = 1
    st = user_stats(uid)
    print("=== MENU ===")
    print(menu_view(uid)[0][:800])
    # имитируем ошибку и два верных ответа
    q = QBY_ID["p444-001"]
    record_answer(uid, q, False)
    print("\nпосле ошибки: проблемных", problem_count(uid), "| разобрано", resolved_total(uid))
    record_answer(uid, q, True)
    print("после 1 верного: проблемных", problem_count(uid))
    record_answer(uid, q, True)
    print("после 2 верных подряд: проблемных", problem_count(uid), "| разобрано", resolved_total(uid))
    start_quiz(uid, "sluzhba", "prikaz444", ROUND_LIMIT)
    body, kb = question_view(uid)
    print("\n=== QUESTION ===\n" + body[:600])
    print("\n=== ANSWER ===\n" + answer_view(uid, 0)[0][:600])
    print("\n=== RESULT ===\n" + result_view(uid)[0][:500])
    print("\n=== STATS ===\n" + stats_view(uid)[0][:700])
    print("\n=== REMINDER (inactive) ===\n" + reminder_text(st, 0, "inactive")[:400])


def main():
    global STATS
    STATS = load_stats()
    threading.Thread(target=state_writer, daemon=True).start()
    try:
        import signal

        def _shutdown(signum, frame):
            _flush_state()
            raise SystemExit(0)
        signal.signal(signal.SIGTERM, _shutdown)
    except Exception:
        pass
    if os.environ.get("GITHUB_ACTIONS") == "true" and not TEST_MODE and _has_other_run():
        print("another run is active, exit without chaining", flush=True)
        sys.exit(3)
    args = sys.argv[1:]
    if "--selftest" in args:
        return selftest()
    if "--webhook" in args:
        port = 8080
        path = "/tg"
        if "--port" in args:
            port = int(args[args.index("--port") + 1])
        if "--path" in args:
            path = args[args.index("--path") + 1]
        return webhook_server(port, path)
    return poll_loop()


if __name__ == "__main__":
    main()
