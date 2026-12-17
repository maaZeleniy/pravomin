"""Юнит/реплей-тесты бота @pravovs_bot.

Полностью офлайн: сеть не используется, Telegram/ Supabase-вызовы подменяются
фейками, состояние (STATS/QUIZ) сбрасывается между тестами.

Запуск:
    python3 -m unittest discover -s tests -p 'test_*.py' -v
"""

import copy
import importlib.util
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BOT_PATH = os.path.join(ROOT, "bot", "bot_gh.py")

CALLBACK_MAX = 64  # жёсткий лимит Telegram на callback_data, байты


def _load_bot():
    """Импорт bot/bot_gh.py по пути: модуль не требует сети на импорте."""
    old = sys.dont_write_bytecode
    sys.dont_write_bytecode = True  # не оставляем .pyc в репозитории
    try:
        spec = importlib.util.spec_from_file_location("botgh", BOT_PATH)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.dont_write_bytecode = old


m = _load_bot()

UID = 1
CHAT = UID


class FakeApi:
    """Замена m.api: копит вызовы, никогда не ходит в сеть."""

    def __init__(self):
        self.calls = []

    def __call__(self, method, params, timeout=30):
        self.calls.append((method, params))
        return {"ok": True, "result": True}

    def methods(self):
        return [name for name, _params in self.calls]

    def params_of(self, method):
        return [p for name, p in self.calls if name == method]


class BotTestCase(unittest.TestCase):
    """База: подмена api/tg_send/tg_edit/_sb_post и чистое состояние."""

    def setUp(self):
        self._saved = {
            "api": m.api,
            "tg_send": m.tg_send,
            "tg_edit": m.tg_edit,
            "_sb_post": m._sb_post,
            "TEST_MODE": m.TEST_MODE,
            "STATS": copy.deepcopy(m.STATS),
            "QUIZ": copy.deepcopy(m.QUIZ),
            "SYNC_DIRTY": dict(m.SYNC_DIRTY),
            "dirty": dict(m._STATE),
        }
        m.STATS.clear()
        m.QUIZ.clear()
        m.SYNC_DIRTY.clear()
        m.TEST_MODE = True
        self.reset_transport()

    def tearDown(self):
        m.api = self._saved["api"]
        m.tg_send = self._saved["tg_send"]
        m.tg_edit = self._saved["tg_edit"]
        m._sb_post = self._saved["_sb_post"]
        m.TEST_MODE = self._saved["TEST_MODE"]
        m.STATS.clear()
        m.STATS.update(self._saved["STATS"])
        m.QUIZ.clear()
        m.QUIZ.update(self._saved["QUIZ"])
        m.SYNC_DIRTY.clear()
        m.SYNC_DIRTY.update(self._saved["SYNC_DIRTY"])
        m._STATE.clear()
        m._STATE.update(self._saved["dirty"])

    # -- инфраструктура ---------------------------------------------------
    def reset_transport(self):
        self.api = FakeApi()
        self.sent = []
        self.edited = []
        self.sb_posts = []
        m.api = self.api
        m.tg_send = self._fake_send
        m.tg_edit = self._fake_edit
        m._sb_post = self._fake_sb_post

    def _fake_send(self, chat_id, text, kb=None):
        self.sent.append((chat_id, text, kb))
        return {"ok": True, "result": {"message_id": 1}}

    def _fake_edit(self, chat_id, message_id, text, kb=None):
        self.edited.append((chat_id, message_id, text, kb))
        return {"ok": True, "result": True}

    def _fake_sb_post(self, path, rows):
        self.sb_posts.append((path, rows))
        return True

    def fresh_user(self):
        m.STATS.clear()
        m.QUIZ.clear()
        self.reset_transport()

    # -- проверки клавиатур ----------------------------------------------
    def kb_buttons(self, kb):
        """Проверяет структуру inline-клавиатуры, возвращает callback_data."""
        self.assertIsInstance(kb, dict, "клавиатура должна быть dict")
        rows = kb.get("inline_keyboard")
        self.assertIsInstance(rows, list, "нет inline_keyboard")
        self.assertTrue(rows, "клавиатура пустая")
        found = []
        for ri, row in enumerate(rows):
            self.assertIsInstance(row, list, "строка %d не список" % ri)
            self.assertTrue(row, "строка %d пустая" % ri)
            for btn in row:
                self.assertIsInstance(btn, dict, "кнопка не dict: %r" % (btn,))
                text = btn.get("text")
                self.assertIsInstance(text, str, "текст кнопки не str: %r" % (btn,))
                self.assertTrue(text.strip(), "пустой текст кнопки: %r" % (btn,))
                if "callback_data" in btn:
                    cd = btn["callback_data"]
                    self.assertIsNotNone(cd, "callback_data is None")
                    self.assertIsInstance(cd, str, "callback_data не str: %r" % (cd,))
                    self.assertTrue(cd, "пустой callback_data")
                    self.assertLessEqual(len(cd.encode("utf-8")), CALLBACK_MAX,
                                         "callback_data длиннее %d байт: %r" % (CALLBACK_MAX, cd))
                    found.append(cd)
                elif "url" in btn:
                    self.assertTrue(str(btn["url"]).startswith("https://"),
                                    "кнопка-ссылка без https: %r" % (btn,))
                else:
                    self.assertIn("web_app", btn,
                                  "кнопка без callback_data, url и без web_app: %r" % (btn,))
        return found

    def views(self, uid=UID):
        """Все экраны бота: пары (имя, (text, kb))."""
        out = [
            ("menu", m.menu_view(uid)),
            ("menu_plain", m.menu_view()),
            ("start", m.start_view(uid)),
            ("stats", m.stats_view(uid)),
            ("support", m.support_view()),
        ]
        for cat_id in m.CATS:
            out.append(("category:" + cat_id, m.category_view(uid, cat_id)))
        if not m.QUIZ.get(uid) and not m.start_quiz(uid, "sluzhba"):
            raise AssertionError("не удалось начать раунд для question_view")
        q = m.QUIZ[uid]["qs"][0]
        out.append(("question", m.question_view(uid)))
        ans_ok = m.answer_view(uid, q["answer"])
        out.append(("answer_right", (ans_ok[0], ans_ok[1])))
        ans_bad = m.answer_view(uid, (q["answer"] + 1) % 4)
        out.append(("answer_wrong", (ans_bad[0], ans_bad[1])))
        m.QUIZ[uid]["wrong"] = [q]
        m.QUIZ[uid]["right"] = 1
        out.append(("result", m.result_view(uid)))
        return out

    def all_callback_data(self):
        data = []
        for _name, (text, kb) in self.views():
            for cd in self.kb_buttons(kb):
                if cd not in data:
                    data.append(cd)
        return data

    # -- апдейты Telegram -------------------------------------------------
    def message(self, text, uid=UID, chat=CHAT):
        return {"update_id": 1, "message": {
            "message_id": 5, "date": 0, "text": text,
            "chat": {"id": chat, "type": "private"},
            "from": {"id": uid, "is_bot": False},
        }}

    def callback(self, data, uid=UID, chat=CHAT):
        return {"id": "cq-1", "from": {"id": uid}, "data": data,
                "chat_instance": "ci-1",
                "message": {"message_id": 7, "chat": {"id": chat, "type": "private"}}}


# ============================================================== импорт банка
class TestBank(BotTestCase):
    def test_module_loaded_offline(self):
        self.assertTrue(os.path.exists(BOT_PATH))
        self.assertTrue(os.path.exists(m.DATA_PATH))
        self.assertTrue(m.DATA_PATH.endswith("bank.json"), m.DATA_PATH)
        self.assertGreater(len(m.QBY_ID), 0)

    def test_qby_id_matches_bank_total(self):
        self.assertEqual(len(m.QBY_ID), m.DATA.get("total"))
        self.assertEqual(len(m.DATA["categories"]), len(m.CATS))
        self.assertGreaterEqual(len(m.CATS), 4)

    def test_every_question_is_well_formed(self):
        cat_ids = set(m.CATS)
        for qid, q in m.QBY_ID.items():
            with self.subTest(qid=qid):
                self.assertEqual(q["id"], qid)
                self.assertIn(q["cat"], cat_ids)
                self.assertTrue(str(q.get("q") or "").strip())
                self.assertTrue(str(q.get("docShort") or "").strip())
                self.assertEqual(len(q["options"]), 4)
                self.assertIsInstance(q["answer"], int)
                self.assertGreaterEqual(q["answer"], 0)
                self.assertLess(q["answer"], len(q["options"]))
                for opt in q["options"]:
                    self.assertTrue(str(opt).strip())

    def test_every_doc_has_requisites(self):
        for cat in m.DATA["categories"]:
            for doc in cat["docs"]:
                with self.subTest(doc=doc["id"]):
                    label = str(doc.get("label") or "")
                    self.assertRegex(label, r"№ .+ от \d{2}\.\d{2}\.\d{4}")
                    if doc.get("repealed"):
                        self.assertTrue(str(doc.get("replaced_by") or "").strip())
                    else:
                        self.assertRegex(str(doc.get("redaction") or ""),
                                         r"^ред\. от \d{2}\.\d{2}\.\d{4}$")

    def test_pool_for_matches_docs(self):
        total = 0
        for cat_id, cat in m.CATS.items():
            with self.subTest(cat=cat_id):
                pool = m.pool_for(cat_id)
                expected = sum(len(d["questions"]) for d in cat["docs"])
                self.assertEqual(len(pool), expected)
                self.assertEqual({q["cat"] for q in pool}, {cat_id})
                total += len(pool)
                for d in cat["docs"]:
                    doc_pool = m.pool_for(cat_id, d["id"])
                    self.assertEqual(len(doc_pool), len(d["questions"]))
                    self.assertTrue(all(q["id"] in m.QBY_ID for q in doc_pool))
        self.assertEqual(total, len(m.QBY_ID))


# ================================================================= подборка
class TestPickQuestions(BotTestCase):
    def test_limit_and_unique(self):
        qs = m.pick_questions(UID)
        self.assertEqual(len(qs), min(m.ROUND_LIMIT, len(m.QBY_ID)))
        ids = [q["id"] for q in qs]
        self.assertEqual(len(ids), len(set(ids)), "дубли в раунде")
        self.assertTrue(all(i in m.QBY_ID for i in ids))

    def test_custom_limit(self):
        qs = m.pick_questions(UID, None, None, 3)
        self.assertEqual(len(qs), 3)

    def test_category_filter(self):
        for cat_id in m.CATS:
            with self.subTest(cat=cat_id):
                qs = m.pick_questions(UID, cat_id)
                self.assertEqual(len(qs), min(m.ROUND_LIMIT, len(m.pool_for(cat_id))))
                self.assertEqual({q["cat"] for q in qs}, {cat_id})

    def test_document_filter(self):
        cat = m.CATS["sluzhba"]
        doc = cat["docs"][0]
        expected = {q["id"] for q in doc["questions"]}
        qs = m.pick_questions(UID, "sluzhba", doc["id"])
        self.assertTrue(qs)
        self.assertTrue({q["id"] for q in qs} <= expected)

    def test_problems_mode_prefers_problems(self):
        picked = []
        for q in list(m.QBY_ID.values())[:3]:
            m.record_answer(UID, q, False)
            picked.append(q["id"])
        qs = m.pick_questions(UID, None, None, 3, "problems")
        self.assertEqual({q["id"] for q in qs}, set(picked))

    def test_problems_mode_falls_back_to_full_pool(self):
        qs = m.pick_questions(UID, None, None, 5, "problems")
        self.assertEqual(len(qs), 5)
        self.assertEqual(len({q["id"] for q in qs}), 5)

    def test_unseen_before_answered(self):
        q = list(m.QBY_ID.values())[0]
        m.record_answer(UID, q, True)
        qs = m.pick_questions(UID, None, None, 5)
        self.assertNotIn(q["id"], [x["id"] for x in qs], "отвеченный вопрос попал раньше невиданных")


# ================================================================== прогресс
class TestProgress(BotTestCase):
    def test_wrong_answer_marks_problem(self):
        q = list(m.QBY_ID.values())[0]
        m.record_answer(UID, q, False)
        st = m.user_stats(UID)
        pq = st["perQ"][q["id"]]
        self.assertTrue(m.is_problem(pq))
        self.assertEqual(m.problem_count(UID), 1)
        self.assertEqual(m.resolved_total(UID), 0)
        self.assertEqual(st["answered"], 1)
        self.assertEqual(st["right"], 0)

    def test_two_right_answers_resolve_problem(self):
        q = list(m.QBY_ID.values())[0]
        m.record_answer(UID, q, False)
        st = m.user_stats(UID)
        self.assertTrue(m.is_problem(st["perQ"][q["id"]]))

        m.record_answer(UID, q, True)
        self.assertTrue(m.is_problem(st["perQ"][q["id"]]),
                        "одного верного ответа недостаточно")
        self.assertEqual(m.problem_count(UID), 1)

        m.record_answer(UID, q, True)
        self.assertFalse(m.is_problem(st["perQ"][q["id"]]),
                         "два верных подряд должны снимать проблемность")
        self.assertEqual(m.problem_count(UID), 0)
        self.assertEqual(m.resolved_total(UID), 1)
        self.assertEqual(st["answered"], 3)
        self.assertEqual(st["right"], 2)

    def test_wrong_again_resets_resolution(self):
        q = list(m.QBY_ID.values())[0]
        m.record_answer(UID, q, False)
        m.record_answer(UID, q, True)
        m.record_answer(UID, q, False)
        st = m.user_stats(UID)
        self.assertEqual(st["perQ"][q["id"]]["since"], 0)
        self.assertTrue(m.is_problem(st["perQ"][q["id"]]))
        self.assertEqual(m.problem_count(UID), 1)
        self.assertEqual(m.resolved_total(UID), 0)

    def test_per_category_and_streak(self):
        q = m.pool_for("sluzhba")[0]
        m.record_answer(UID, q, True)
        m.record_answer(UID, q, False)
        st = m.user_stats(UID)
        self.assertEqual(st["perCat"]["sluzhba"]["answered"], 2)
        self.assertEqual(st["perCat"]["sluzhba"]["right"], 1)
        self.assertEqual(st["dayStreak"], 1)
        self.assertEqual(st["lastDay"], m.today_str())

    def test_stats_isolated_per_user(self):
        q = list(m.QBY_ID.values())[0]
        m.record_answer(UID, q, False)
        self.assertEqual(m.problem_count(UID), 1)
        self.assertEqual(m.problem_count(UID + 1), 0)
        self.assertEqual(m.user_stats(UID + 1)["answered"], 0)


# =================================================================== экраны
class TestViews(BotTestCase):
    def test_all_views_non_empty_and_keyboards_valid(self):
        for name, (text, kb) in self.views():
            with self.subTest(view=name):
                self.assertIsInstance(text, str)
                self.assertTrue(text.strip(), "пустой текст экрана")
                self.assertLessEqual(len(text), 5000, "слишком длинное сообщение")
                self.kb_buttons(kb)

    def test_no_none_in_keyboards(self):
        for name, (_text, kb) in self.views():
            with self.subTest(view=name):
                for row in kb["inline_keyboard"]:
                    for btn in row:
                        self.assertNotIn(None, btn.values(), "%s: None в кнопке" % name)

    def test_menu_lists_categories_and_stats(self):
        text, kb = m.menu_view(UID)
        self.assertIn(str(len(m.QBY_ID)), text)
        self.assertIn("Отвечено", text)
        cbs = self.kb_buttons(kb)
        self.assertIn("x", cbs)
        self.assertIn("st", cbs)
        for cat_id in m.CATS:
            self.assertIn("c:" + cat_id, cbs)

    def test_menu_shows_problems_entry(self):
        q = list(m.QBY_ID.values())[0]
        m.record_answer(UID, q, False)
        text, kb = m.menu_view(UID)
        self.assertIn("Проблемных", text)
        self.assertIn("p", self.kb_buttons(kb))

    def test_start_view(self):
        text, kb = m.start_view(UID)
        self.assertTrue(text.strip())
        self.assertIn("тренажёр", text.lower())
        self.kb_buttons(kb)

    def test_stats_view(self):
        q = m.pool_for("sluzhba")[0]
        m.record_answer(UID, q, False)
        text, kb = m.stats_view(UID)
        self.assertIn("Отвечено", text)
        self.assertIn("sluzhba", m.CATS)
        cbs = self.kb_buttons(kb)
        self.assertIn("m", cbs)

    def test_category_view(self):
        for cat_id, cat in m.CATS.items():
            with self.subTest(cat=cat_id):
                text, kb = m.category_view(UID, cat_id)
                self.assertIn(cat["title"], text)
                for d in cat["docs"]:
                    self.assertIn(str(d.get("label") or d.get("short") or d["title"]), text)
                    if d.get("redaction"):
                        self.assertIn(str(d["redaction"]), text)
                cbs = self.kb_buttons(kb)
                self.assertIn("m", cbs)
                self.assertIn("d:%s:" % cat_id, cbs)
                for d in cat["docs"]:
                    self.assertIn("di:%s:%s" % (cat_id, d["id"]), cbs)

    def test_doc_info_view(self):
        for cat_id, cat in m.CATS.items():
            for doc in cat["docs"]:
                with self.subTest(cat=cat_id, doc=doc["id"]):
                    text, kb = m.doc_info_view(UID, cat_id, doc["id"])
                    self.assertIn(doc.get("label") or doc["title"], text)
                    if doc.get("redaction"):
                        self.assertIn(doc["redaction"], text)
                    if doc.get("summary"):
                        self.assertIn(doc["summary"][:40], text)
                    cbs = self.kb_buttons(kb)
                    self.assertIn("d:%s:%s" % (cat_id, doc["id"]), cbs)
                    self.assertIn("c:%s" % cat_id, cbs)

    def test_question_view_layout(self):
        self.assertTrue(m.start_quiz(UID, "sluzhba"))
        text, kb = m.question_view(UID)
        self.assertIn("Вопрос 1 из", text)
        self.assertRegex(text, r"№ [^ ]+ от \d{2}\.\d{2}\.\d{4}")  # реквизиты документа (№ 444, № 76-ФЗ и т.п.)
        self.assertTrue("ред. от" in text or "утратил силу" in text)  # редакция/статус
        self.assertTrue(text.strip())
        cbs = self.kb_buttons(kb)
        for i in range(4):
            self.assertIn("a:%d" % i, cbs)
        self.assertIn("m", cbs)

    def test_answer_view_right_and_wrong(self):
        self.assertTrue(m.start_quiz(UID, "sluzhba"))
        q = m.QUIZ[UID]["qs"][0]
        right = m.answer_view(UID, q["answer"])
        self.assertEqual(len(right), 4)
        self.assertTrue(right[2])
        self.assertEqual(right[3]["id"], q["id"])
        self.assertIn("Верно", right[0])
        self.kb_buttons(right[1])

        wrong = m.answer_view(UID, (q["answer"] + 1) % 4)
        self.assertFalse(wrong[2])
        self.assertIn("Неверно", wrong[0])
        self.assertIn(m.esc(q["options"][q["answer"]]), wrong[0])
        self.assertIn("n", self.kb_buttons(wrong[1]))

    def test_result_view(self):
        self.assertTrue(m.start_quiz(UID, "sluzhba"))
        qz = m.QUIZ[UID]
        qz["right"] = 1
        qz["wrong"] = [qz["qs"][0]]
        text, kb = m.result_view(UID)
        self.assertIn("Результат", text)
        self.assertLessEqual(len(text), 4000)
        cbs = self.kb_buttons(kb)
        for cd in ("w", "r", "m"):
            self.assertIn(cd, cbs)

    def test_support_view_tiers(self):
        text, kb = m.support_view()
        self.assertTrue(text.strip())
        cbs = self.kb_buttons(kb)
        self.assertEqual(cbs, ["sup:%d" % n for n in m.SUPPORT_TIERS])
        for tier in m.SUPPORT_TIERS:
            self.assertIsInstance(tier, int)

    def test_helpers(self):
        self.assertEqual(m.esc("<a&b>"), "&lt;a&amp;b&gt;")
        self.assertEqual(m.streak_text({}), "")
        self.assertEqual(m.streak_text({"dayStreak": 0}), "")
        self.assertIn("1", m.streak_text({"dayStreak": 1}))
        self.assertIn("день", m.streak_text({"dayStreak": 1}))
        self.assertIn("дня", m.streak_text({"dayStreak": 3}))
        self.assertIn("дней", m.streak_text({"dayStreak": 5}))
        self.assertEqual(m.last_round_text({}), "")
        self.assertIn("3/10", m.last_round_text({"rounds": [{"right": 3, "total": 10}]}))
        self.assertRegex(m.today_str(), r"^\d{4}-\d{2}-\d{2}$")


# ============================================================== напоминания
class TestReminders(BotTestCase):
    def test_inactive_reminder(self):
        m.record_answer(UID, list(m.QBY_ID.values())[0], False)
        st = m.user_stats(UID)
        text = m.reminder_text(st, m.problem_count(UID), "inactive")
        self.assertTrue(text.strip())
        self.assertIn("Прогресс", text)
        self.assertIn("Проблемных", text)

    def test_streak_reminder(self):
        st = m.user_stats(UID)
        st["dayStreak"] = 3
        text = m.reminder_text(st, 0, "streak")
        self.assertTrue(text.strip())
        self.assertIn("3", text)
        self.assertIn("дня", text)

    def test_unknown_kind_is_empty(self):
        self.assertEqual(m.reminder_text(m.user_stats(UID), 0, "whatever"), "")

    def test_no_evening_reminder_after_activity_today(self):
        # условие вечернего напоминания в reminder_loop:
        #   dayStreak > 0 and lastDay != today and remindDay != today and hour >= 18
        self.assertEqual(m.user_stats(UID)["dayStreak"], 0)
        m.record_answer(UID, list(m.QBY_ID.values())[0], True)
        st = m.user_stats(UID)
        day = m.today_str()
        self.assertEqual(st["lastDay"], day)
        self.assertGreater(st["dayStreak"], 0)
        self.assertFalse(st["lastDay"] != day, "после активности сегодня напоминание не шлётся")


# ================================================================= диспетчер
class TestDispatch(BotTestCase):
    def test_statistics_and_activity_are_private(self):
        m.dispatch(self.message("/start"))
        known = copy.deepcopy(m.STATS)
        self.reset_transport()
        for kind in ("group", "supergroup", "channel", None):
            with self.subTest(kind=kind):
                update = self.message("/stats")
                update["message"]["chat"] = {"id": -100, "type": kind}
                m.dispatch(update)
                self.assertEqual(m.STATS, known)
                self.assertFalse(self.sent)

    def test_private_context_required_for_callbacks(self):
        for chat in ({"type": "group", "id": -100}, {"type": "private", "id": 2}, {}):
            callback = self.callback("st")
            callback["message"]["chat"] = chat
            m.dispatch({"callback_query": callback})
        self.assertFalse(m.STATS)
        self.assertFalse(self.sent)
        self.assertFalse(self.edited)
        self.assertEqual(self.api.methods(), ["answerCallbackQuery"] * 3)

    def test_reminder_requires_same_person(self):
        self.assertTrue(m._personal_destination(UID, UID))
        for previous in (None, -100, 0, 2, "1", True):
            self.assertFalse(m._personal_destination(UID, previous))

    def test_direct_message_restores_personal_route(self):
        m.user_stats(UID)["chatId"] = -100
        m.dispatch(self.message("/stats"))
        self.assertEqual(m.user_stats(UID)["chatId"], UID)
        self.assertEqual(self.sent[0][0], UID)

    def test_commands_send_messages(self):
        for cmd in ("/start", "/start support", "/menu", "/stats", "/progress",
                    "/support", "/help", "/start@pravovs_bot", "просто текст"):
            with self.subTest(cmd=cmd):
                self.fresh_user()
                m.dispatch(self.message(cmd))
                self.assertTrue(self.sent, "на %r бот ничего не отправил" % cmd)
                self.assertNotIn("sendInvoice", self.api.methods())
                self.assertNotIn("answerCallbackQuery", self.api.methods())
                self.assertFalse(self.api.calls, "команда %r ходила в Telegram API" % cmd)

    def test_start_and_stats_payloads(self):
        m.dispatch(self.message("/start"))
        chat_id, text, kb = self.sent[-1]
        self.assertEqual(chat_id, CHAT)
        self.assertTrue(text.strip())
        if kb:
            self.kb_buttons(kb)

        self.fresh_user()
        m.dispatch(self.message("/stats"))
        chat_id, text, _kb = self.sent[-1]
        self.assertEqual(chat_id, CHAT)
        self.assertIn("Отвечено", text)

    def test_help_and_unknown_are_harmless(self):
        for text in ("/help", "/nonsense", ""):
            with self.subTest(text=text):
                self.fresh_user()
                m.dispatch(self.message(text))
                self.assertFalse(self.api.calls)

    def test_empty_updates_do_not_crash(self):
        for update in ({}, {"message": {}}, {"message": {"text": None}},
                       {"message": {"chat": {"id": CHAT}}}):
            with self.subTest(update=update):
                self.assertIsNone(m.dispatch(update))

    def test_dispatch_routes_callbacks(self):
        m.dispatch({"update_id": 1, "callback_query": self.callback("st")})
        self.assertIn("answerCallbackQuery", self.api.methods())
        self.assertTrue(self.sent)

    def test_all_generated_callbacks_route_without_exception(self):
        extras = ["a:0", "a:1", "a:2", "a:3", "n", "w", "r", "m", "x", "p", "st",
                  "d:sluzhba:", "d:sluzhba:prikaz444", "pc:sluzhba", "c:sluzhba",
                  "sup:25", "sup:100", "unknown:data"]
        datas = self.all_callback_data()
        for cd in extras:
            if cd not in datas:
                datas.append(cd)
        self.assertTrue(datas)
        for data in datas:
            with self.subTest(data=data):
                self.fresh_user()
                self.assertTrue(m.start_quiz(UID, "sluzhba"))
                if data == "w":
                    m.QUIZ[UID]["wrong"] = [m.QUIZ[UID]["qs"][0]]
                try:
                    m.on_callback(self.callback(data))
                except Exception as exc:  # noqa: BLE001 - это и есть проверка
                    self.fail("on_callback(%r) упал: %r" % (data, exc))
                self.assertIn("answerCallbackQuery", self.api.methods())

    def test_test_mode_support_sends_no_invoice(self):
        m.TEST_MODE = True
        m.on_callback(self.callback("sup:25"))
        self.assertNotIn("sendInvoice", self.api.methods())
        self.assertTrue(self.sent)
        self.assertIn("Тестовый режим", self.sent[-1][1])

    def test_support_invoice_when_not_test_mode(self):
        m.TEST_MODE = False
        m.on_callback(self.callback("sup:50"))
        params = self.api.params_of("sendInvoice")
        self.assertEqual(len(params), 1)
        self.assertEqual(params[0]["currency"], "XTR")
        self.assertEqual(params[0]["prices"], [{"label": "Поддержка", "amount": 50}])
        self.assertEqual(params[0]["chat_id"], CHAT)


# ==================================================================== оплата
class TestPayments(BotTestCase):
    def test_pre_checkout_query(self):
        m.dispatch({"update_id": 1, "pre_checkout_query": {
            "id": "pcq-1", "from": {"id": UID},
            "currency": "XTR", "total_amount": 50,
            "invoice_payload": "support:1:50:0"}})
        self.assertEqual(self.api.methods(), ["answerPreCheckoutQuery"])
        params = self.api.calls[0][1]
        self.assertEqual(params["pre_checkout_query_id"], "pcq-1")
        self.assertTrue(params["ok"])

    def test_successful_payment(self):
        update = {"update_id": 1, "message": {
            "message_id": 9, "chat": {"id": CHAT}, "from": {"id": UID},
            "successful_payment": {
                "currency": "XTR", "total_amount": 50,
                "invoice_payload": "support:1:50:1700000000",
                "telegram_payment_charge_id": "ch-1",
                "provider_payment_charge_id": "pch-1"}}}
        m.dispatch(update)
        self.assertTrue(self.sb_posts, "платёж не записан в donations")
        path, rows = self.sb_posts[0]
        self.assertIn("donations", path)
        self.assertEqual(rows[0]["uid"], UID)
        self.assertEqual(rows[0]["amount"], 50)
        self.assertEqual(rows[0]["charge_id"], "ch-1")
        self.assertTrue(self.sent)
        self.assertIn("Спасибо", self.sent[-1][1])


if __name__ == "__main__":
    unittest.main(verbosity=2)
