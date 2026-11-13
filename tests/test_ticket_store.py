import sqlite3
import tempfile
import unittest
from pathlib import Path

from ticket_store import (
    DEFAULT_PANEL_COLOR,
    MAX_TICKET_CHOICES,
    TicketConfigStore,
)


class TicketConfigStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.store = TicketConfigStore(Path(self.temp_dir.name) / "config.sqlite3")

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_config_is_saved_per_guild_and_persists(self):
        config = self.store.update_panel_text(1, "Ajuda", "Fale com a equipe.")
        self.assertEqual(config.title, "Ajuda")

        reopened_store = TicketConfigStore(self.store.path)
        saved = reopened_store.get_config(1)

        self.assertEqual(saved.title, "Ajuda")
        self.assertEqual(saved.description, "Fale com a equipe.")
        self.assertNotEqual(saved.title, self.store.get_config(2).title)

    def test_panel_color_accepts_hex_and_persists(self):
        config = self.store.update_panel_text(
            1,
            "Ajuda",
            "Fale com a equipe.",
            "#12aBcF",
        )
        self.assertEqual(config.color, 0x12ABCF)

        reopened_store = TicketConfigStore(self.store.path)
        self.assertEqual(reopened_store.get_config(1).color, 0x12ABCF)

    def test_invalid_panel_color_is_rejected(self):
        for color in ("#12345", "GGGGGG", "#12GG56"):
            with self.subTest(color=color):
                with self.assertRaisesRegex(ValueError, "hexadecimal"):
                    self.store.update_panel_text(1, "Ajuda", "Descrição", color)

    def test_existing_database_gets_default_panel_color(self):
        legacy_path = Path(self.temp_dir.name) / "legacy.sqlite3"
        connection = sqlite3.connect(legacy_path)
        try:
            connection.execute(
                """
                CREATE TABLE guild_ticket_config (
                    guild_id INTEGER PRIMARY KEY,
                    title TEXT NOT NULL,
                    description TEXT NOT NULL,
                    choices_json TEXT NOT NULL
                )
                """
            )
        finally:
            connection.close()

        migrated_store = TicketConfigStore(legacy_path)

        self.assertEqual(
            migrated_store.get_config(1).color,
            DEFAULT_PANEL_COLOR,
        )

    def test_can_add_edit_and_remove_options(self):
        config = self.store.add_choice(
            1,
            "Financeiro",
            "Dúvidas financeiras",
            "Descreva sua dúvida",
            "💰",
        )
        added = config.choices[-1]

        config = self.store.update_choice(
            1,
            added.id,
            "Cobrança",
            "Ajuda com cobrança",
            "Informe o número do pedido",
            "💳",
        )
        updated = next(choice for choice in config.choices if choice.id == added.id)
        self.assertEqual(updated.label, "Cobrança")
        self.assertEqual(updated.prompt, "Informe o número do pedido")
        self.assertEqual(updated.emoji, "💳")

        config = self.store.remove_choice(1, added.id)
        self.assertNotIn(added.id, [choice.id for choice in config.choices])

    def test_cannot_remove_last_option(self):
        config = self.store.get_config(1)
        self.store.remove_choice(1, config.choices[0].id)
        remaining = self.store.get_config(1).choices[0]

        with self.assertRaisesRegex(ValueError, "pelo menos uma"):
            self.store.remove_choice(1, remaining.id)

    def test_option_limit_matches_discord_select_limit(self):
        for index in range(MAX_TICKET_CHOICES - 2):
            self.store.add_choice(
                1,
                f"Opção {index}",
                "",
                f"Descreva {index}",
            )

        with self.assertRaisesRegex(ValueError, "no máximo"):
            self.store.add_choice(1, "Extra", "", "Descreva")

    def test_option_names_must_be_unique(self):
        with self.assertRaisesRegex(ValueError, "Já existe"):
            self.store.add_choice(1, "denúncia", "", "Descreva")

    def test_panel_text_is_validated(self):
        with self.assertRaisesRegex(ValueError, "título"):
            self.store.update_panel_text(1, " ", "Descrição")
        with self.assertRaisesRegex(ValueError, "descrição"):
            self.store.update_panel_text(1, "Título", " ")

    def test_published_panel_is_tracked_by_guild_and_channel(self):
        self.store.record_panel(1, 10, 100)
        self.store.record_panel(1, 10, 101)
        self.store.record_panel(1, 11, 110)

        self.assertEqual(self.store.get_panel(1, 10), 101)
        self.assertEqual(self.store.list_panels(1), [(10, 101), (11, 110)])

        self.store.remove_panel(1, 10)
        self.assertIsNone(self.store.get_panel(1, 10))


if __name__ == "__main__":
    unittest.main()
