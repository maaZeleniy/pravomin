"""Синтетические снимки Mini App и бота, без сетевых обращений."""
from unittest.mock import patch

from test_bot import BotTestCase, m


class TestBotProgress(BotTestCase):
    uid = 1
    now = 1800000010
    qid = "fz76-008"

    def setUp(self):
        super().setUp()
        m.TEST_MODE = False
        self.enterContext(patch.object(m, "TEST_UIDS", set()))
        self.enterContext(patch.object(m.time, "time", return_value=self.now))
        self.enterContext(patch.object(m, "_sb_get", return_value=[]))
        self.enterContext(patch.object(m, "_supabase_state_rest", return_value=None))
        self.when = (self.now - 10) * 1000
        self.state = {"v": 1, "uid": self.uid, "perQ": [], "rounds": []}
        self.row = {"uid": self.uid, "state": self.state, "last_active": self.when}
        self.st = m.user_stats(self.uid)

    def answer(self):
        m.touch_activity(self.uid, 1)
        m.record_answer(self.uid, m.QBY_ID[self.qid], True)

    def pull(self):
        m._sb_get.return_value = [self.row]
        m.sync_pull()

    def test_merge_two_sources_and_replay(self):
        self.answer()
        self.st["rounds"] = [{"when": "02.03 10:00", "right": 1, "total": 1}]
        self.state["rounds"] = [{"when": "02.03 09:59", "right": 0, "total": 1, "ts": self.when}]
        self.state["perQ"] = [["fz53-009", 1, 0, 1, 0, self.when]]
        self.pull()
        m._STATE["dirty"] = False
        self.pull()
        self.assertEqual(self.st["answered"], 2)
        self.assertEqual(self.st["right"], 1)
        self.assertEqual(self.st["lastActive"], self.now)
        self.assertEqual(self.st["perCat"]["sluzhba"], {"answered": 2, "right": 1})
        self.assertEqual([x["right"] for x in self.st["rounds"]], [0, 1])
        self.assertFalse(m._STATE["dirty"])
        self.assertEqual(self.sb_posts, [])

    def test_same_question_comparison_and_aggregate(self):
        self.answer()
        self.state["perQ"] = [[self.qid, 1, 0, 1, 0, self.when]]
        self.pull()
        self.assertEqual(self.st["right"], 1)
        self.state["perQ"] = [[self.qid, 2, 1, 1, 0, self.now * 1000 + 1]]
        self.pull()
        self.pull()
        self.assertEqual((self.st["answered"], self.st["right"]), (2, 1))
        self.assertEqual(m.problem_count(self.uid), 1)
        self.state["perQ"] = [[self.qid, 1, 0, 1, 0, self.now * 1000 + 2]]
        self.pull()
        self.assertEqual(self.st["answered"], 2)

    def test_newer_empty_reset_and_stale_replay(self):
        self.answer()
        self.state["resetAt"] = self.now * 1000 + 1
        self.pull()
        self.assertEqual((self.st["answered"], self.st["dayStreak"]), (0, 0))
        self.state["resetAt"] = 0
        self.state["perQ"] = [[self.qid, 3, 0, 3, 0, self.when]]
        self.pull()
        self.assertFalse(self.st["perQ"])

    def test_preserve_answer_after_delayed_reset(self):
        self.answer()
        self.state["resetAt"] = self.when
        self.pull()
        self.assertEqual(self.st["answered"], 1)

    def test_invalid_or_different_user_snapshot_is_not_a_reset(self):
        self.answer()
        old = self.st.copy()
        for change in ({"v": 2}, {"uid": 2}, {"perQ": [[self.qid]]}, {"rounds": [None]}):
            self.row["state"] = dict(self.state, resetAt=self.now * 1000 + 1, **change)
            self.pull()
            self.assertEqual(self.st, old)

    def test_save_while_an_older_write_is_in_flight(self):
        self.answer()
        self.enterContext(patch.object(m, "SUPABASE_SECRET", "test-only"))

        def complete_old(*args, **kwargs):
            self.answer()
            self.assertEqual(kwargs["body"][0]["state"]["answered"], 1)
            return True

        m._supabase_state_rest.side_effect = complete_old
        m._flush_state()
        self.assertTrue(m._STATE["dirty"])
        m._supabase_state_rest.side_effect = None
        m._flush_state()  # сетевой сбой
        self.assertTrue(m._STATE["dirty"])
        m._supabase_state_rest.return_value = True
        m._flush_state()
        self.assertFalse(m._STATE["dirty"])
        self.assertEqual(m._supabase_state_rest.call_args.kwargs["body"][0]["state"]["answered"], 2)

    def test_startup_error_is_not_an_empty_database(self):
        self.enterContext(patch.object(m, "SUPABASE_SECRET", "test-only"))
        with self.assertRaises(RuntimeError):
            m.load_stats()
        m._supabase_state_rest.return_value = []
        self.assertEqual(m.load_stats(), {})

    def test_overlapping_history_is_stable(self):
        older = [{"ts": self.when + i, "right": 1, "total": 1} for i in range(10)]
        recent = older[1:] + [{"ts": self.when + 10, "right": 1, "total": 1}]
        for newer in [True, False]:
            merged = m._merge_rounds(recent, older, newer)
            self.assertEqual(merged, recent)
            self.assertEqual(m._merge_rounds(merged, older, newer), recent)

    def test_test_mode_never_calls_source(self):
        m.TEST_MODE = True
        self.pull()
        m._sb_get.assert_not_called()

    def test_bot_progress_is_published_to_app(self):
        self.answer()
        m._supabase_state_rest.reset_mock()
        m._supabase_state_rest.return_value = True
        self.pull()
        calls = [c for c in m._supabase_state_rest.call_args_list
                 if c.args and c.args[0] == "/rest/v1/rpc/state_upsert"]
        self.assertEqual(len(calls), 1)
        body = calls[0].kwargs["body"]
        self.assertEqual(body["p_uid"], self.uid)
        self.assertEqual(body["p_answered"], 1)
        self.assertEqual(body["p_correct"], 1)
        self.assertEqual(body["p_state"]["v"], 1)
        self.assertEqual(body["p_state"]["uid"], self.uid)
        self.assertEqual(body["p_state"]["perQ"],
                         [[self.qid, 1, 1, 0, 1, self.now * 1000]])

    def test_matching_app_state_is_not_rewritten(self):
        self.answer()
        proposed = m._app_state_from_stats(self.uid, m.user_stats(self.uid), self.state)
        self.state.clear()
        self.state.update(proposed)
        m._supabase_state_rest.reset_mock()
        self.pull()
        calls = [c for c in m._supabase_state_rest.call_args_list
                 if c.args and c.args[0] == "/rest/v1/rpc/state_upsert"]
        self.assertEqual(calls, [])
