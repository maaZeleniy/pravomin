#!/usr/bin/env python3
"""Telegram-бот-тренажёр «Правовой минимум ВС РФ» (GitHub Actions variant).

Запускается в GitHub Actions, состояние хранится в ветке bot-state репозитория,
токен берётся из секрета TELEGRAM_TOKEN.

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
DATA_PATH = os.path.join(BASE, "bank.json")
GH_REPO = os.environ.get("GH_REPO", "maaZeleniy/pravomin-bot")
GH_TOKEN = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
GH_BRANCH = os.environ.get("BOT_STATE_BRANCH", "bot-state")
GH_PATH = "state.json"
CTX = ssl._create_unverified_context()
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
            QBY_ID[_item["id"]] = _item

QUIZ = {}
STATS = {}

try:
    with open(os.path.join(BASE, "miniapp.json"), encoding="utf-8") as _f:
        MINIAPP_URL = (json.load(_f) or {}).get("url", "").rstrip("/")
except Exception:
    MINIAPP_URL = ""
STATS_LOCK = threading.Lock()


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


def load_stats():
    if not GH_TOKEN:
        return {}
    try:
        res = _gh_api("GET", "/repos/%s/contents/%s?ref=%s" % (GH_REPO, GH_PATH, GH_BRANCH))
        _STATE["sha"] = res.get("sha")
        import base64
        return json.loads(base64.b64decode(res.get("content") or "").decode("utf-8"))
    except Exception:
        return {}


def save_stats():
    # сбрасываем в GitHub асинхронно (раз в 20 секунд), чтобы не долбить API
    _STATE["dirty"] = True


def _flush_state():
    global STATS
    if not GH_TOKEN or not _STATE.get("dirty"):
        return
    try:
        import base64
        content = base64.b64encode(json.dumps(STATS, ensure_ascii=False).encode("utf-8")).decode("ascii")
        payload = {"message": "bot state update", "content": content, "branch": GH_BRANCH}
        if _STATE.get("sha"):
            payload["sha"] = _STATE["sha"]
        res = _gh_api("PUT", "/repos/%s/contents/%s" % (GH_REPO, GH_PATH), payload)
        _STATE["sha"] = (res.get("content") or {}).get("sha") or _STATE.get("sha")
        _STATE["dirty"] = False
    except Exception:
        pass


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


def pick_questions(uid, cat_id=None, doc_id=None, limit=ROUND_LIMIT, mode="auto"):
    if mode == "problems":
        pool = problem_questions(uid, cat_id, doc_id)
        if not pool:
            pool = pool_for(cat_id, doc_id)
        random.shuffle(pool)
        return pool[:limit]

    pool = pool_for(cat_id, doc_id)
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


# ------------------------------------------------- синхронизация бот<->мини-апп (ntfy.sh)
SYNC_PATH = os.path.join(BASE, "sync.json")
try:
    with open(SYNC_PATH, encoding="utf-8") as _f:
        SYNC = json.load(_f)
except Exception:
    SYNC = {}
SYNC_URL = (SYNC.get("url") or "https://ntfy.sh").rstrip("/")
SYNC_TOPIC = SYNC.get("topic") or ""
GLOBAL_TOPIC = SYNC.get("globalTopic") or ""
SYNC_SID = "bot"
SYNC_DIRTY = {}
TEST_UIDS = {999999}
SYNC_LAST_TIME = 0
SYNC_TICK = 0
CHUNK = 2800


def _ntfy_post(message, topic=None):
    t = topic or SYNC_TOPIC
    if not t:
        return False
    try:
        req = urllib.request.Request(
            "%s/%s" % (SYNC_URL, t),
            data=message.encode("utf-8"),
            headers={"Content-Type": "text/plain", "User-Agent": "pravomin-bot"},
            method="POST",
        )
        urllib.request.urlopen(req, timeout=15, context=CTX).read()
        return True
    except Exception:
        return False


def _ntfy_poll(since="all"):
    if not SYNC_TOPIC:
        return []
    try:
        req = urllib.request.Request(
            "%s/%s/json?poll=1&since=%s" % (SYNC_URL, SYNC_TOPIC, since),
            headers={"User-Agent": "pravomin-bot"},
        )
        raw = urllib.request.urlopen(req, timeout=20, context=CTX).read().decode("utf-8", "replace")
        out = []
        for line in raw.splitlines():
            try:
                m = json.loads(line)
            except Exception:
                continue
            if m.get("event") == "message" and m.get("message"):
                out.append(m)
        return out
    except Exception:
        return []


def _state_payload(uid):
    st = user_stats(uid)
    per = []
    for qid, pq in st.get("perQ", {}).items():
        pq = _pq_normalized(pq)
        per.append([qid, pq.get("a", 0), pq.get("r", 0), pq.get("w", 0),
                    pq.get("since", 0), pq.get("last", 0)])
    return {"v": 1, "sid": SYNC_SID, "ts": int(time.time() * 1000), "uid": int(uid),
            "lastActive": st.get("lastActive", 0), "dayStreak": st.get("dayStreak", 0),
            "lastDay": st.get("lastDay", ""),
            "resetAt": st.get("resetAt", 0),
            "rounds": (st.get("rounds") or [])[-10:], "perQ": per}


def sync_publish(uid):
    if not SYNC_TOPIC:
        return
    try:
        raw = json.dumps(_state_payload(uid), ensure_ascii=False, separators=(",", ":"))
        if len(raw) <= CHUNK:
            _ntfy_post(raw)
            return
        ts = int(time.time() * 1000)
        n = (len(raw) + CHUNK - 1) // CHUNK
        for i in range(n):
            msg = json.dumps({"v": 1, "bid": "%d" % ts, "n": n, "p": i,
                              "d": raw[i * CHUNK:(i + 1) * CHUNK]}, ensure_ascii=False)
            _ntfy_post(msg)
    except Exception:
        pass


def _recompute_aggregates(st):
    per = st.setdefault("perQ", {})
    answered = right = 0
    percat = {}
    for qid, pq in per.items():
        pq = _pq_normalized(pq)
        answered += pq.get("a", 0)
        right += pq.get("r", 0)
        q = QBY_ID.get(qid)
        if q:
            pc = percat.setdefault(q["cat"], {"answered": 0, "right": 0})
            pc["answered"] += pq.get("a", 0)
            pc["right"] += pq.get("r", 0)
    st["answered"] = answered
    st["right"] = right
    st["perCat"] = percat


def sync_merge_remote(uid, remote):
    try:
        if int(remote.get("uid") or 0) != int(uid):
            return False
    except Exception:
        return False
    st = user_stats(uid)
    local = st.setdefault("perQ", {})
    changed = False
    nm = str(remote.get("name") or "").strip()[:32]
    anon = bool(remote.get("anon"))
    if nm and st.get("name") != nm:
        st["name"] = nm
        changed = True
    if bool(st.get("anon")) != anon:
        st["anon"] = anon
        changed = True
    r_ra = int(remote.get("resetAt") or 0)
    l_ra = int(st.get("resetAt") or 0)
    if r_ra > l_ra:
        st["perQ"] = {}
        st["rounds"] = []
        st["perCat"] = {}
        st["answered"] = 0
        st["right"] = 0
        st["dayStreak"] = 0
        st["lastDay"] = ""
        st["resetAt"] = r_ra
        local = st["perQ"]
        changed = True
    for item in remote.get("perQ") or []:
        try:
            qid, a, r, w, since, last = item
        except Exception:
            continue
        cur = _pq_normalized(local.get(qid) or {"a": 0, "r": 0})
        cur_last = int(cur.get("last") or 0)
        if int(last or 0) > cur_last or (
                int(last or 0) == cur_last and
                (cur.get("a"), cur.get("r"), cur.get("w"), cur.get("since")) !=
                (int(a), int(r), int(w), int(since))):
            local[qid] = {"a": int(a), "r": int(r), "w": int(w),
                          "since": int(since), "last": int(last or 0)}
            changed = True
    if int(remote.get("lastActive") or 0) > int(st.get("lastActive") or 0):
        st["lastActive"] = int(remote["lastActive"])
        st["remindCount"] = 0  # активность в мини-аппе тоже сбрасывает напоминания
        changed = True
    if int(remote.get("dayStreak") or 0) > int(st.get("dayStreak") or 0):
        st["dayStreak"] = int(remote["dayStreak"])
        changed = True
    if str(remote.get("lastDay") or "") > str(st.get("lastDay") or ""):
        st["lastDay"] = str(remote["lastDay"])
        changed = True
    rounds = st.setdefault("rounds", [])
    seen = {(r.get("when"), r.get("right"), r.get("total")) for r in rounds}
    for r in (remote.get("rounds") or [])[-10:]:
        key = (r.get("when"), r.get("right"), r.get("total"))
        if key not in seen:
            rounds.append(r)
            seen.add(key)
            changed = True
    st["rounds"] = rounds[-10:]
    if changed:
        _recompute_aggregates(st)
        save_stats()
    return changed


def sync_pull():
    global SYNC_LAST_TIME
    if not SYNC_TOPIC:
        return
    since = "all" if not SYNC_LAST_TIME else str(max(0, SYNC_LAST_TIME - 2))
    msgs = _ntfy_poll(since)
    for m in msgs:
        try:
            t = int(m.get("time") or 0)
            if t > SYNC_LAST_TIME:
                SYNC_LAST_TIME = t
        except Exception:
            pass
    chunks = {}
    states = []
    for m in msgs:
        try:
            obj = json.loads(m.get("message") or "")
        except Exception:
            continue
        if not isinstance(obj, dict) or obj.get("v") != 1:
            continue
        if obj.get("sid") == SYNC_SID:
            continue
        if "bid" in obj:
            c = chunks.setdefault(str(obj.get("bid")), {"n": obj.get("n"), "p": {}})
            c["p"][int(obj.get("p") or 0)] = obj.get("d") or ""
        else:
            states.append(obj)
    for bid, c in chunks.items():
        n = int(c.get("n") or 0)
        if n and len(c.get("p", {})) == n:
            try:
                states.append(json.loads("".join(c["p"][i] for i in range(n))))
            except Exception:
                pass
    for remote in states:
        try:
            uid = int(remote.get("uid") or 0)
            if not uid or uid in TEST_UIDS:
                continue
            user_stats(uid)
            sync_merge_remote(uid, remote)
        except Exception:
            continue


def publish_global():
    """Публикует сводку: всего участников, онлайн и топ рейтинга."""
    if not GLOBAL_TOPIC:
        return
    try:
        now = int(time.time() * 1000)
        online = 0
        total = 0
        rows = []
        with STATS_LOCK:
            items = list(STATS.items())
        for _uid, st in items:
            try:
                if not (st.get("answered") or st.get("lastActive")):
                    continue
                total += 1
                if now - int(st.get("lastActive") or 0) < 10 * 60 * 1000:
                    online += 1
                r = int(st.get("right") or 0)
                a = int(st.get("answered") or 0)
                if r <= 0:
                    continue
                if st.get("anon"):
                    nm = "Аноним"
                else:
                    nm = str(st.get("name") or "").strip() or "Участник"
                rows.append({"n": nm[:32], "r": r, "a": a,
                             "s": int(st.get("dayStreak") or 0)})
            except Exception:
                continue
        rows.sort(key=lambda x: (-x["r"], -x["a"]))
        snap = {"v": 2, "kind": "global", "ts": now, "total": total,
                "online": online, "top": rows[:50]}
        raw = json.dumps(snap, ensure_ascii=False, separators=(",", ":"))
        if len(raw) > 3800:
            snap["top"] = rows[:20]
            raw = json.dumps(snap, ensure_ascii=False, separators=(",", ":"))
        _ntfy_post(raw, topic=GLOBAL_TOPIC)
    except Exception:
        pass


def sync_loop():
    global SYNC_TICK
    time.sleep(12)
    # после перезапуска сразу отдаём приложению сохранённое состояние
    for uid in list(STATS.keys()):
        try:
            sync_publish(int(uid))
        except Exception:
            pass
    while True:
        try:
            for uid in list(SYNC_DIRTY.keys()):
                SYNC_DIRTY.pop(uid, None)
                sync_publish(uid)
            SYNC_TICK += 1
            if SYNC_TICK % 3 == 1:
                sync_pull()
            if SYNC_TICK % 12 == 0:
                publish_global()
            if SYNC_TICK % 180 == 0:
                # редкий «пульс» состояния: лимит ntfy.sh — 250 сообщений/сутки на IP
                for uid in list(STATS.keys()):
                    try:
                        sync_publish(int(uid))
                    except Exception:
                        pass
        except Exception:
            pass
        time.sleep(10)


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
    pc = problem_count(uid, cat_id)
    if pc:
        text += "\n⚠️ Проблемных здесь: <b>%d</b>." % pc
    rows = []
    for d in cat["docs"]:
        rows.append([{"text": "%s (%d)" % (
            d.get("short") or d["title"], len(d["questions"])),
            "callback_data": "d:%s:%s" % (cat_id, d["id"])}])
    rows.append([{"text": "📚 Вся категория (10 вопросов)", "callback_data": "d:%s:" % cat_id}])
    if pc:
        rows.append([{"text": "🔁 Проблемные в категории (%d)" % pc,
                      "callback_data": "pc:%s" % cat_id}])
    rows.append([{"text": "‹ Меню", "callback_data": "m"}])
    return text, kbd(rows)


def question_body(q, i, total):
    return ("<b>Вопрос %d из %d</b>\n<i>%s</i>\n\n<b>%s</b>\n\n%s" % (
        i + 1, total, esc(q.get("docShort", "")), esc(q["q"]),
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
def start_quiz(uid, cat_id=None, doc_id=None, limit=ROUND_LIMIT, mode="auto"):
    qs = pick_questions(uid, cat_id, doc_id, limit, mode)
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
                    chat_id = st.get("chatId") or int(uid_s)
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
        "/stats — кратко о прогрессе\n\n"
        "Весь тренажёр — в мини-приложении: темы, экзамен, проблемные вопросы, рейтинг.")


def dispatch(update):
    if "callback_query" in update:
        return on_callback(update["callback_query"])
    msg = update.get("message") or {}
    if not msg:
        return
    chat_id = msg.get("chat", {}).get("id")
    uid = msg.get("from", {}).get("id") or chat_id
    text = (msg.get("text") or "").strip()
    if not text:
        return
    touch_activity(uid, chat_id)
    cmd = text.split()[0].split("@")[0].lower()
    if cmd == "/start":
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
    touch_activity(uid, chat_id)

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
    print("bot polling started pid=%d (reminders on)" % os.getpid(), flush=True)
    backoff = 2
    while True:
        try:
            res = api("getUpdates", {"offset": offset, "timeout": 15,
                                     "allowed_updates": ["message", "callback_query"]},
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
    start_quiz(uid, "kadry", "prikaz444", ROUND_LIMIT)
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
    if os.environ.get("GITHUB_ACTIONS") == "true" and _has_other_run():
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
