import os
import unittest
from unittest.mock import patch

from config import Settings, validate_settings


class SettingsTests(unittest.TestCase):
    def test_reads_existing_token_key_and_ids(self):
        values = {
            "TOKEN": "test-token",
            "DISCORD_TOKEN": "",
            "STAFF_ROLE_ID": "42",
            "AVALIACOES_CHANNEL_ID": "84",
            "CATEGORIA_TICKETS_ID": "",
        }
        with patch.dict(os.environ, values, clear=True):
            settings = Settings.from_env()

        self.assertEqual(settings.token, "test-token")
        self.assertEqual(settings.staff_role_id, 42)
        self.assertEqual(settings.avaliacoes_channel_id, 84)
        self.assertIsNone(settings.categoria_tickets_id)

    def test_discord_token_takes_precedence(self):
        with patch.dict(
            os.environ,
            {"TOKEN": "legacy-token", "DISCORD_TOKEN": "preferred-token"},
            clear=True,
        ):
            settings = Settings.from_env()

        self.assertEqual(settings.token, "preferred-token")

    def test_validate_settings_requires_token(self):
        settings = Settings(
            token="",
            staff_role_id=None,
            avaliacoes_channel_id=None,
            categoria_tickets_id=None,
        )

        with self.assertRaisesRegex(ValueError, "Token não definido"):
            validate_settings(settings)

    def test_invalid_id_has_actionable_error(self):
        with patch.dict(os.environ, {"STAFF_ROLE_ID": "invalid"}, clear=True):
            with self.assertRaisesRegex(ValueError, "STAFF_ROLE_ID"):
                Settings.from_env()


if __name__ == "__main__":
    unittest.main()
