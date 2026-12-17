"""Проверка общей политики HTTPS бота без сетевых обращений."""
import ssl
import unittest

from test_bot import m


class TestBotHTTPS(unittest.TestCase):
    def test_validate_peer(self):
        self.assertEqual(m.CTX.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(m.CTX.check_hostname)
