"""Проверка очереди отзывов без реальных обращений, БД и GitHub."""
from unittest.mock import patch

from test_bot import BotTestCase, m


class TestFeedbackPrivacy(BotTestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(m.os.environ, {"SUPABASE_SECRET": "offline-only"}, clear=True))
        self.enterContext(patch.object(m, "SB_URL", "https://example.invalid"))
        self.rest = self.enterContext(patch.object(m, "_fb_rest", return_value=[]))
        self.gh = self.enterContext(patch.object(m, "_gh_issue"))
        m.TEST_MODE = False

    def test_new_feedback_stays_in_private_queue(self):
        # Даже если фильтр сервера не сработал, не должно быть публикаций и смены статуса.
        self.rest.return_value = [{"id": 101, "kind": "question", "status": "new",
                                   "text": "synthetic-only", "question_id": "sample"}]
        m.feedback_sync()
        self.rest.assert_called_once()
        query = self.rest.call_args.args[0]
        self.assertIn("status=in.(fixed,rejected)", query)
        self.assertNotIn("text", query)
        self.assertNotIn("selected", query)
        self.assertNotIn("correct", query)
        self.gh.assert_not_called()
        self.assertFalse(self.sent)

    def test_reviewed_message_preserves_known_link_only(self):
        self.rest.side_effect = [[{"id": 102, "uid": 1, "status": "fixed", "issue_number": 12,
                                    "text": "synthetic-only", "version": "1.2.3"}], True]
        m.feedback_sync()
        self.assertEqual(len(self.sent), 1)
        self.assertEqual([x.args[1] for x in self.gh.call_args_list], ["issues/12/comments", "issues/12"])
        self.assertNotIn("synthetic-only", str(self.gh.call_args_list))
        self.assertTrue(self.rest.call_args.kwargs["body"]["notified"])

    def test_closed_report_without_issue_creates_nothing(self):
        self.rest.side_effect = [[{"id": 103, "uid": 1, "status": "rejected"}], True]
        m.feedback_sync()
        self.gh.assert_not_called()
        self.assertEqual(len(self.sent), 1)

    def test_staging_skips_feedback(self):
        m.TEST_MODE = True
        m.feedback_sync()
        self.rest.assert_not_called()
        self.gh.assert_not_called()
