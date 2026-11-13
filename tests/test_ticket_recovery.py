import unittest
from unittest.mock import PropertyMock, patch

import discord

from bot import TicketBot, ControleTicketView


class FakeTicketChannel:
    def __init__(self, message):
        self.topic = "Ticket de usuario | Tipo: 🚨 Denúncia"
        self.message = message

    async def history(self, *, limit, oldest_first):
        self.assert_history_request(limit, oldest_first)
        yield self.message

    @staticmethod
    def assert_history_request(limit, oldest_first):
        if limit != 1 or not oldest_first:
            raise AssertionError("Recovery must inspect the first ticket message.")


class TicketRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_open_ticket_view_is_restored_and_not_registered_twice(self):
        embed = discord.Embed(title="🎫 Ticket de Atendimento — 🚨 Denúncia")
        embed.add_field(name="👤 Autor", value="<@12345>")
        embed.add_field(name="📂 Categoria", value="🚨 Denúncia")
        embed.add_field(name="👮 Staffer Responsável", value="<@67890>")
        embed.add_field(name="📝 Motivo / Descrição", value="Um relato")
        message = type("FakeMessage", (), {"id": 9876, "embeds": [embed]})()
        channel = FakeTicketChannel(message)
        guild = type("FakeGuild", (), {"text_channels": [channel]})()
        ticket_bot = TicketBot()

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
        self.assertEqual(restored_view.criador_id, 12345)
        self.assertEqual(restored_view.staffer_responsavel_id, 67890)
        self.assertEqual(restored_view.tipo_ticket, "🚨 Denúncia")
        self.assertEqual(restored_view.motivo, "Um relato")
        self.assertEqual(add_view.call_args.kwargs["message_id"], 9876)


if __name__ == "__main__":
    unittest.main()
