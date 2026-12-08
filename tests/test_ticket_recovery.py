import asyncio
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, PropertyMock, patch
from pathlib import Path

import discord

import bot as ticket_bot_module
from bot import (
    TicketBot,
    ControleTicketView,
    TicketArchivedView,
    TicketCloseSummaryModal,
    TicketClosingView,
)
from ticket_store import TICKET_CLOSE_DELAY_SECONDS, TicketConfigStore


class FakeTicketChannel:
    def __init__(self, message, channel_id=200):
        self.message = message
        self.messages = {message.id: message}
        self.id = channel_id
        self.topic = "Ticket de usuario | Tipo: 🚨 Denúncia"
        self.edits = []
        self.sent = []
        self._next_message_id = message.id + 100

    async def fetch_message(self, message_id):
        if message_id not in self.messages:
            raise discord.NotFound(response=None, message="not found")
        return self.messages[message_id]

    async def send(self, content=None, **kwargs):
        msg = FakeMessage(self._next_message_id, content=content)
        self._next_message_id += 1
        self.messages[msg.id] = msg
        self.sent.append({"message": msg, "content": content, **kwargs})
        return msg

    async def edit(self, **kwargs):
        self.edits.append(kwargs)

    async def history(self, *, limit, oldest_first):
        if limit != 1 or not oldest_first:
            raise AssertionError("Legacy recovery must inspect the first message.")
        yield self.message


class FakeMessage:
    def __init__(self, message_id, content=None):
        self.id = message_id
        self.content = content
        self.embeds = [discord.Embed(title="Ticket")]
        self.edits = []
        self.deleted = False

    async def edit(self, **kwargs):
        if "content" in kwargs:
            self.content = kwargs["content"]
        if "embed" in kwargs and kwargs["embed"] is not None:
            self.embeds = [kwargs["embed"]]
        self.edits.append(kwargs)

    async def delete(self):
        self.deleted = True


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

    async def test_closing_ticket_with_future_timer_restores_closing_view_and_schedules_archive(self):
        message = FakeMessage(9879)
        notice_message = FakeMessage(9979, content="Timer")
        channel = FakeTicketChannel(message)
        channel.messages[notice_message.id] = notice_message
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
            ticket_id = store.create_ticket(1, 12345, "🚨 Denúncia", "Um relato")
            store.set_ticket_channel(ticket_id, channel.id)
            store.mark_ticket_open(ticket_id, message.id)
            close_at = int(time.time()) + 300
            store.begin_close_ticket(
                channel.id,
                67890,
                "Resumo " * 10,
                close_scheduled_at=close_at,
            )
            store.set_close_notice_message(ticket_id, notice_message.id)
            ticket_bot.ticket_store = store

            with (
                patch.object(TicketBot, "guilds", new_callable=PropertyMock) as guilds,
                patch.object(ticket_bot, "add_view") as add_view,
                patch.object(ticket_bot, "schedule_ticket_archive") as schedule_archive,
            ):
                guilds.return_value = [guild]
                await ticket_bot.restore_open_ticket_views()

            self.assertEqual(add_view.call_count, 2)
            self.assertIsInstance(add_view.call_args_list[0].args[0], TicketClosingView)
            self.assertEqual(add_view.call_args_list[0].kwargs["message_id"], message.id)
            self.assertIsInstance(add_view.call_args_list[1].args[0], TicketClosingView)
            self.assertEqual(add_view.call_args_list[1].kwargs["message_id"], notice_message.id)
            schedule_archive.assert_called_once()
            self.assertEqual(store.get_ticket(channel.id).status, "closing")

    async def test_close_modal_schedules_10min_timer_and_can_be_reopened_before_archive(self):
        self.assertEqual(TICKET_CLOSE_DELAY_SECONDS, 600)
        message = FakeMessage(9880)
        channel = FakeTicketChannel(message)
        archive_category = object.__new__(discord.CategoryChannel)
        staff_role = discord.Object(id=42)
        guild = SimpleNamespace(
            id=1,
            default_role="default",
            me="bot",
            get_channel=lambda cid: archive_category if cid == 43 else channel,
            get_role=lambda rid: staff_role if rid == 42 else None,
            get_member=lambda uid: None,
        )
        staff_user = SimpleNamespace(
            id=67890,
            mention="<@67890>",
            guild=guild,
            roles=[staff_role],
            guild_permissions=SimpleNamespace(manage_channels=False),
        )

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
            ticket_id = store.create_ticket(1, 12345, "🚨 Denúncia", "Um relato")
            store.set_ticket_channel(ticket_id, channel.id)
            ticket = store.mark_ticket_open(ticket_id, message.id)

            modal = TicketCloseSummaryModal(store, ticket, message)
            modal.resumo._value = "Resumo detalhado do atendimento concluído com orientações ao usuário."
            followups = []

            async def defer(ephemeral=False):
                return None

            async def followup_send(content, ephemeral=False):
                followups.append(content)

            interaction = SimpleNamespace(
                guild_id=1,
                guild=guild,
                channel=channel,
                user=staff_user,
                message=message,
                response=SimpleNamespace(defer=defer, send_message=AsyncMock()),
                followup=SimpleNamespace(send=followup_send),
            )

            with (
                patch.object(ticket_bot_module.bot, "ticket_store", store),
                patch.object(ticket_bot_module.bot, "add_view") as add_view,
                patch.object(
                    ticket_bot_module.bot,
                    "schedule_ticket_archive",
                ) as schedule_archive,
            ):
                await modal.on_submit(interaction)

            closing_ticket = store.get_ticket(channel.id)
            self.assertEqual(closing_ticket.status, "closing")
            self.assertIsNotNone(closing_ticket.close_scheduled_at)
            self.assertIsNotNone(closing_ticket.close_notice_message_id)
            self.assertEqual(len(channel.sent), 1)
            timer_content = channel.sent[0]["content"]
            self.assertIn(f"<t:{closing_ticket.close_scheduled_at}:R>", timer_content)
            self.assertIn(f"<t:{closing_ticket.close_scheduled_at}:T>", timer_content)
            self.assertEqual(channel.edits, [])
            schedule_archive.assert_called_once()
            self.assertEqual(add_view.call_count, 2)
            self.assertIn("10 minutos", followups[0])

            # Now reopen during the 10-minute active countdown via the timer button
            notice_msg = channel.sent[0]["message"]
            closing_view = TicketClosingView(
                store,
                closing_ticket,
                custom_id="reabrir_ticket_timer_btn",
            )
            reopen_followups = []

            async def reopen_followup_send(content, ephemeral=False):
                reopen_followups.append(content)

            reopen_interaction = SimpleNamespace(
                guild_id=1,
                guild=guild,
                channel=channel,
                user=staff_user,
                message=notice_msg,
                response=SimpleNamespace(defer=defer, send_message=AsyncMock()),
                followup=SimpleNamespace(send=reopen_followup_send),
            )

            with (
                patch.object(ticket_bot_module.bot, "ticket_store", store),
                patch.object(ticket_bot_module.bot, "add_view"),
                patch.object(
                    ticket_bot_module.bot,
                    "cancel_scheduled_ticket_archive",
                ) as cancel_archive,
                patch.object(
                    ticket_bot_module.bot,
                    "flush_ticket_logs",
                    new_callable=AsyncMock,
                    return_value=0,
                ),
            ):
                await closing_view.reabrir_ticket(reopen_interaction)

            cancel_archive.assert_called_once_with(channel.id)
            reopened = store.get_ticket(channel.id)
            self.assertEqual(reopened.status, "open")
            self.assertIsNone(reopened.close_scheduled_at)
            self.assertIsNone(reopened.close_notice_message_id)
            self.assertIn("Fechamento cancelado", notice_msg.content)
            self.assertIsInstance(message.edits[-1]["view"], ControleTicketView)
            self.assertIn("reaberto", reopen_followups[0].lower())

    async def test_scheduled_archive_task_archives_ticket_when_timer_expires(self):
        message = FakeMessage(9881)
        notice_message = FakeMessage(9981, content="⏳ Timer")
        channel = FakeTicketChannel(message)
        channel.messages[notice_message.id] = notice_message
        archive_category = object.__new__(discord.CategoryChannel)
        staff_role = discord.Object(id=42)
        guild = SimpleNamespace(
            id=1,
            default_role="default",
            me="bot",
            get_channel=lambda cid: archive_category if cid == 43 else channel,
            get_role=lambda rid: staff_role if rid == 42 else None,
            get_member=lambda uid: None,
        )
        ticket_bot = TicketBot()

        with tempfile.TemporaryDirectory() as temp_dir:
            store = TicketConfigStore(Path(temp_dir) / "ticket.sqlite3")
            store.update_guild_settings(
                1,
                staff_role_id=42,
                ticket_category_id=None,
                ratings_channel_id=50,
                logs_channel_id=None,
                archive_category_id=43,
            )
            ticket_id = store.create_ticket(1, 12345, "🚨 Denúncia", "Um relato")
            store.set_ticket_channel(ticket_id, channel.id)
            store.mark_ticket_open(ticket_id, message.id)
            close_at = int(time.time())
            closing = store.begin_close_ticket(
                channel.id,
                67890,
                "Resumo " * 10,
                close_scheduled_at=close_at,
            )
            closing = store.set_close_notice_message(closing.ticket_id, notice_message.id)
            ticket_bot.ticket_store = store

            with (
                patch.object(ticket_bot, "get_guild", return_value=guild),
                patch.object(ticket_bot, "add_view") as add_view,
                patch.object(
                    ticket_bot_module,
                    "send_ticket_rating_request",
                    new_callable=AsyncMock,
                ) as send_rating,
            ):
                task = ticket_bot.schedule_ticket_archive(closing)
                self.assertIsNotNone(task)
                await asyncio.wait_for(task, timeout=2.0)

            archived = store.get_ticket(channel.id)
            self.assertEqual(archived.status, "archived")
            self.assertIsNone(archived.close_scheduled_at)
            self.assertEqual(len(channel.edits), 1)
            self.assertIs(channel.edits[0]["category"], archive_category)
            self.assertIsInstance(message.edits[-1]["view"], TicketArchivedView)
            self.assertIn("Ticket arquivado", notice_message.content)
            add_view.assert_called_once()
            send_rating.assert_awaited_once()

    async def test_expired_closing_ticket_is_archived_immediately_on_restart(self):
        message = FakeMessage(9882)
        notice_message = FakeMessage(9982, content="⏳ Timer expirado")
        channel = FakeTicketChannel(message)
        channel.messages[notice_message.id] = notice_message
        archive_category = object.__new__(discord.CategoryChannel)
        staff_role = discord.Object(id=42)
        guild = SimpleNamespace(
            id=1,
            default_role="default",
            me="bot",
            get_channel=lambda cid: archive_category if cid == 43 else channel,
            get_role=lambda rid: staff_role if rid == 42 else None,
            get_member=lambda uid: None,
        )
        ticket_bot = TicketBot()

        with tempfile.TemporaryDirectory() as temp_dir:
            store = TicketConfigStore(Path(temp_dir) / "ticket.sqlite3")
            store.update_guild_settings(
                1,
                staff_role_id=42,
                ticket_category_id=None,
                ratings_channel_id=50,
                logs_channel_id=None,
                archive_category_id=43,
            )
            ticket_id = store.create_ticket(1, 12345, "🚨 Denúncia", "Um relato")
            store.set_ticket_channel(ticket_id, channel.id)
            store.mark_ticket_open(ticket_id, message.id)
            expired_at = int(time.time()) - 60
            closing = store.begin_close_ticket(
                channel.id,
                67890,
                "Resumo " * 10,
                close_scheduled_at=expired_at,
            )
            store.set_close_notice_message(closing.ticket_id, notice_message.id)
            ticket_bot.ticket_store = store

            with (
                patch.object(TicketBot, "guilds", new_callable=PropertyMock) as guilds,
                patch.object(ticket_bot, "add_view") as add_view,
                patch.object(
                    ticket_bot_module,
                    "send_ticket_rating_request",
                    new_callable=AsyncMock,
                ) as send_rating,
            ):
                guilds.return_value = [guild]
                await ticket_bot.restore_open_ticket_views()

            self.assertEqual(store.get_ticket(channel.id).status, "archived")
            self.assertIsInstance(add_view.call_args.args[0], TicketArchivedView)
            self.assertIn("Ticket arquivado", notice_message.content)
            send_rating.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
