import unittest
from types import SimpleNamespace

import discord

from ticket_service import (
    build_ticket_overwrites,
    format_rating_stars,
    get_ticket_placeholder,
    parse_ticket_embed,
    sanitize_channel_name,
    ticket_options,
    user_is_staff,
)


class TicketServiceTests(unittest.TestCase):
    def test_format_rating_stars(self):
        self.assertEqual(format_rating_stars(3), "⭐⭐⭐☆☆ (3/5)")
        self.assertEqual(format_rating_stars(0), "☆☆☆☆☆ (0/5)")

    def test_sanitize_channel_name(self):
        self.assertEqual(sanitize_channel_name("João da Silva!"), "ticket-joao-da-silva")
        self.assertEqual(sanitize_channel_name("  Teste  "), "ticket-teste")

    def test_placeholder_for_known_ticket_type(self):
        self.assertIn("acusado", get_ticket_placeholder("🚨 Denúncia").lower())
        self.assertIn("problema", get_ticket_placeholder("🛠️ Suporte Geral").lower())

    def test_ticket_options_only_include_supported_types(self):
        self.assertEqual(
            [option["value"] for option in ticket_options()],
            ["🚨 Denúncia", "🛠️ Suporte Geral"],
        )

    def test_user_is_staff_by_role(self):
        staff_role = object()
        member = SimpleNamespace(
            guild=SimpleNamespace(get_role=lambda role_id: staff_role if role_id == 42 else None),
            roles=[staff_role],
            guild_permissions=SimpleNamespace(manage_channels=False),
        )

        self.assertTrue(user_is_staff(member, 42))

    def test_build_ticket_overwrites_includes_staff_and_user(self):
        guild = SimpleNamespace(default_role="default", me="bot")
        user = "usuario"
        staff_role = "staff"

        overwrites = build_ticket_overwrites(guild, user, staff_role)

        self.assertIn("default", overwrites)
        self.assertIn(user, overwrites)
        self.assertIn(staff_role, overwrites)
        self.assertIsInstance(overwrites[user], discord.PermissionOverwrite)
        self.assertTrue(overwrites[user].view_channel)
        self.assertTrue(overwrites[staff_role].view_channel)

    def test_parse_ticket_embed_for_restart_restores_ticket_state(self):
        embed = discord.Embed(title="🎫 Ticket de Atendimento — 🚨 Denúncia")
        embed.add_field(name="👤 Autor", value="<@!12345>")
        embed.add_field(name="📂 Categoria", value="🚨 Denúncia")
        embed.add_field(name="👮 Staffer Responsável", value="<@67890>")
        embed.add_field(name="📝 Motivo / Descrição", value="Um relato")

        metadata = parse_ticket_embed(embed)

        self.assertIsNotNone(metadata)
        self.assertEqual(metadata.creator_id, 12345)
        self.assertEqual(metadata.ticket_type, "🚨 Denúncia")
        self.assertEqual(metadata.reason, "Um relato")
        self.assertEqual(metadata.staffer_id, 67890)

    def test_parse_ticket_embed_returns_none_for_non_ticket(self):
        self.assertIsNone(parse_ticket_embed(discord.Embed(title="Outro assunto")))


if __name__ == "__main__":
    unittest.main()
