import tempfile
import unittest
from unittest.mock import PropertyMock, patch
from pathlib import Path

import discord

from bot import TicketBot, ControleTicketView, TicketArchivedView
from ticket_store import TicketConfigStore


class FakeTicketChannel:
    def __init__(self, message, channel_id=200):
        self.message = message
        self.id = channel_id
        self.topic = "Ticket de usuario | Tipo: 🚨 Denúncia"

    async def fetch_message(self, message_id):
        if self.message.id != message_id:
            raise discord.NotFound(response=None, message="not found")
        return self.message

    async def history(self, *, limit, oldest_first):
        if limit != 1 or not oldest_first:
            raise AssertionError("Legacy recovery must inspect the first message.")
        yield self.message


class FakeMessage:
    def __init__(self, message_id):
        self.id = message_id
        self.embeds = [discord.Embed(title="Ticket")]
        self.edits = []

    async def edit(self, **kwargs):
        self.edits.append(kwargs)


class TicketRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_open_ticket_view_is_restored_and_not_registered_twice(self):
        message = FakeMessage(9876)
        channel = FakeTicketChannel(message)
        guild = type(
            "FakeGuild",
            (),
            {
                "id": 1,
                "get_channel": lambda self, channel_id: channel,
            },
        )()
        ticket_bot = TicketBot()
        with tempfile.TemporaryDirectory() as temp_dir:
            store = TicketConfigStore(Path(temp_dir) / "ticket.sqlite3")
            store.update_guild_settings(
                1,
                staff_role_id=42,
                ticket_category_id=None,
                ratings_channel_id=None,
                logs_channel_id=None,
                archive_category_id=43,
            )
            ticket_id = store.create_ticket(
                1,
                12345,
                "🚨 Denúncia",
                "Um relato",
            )
            store.set_ticket_channel(ticket_id, 200)
            store.mark_ticket_open(ticket_id, 9876)
            ticket = store.claim_ticket(200, 67890)
            ticket_bot.ticket_store = store

            with (
                patch.object(TicketBot, "guilds", new_callable=PropertyMock) as guilds,
                patch.object(ticket_bot, "add_view") as add_view,
            ):
                guilds.return_value = [guild]

                await ticket_bot.restore_open_ticket_views()
                await ticket_bot.restore_open_ticket_views()

            add_view.assert_called_once()
            restored_view = add_view.call_args.args[0]
            self.assertIsInstance(restored_view, ControleTicketView)
            self.assertEqual(restored_view.ticket.creator_id, 12345)
            self.assertEqual(restored_view.ticket.assigned_staff_id, 67890)
            self.assertEqual(restored_view.ticket.ticket_type, "🚨 Denúncia")
            self.assertEqual(restored_view.ticket.reason, "Um relato")
            self.assertEqual(add_view.call_args.kwargs["message_id"], 9876)

    async def test_imports_old_ticket_from_initial_embed(self):
        embed = discord.Embed(title="🎫 Ticket de Atendimento — 🚨 Denúncia")
        embed.add_field(name="👤 Autor", value="<@12345>")
        embed.add_field(name="📂 Categoria", value="🚨 Denúncia")
        embed.add_field(name="👮 Staffer Responsável", value="<@67890>")
        embed.add_field(name="📝 Motivo / Descrição", value="Um relato antigo")
        message = FakeMessage(9877)
        message.embeds = [embed]
        channel = FakeTicketChannel(message)
        guild = type(
            "FakeGuild",
            (),
            {
                "id": 1,
                "text_channels": [channel],
                "get_channel": lambda self, channel_id: channel,
            },
        )()
        ticket_bot = TicketBot()
        with tempfile.TemporaryDirectory() as temp_dir:
            store = TicketConfigStore(Path(temp_dir) / "ticket.sqlite3")
            ticket_bot.ticket_store = store

            with (
                patch.object(TicketBot, "guilds", new_callable=PropertyMock) as guilds,
                patch.object(ticket_bot, "add_view") as add_view,
            ):
                guilds.return_value = [guild]
                await ticket_bot.restore_open_ticket_views()

            imported = store.get_ticket(channel_id=channel.id)
            self.assertIsNotNone(imported)
            record = store.get_restorable_tickets(1)[0]
            self.assertEqual(record.creator_id, 12345)
            self.assertEqual(record.assigned_staff_id, 67890)
            self.assertEqual(record.reason, "Um relato antigo")
            self.assertIsInstance(add_view.call_args.args[0], ControleTicketView)

    async def test_archived_ticket_view_is_restored_after_restart(self):
        message = FakeMessage(9878)
        channel = FakeTicketChannel(message)
        guild = type(
            "FakeGuild",
            (),
            {
                "id": 1,
                "get_channel": lambda self, channel_id: channel,
            },
        )()
        ticket_bot = TicketBot()
        with tempfile.TemporaryDirectory() as temp_dir:
            store = TicketConfigStore(Path(temp_dir) / "ticket.sqlite3")
            ticket_id = store.create_ticket(
                1,
                12345,
                "🚨 Denúncia",
                "Um relato",
            )
            store.set_ticket_channel(ticket_id, channel.id)
            store.mark_ticket_open(ticket_id, message.id)
            store.begin_close_ticket(channel.id, 67890, "Resumo " * 10)
            store.finish_close_ticket(channel.id)
            ticket_bot.ticket_store = store

            with (
                patch.object(TicketBot, "guilds", new_callable=PropertyMock) as guilds,
                patch.object(ticket_bot, "add_view") as add_view,
            ):
                guilds.return_value = [guild]
                await ticket_bot.restore_open_ticket_views()

            restored_view = add_view.call_args.args[0]
            self.assertIsInstance(restored_view, TicketArchivedView)
            self.assertEqual(restored_view.ticket.status, "archived")


if __name__ == "__main__":
    unittest.main()
