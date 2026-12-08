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

    def test_server_ticket_settings_are_independent_and_persistent(self):
        configured = self.store.update_guild_settings(
            1,
            staff_role_id=11,
            ticket_category_id=12,
            ratings_channel_id=13,
            logs_channel_id=14,
            archive_category_id=15,
        )
        self.store.update_guild_settings(
            2,
            staff_role_id=21,
            ticket_category_id=None,
            ratings_channel_id=None,
            logs_channel_id=24,
            archive_category_id=None,
        )

        reopened_store = TicketConfigStore(self.store.path)

        self.assertEqual(configured.staff_role_id, 11)
        self.assertEqual(reopened_store.get_config(1).logs_channel_id, 14)
        self.assertEqual(reopened_store.get_config(2).staff_role_id, 21)
        self.assertIsNone(reopened_store.get_config(2).ticket_category_id)

    def test_legacy_environment_values_are_imported_once_per_guild(self):
        config = self.store.initialize_legacy_settings(1, 11, 12, 13)
        self.assertEqual(config.staff_role_id, 11)
        self.assertEqual(config.ratings_channel_id, 12)

        config = self.store.update_guild_settings(
            1,
            staff_role_id=21,
            ticket_category_id=None,
            ratings_channel_id=None,
            logs_channel_id=24,
            archive_category_id=25,
        )
        config = self.store.initialize_legacy_settings(1, 11, 12, 13)

        self.assertEqual(config.staff_role_id, 21)
        self.assertIsNone(config.ratings_channel_id)

    def test_ticket_limit_and_lifecycle_are_persisted(self):
        self.store.update_panel_text(
            1,
            "Ajuda",
            "Fale com a equipe.",
            max_open_tickets=1,
        )
        ticket_id = self.store.create_ticket(1, 100, "Suporte", "Preciso de ajuda")
        self.store.set_ticket_channel(ticket_id, 200)
        opened = self.store.mark_ticket_open(ticket_id, 300)
        self.assertEqual(opened.status, "open")

        with self.assertRaisesRegex(ValueError, "limite"):
            self.store.create_ticket(1, 100, "Outro", "Mais ajuda")

        assigned = self.store.claim_ticket(200, 400)
        self.assertEqual(assigned.assigned_staff_id, 400)
        with self.assertRaisesRegex(ValueError, "50 caracteres"):
            self.store.begin_close_ticket(200, 400, "Curto")

        summary = "Atendimento concluído e a dúvida foi resolvida com sucesso."
        closing = self.store.begin_close_ticket(200, 400, summary)
        self.assertEqual(closing.status, "closing")
        archived = self.store.finish_close_ticket(200)
        self.assertEqual(archived.status, "archived")

        competing_ticket = self.store.create_ticket(
            1,
            100,
            "Outro",
            "Outro assunto",
        )
        self.store.fail_ticket_creation(competing_ticket)
        reopened = self.store.reopen_ticket(200, 400)
        self.assertEqual(reopened.status, "open")
        events = self.store.list_pending_ticket_events(1)
        self.assertEqual(
            [event.event_type for event in events],
            ["opened", "assigned", "closed", "reopened"],
        )
        self.assertEqual(events[2].data["summary"], summary)

    def test_incomplete_ticket_creation_is_released_after_restart(self):
        ticket_id = self.store.create_ticket(1, 100, "Suporte", "Preciso de ajuda")
        self.store.set_ticket_channel(ticket_id, 200)

        self.assertEqual(self.store.fail_incomplete_ticket_creations(1), [200])
        self.assertEqual(self.store.get_ticket(200).status, "failed")

    def test_closing_failure_returns_ticket_to_open(self):
        ticket_id = self.store.create_ticket(1, 100, "Suporte", "Preciso de ajuda")
        self.store.set_ticket_channel(ticket_id, 200)
        self.store.mark_ticket_open(ticket_id, 300)
        summary = "Atendimento concluído e a dúvida foi resolvida com sucesso."
        self.store.begin_close_ticket(200, 400, summary, close_scheduled_at=1796742600)
        self.store.set_close_notice_message(ticket_id, 301)
        self.store.cancel_close_ticket(200)

        reopened = self.store.get_ticket(200)
        self.assertEqual(reopened.status, "open")
        self.assertIsNone(reopened.close_scheduled_at)
        self.assertIsNone(reopened.close_notice_message_id)
        self.assertEqual(
            [event.event_type for event in self.store.list_pending_ticket_events(1)],
            ["opened"],
        )

    def test_scheduled_close_can_be_reopened_without_hitting_open_limit(self):
        self.store.update_panel_text(
            1,
            "Ajuda",
            "Fale com a equipe.",
            max_open_tickets=1,
        )
        ticket_id = self.store.create_ticket(1, 100, "Suporte", "Preciso de ajuda")
        self.store.set_ticket_channel(ticket_id, 200)
        self.store.mark_ticket_open(ticket_id, 300)
        self.store.claim_ticket(200, 400)
        summary = "Atendimento concluído e a dúvida foi resolvida com sucesso."
        closing = self.store.begin_close_ticket(
            200,
            400,
            summary,
            close_scheduled_at=1796742600,
        )
        closing = self.store.set_close_notice_message(closing.ticket_id, 301)
        self.assertEqual(closing.close_scheduled_at, 1796742600)
        self.assertEqual(closing.close_notice_message_id, 301)

        reopened = self.store.reopen_closing_ticket(200, 401)
        self.assertEqual(reopened.status, "open")
        self.assertEqual(reopened.assigned_staff_id, 400)
        self.assertIsNone(reopened.closed_by_id)
        self.assertIsNone(reopened.closing_summary)
        self.assertIsNone(reopened.close_scheduled_at)
        self.assertIsNone(reopened.close_notice_message_id)
        self.assertEqual(
            [event.event_type for event in self.store.list_pending_ticket_events(1)],
            ["opened", "assigned", "reopened"],
        )

    def test_legacy_tickets_table_migrates_scheduled_close_columns(self):
        legacy_path = Path(self.temp_dir.name) / "legacy_tickets.sqlite3"
        connection = sqlite3.connect(legacy_path)
        try:
            connection.execute(
                """
                CREATE TABLE tickets (
                    ticket_id TEXT PRIMARY KEY,
                    guild_id INTEGER NOT NULL,
                    channel_id INTEGER UNIQUE,
                    message_id INTEGER,
                    creator_id INTEGER NOT NULL,
                    ticket_type TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    status TEXT NOT NULL,
                    assigned_staff_id INTEGER,
                    closed_by_id INTEGER,
                    closing_summary TEXT,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            connection.execute(
                """
                INSERT INTO tickets (
                    ticket_id, guild_id, channel_id, message_id, creator_id,
                    ticket_type, reason, status
                ) VALUES ('legacy-1', 1, 200, 300, 100, 'Suporte', 'Ajuda', 'open')
                """
            )
            connection.commit()
        finally:
            connection.close()

        migrated_store = TicketConfigStore(legacy_path)
        loaded = migrated_store.get_ticket(200)
        self.assertIsNotNone(loaded)
        self.assertIsNone(loaded.close_scheduled_at)
        self.assertIsNone(loaded.close_notice_message_id)

        summary = "Atendimento concluído e a dúvida foi resolvida com sucesso."
        closing = migrated_store.begin_close_ticket(
            200,
            400,
            summary,
            close_scheduled_at=1796742600,
        )
        closing = migrated_store.set_close_notice_message(closing.ticket_id, 305)
        self.assertEqual(closing.close_scheduled_at, 1796742600)
        self.assertEqual(closing.close_notice_message_id, 305)

    def test_reopening_respects_per_user_open_ticket_limit(self):
        self.store.update_panel_text(
            1,
            "Ajuda",
            "Fale com a equipe.",
            max_open_tickets=1,
        )
        first_id = self.store.create_ticket(1, 100, "Suporte", "Primeiro")
        self.store.set_ticket_channel(first_id, 200)
        self.store.mark_ticket_open(first_id, 300)
        self.store.begin_close_ticket(
            200,
            400,
            "Atendimento concluído com orientações claras para o solicitante.",
        )
        self.store.finish_close_ticket(200)
        second_id = self.store.create_ticket(1, 100, "Outro", "Segundo")

        with self.assertRaisesRegex(ValueError, "limite"):
            self.store.reopen_ticket(200, 400)

        self.assertEqual(self.store.get_ticket(200).status, "archived")
        self.store.fail_ticket_creation(second_id)

    def test_delivered_ticket_events_are_removed_from_retry_queue(self):
        ticket_id = self.store.create_ticket(1, 100, "Suporte", "Preciso de ajuda")
        self.store.set_ticket_channel(ticket_id, 200)
        self.store.mark_ticket_open(ticket_id, 300)
        event = self.store.list_pending_ticket_events(1)[0]

        self.store.mark_ticket_event_delivered(event.event_id)

        self.assertEqual(self.store.list_pending_ticket_events(1), [])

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
