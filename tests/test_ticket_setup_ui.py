import tempfile
import unittest
from types import SimpleNamespace
from pathlib import Path

from bot import (
    PainelTicketView,
    TicketChoiceEmojiView,
    TicketChoiceModal,
    TicketPanelTextModal,
    TicketSetupView,
    criar_embed_painel_tickets,
)
from ticket_store import MAX_TICKET_CHOICES, TicketConfigStore


class TicketSetupUiTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.store = TicketConfigStore(Path(self.temp_dir.name) / "config.sqlite3")

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_panel_select_uses_per_guild_options(self):
        config = self.store.add_choice(
            1,
            "Financeiro",
            "Dúvidas financeiras",
            "Descreva sua dúvida",
        )

        view = PainelTicketView(self.store, config)

        self.assertEqual(
            [option.value for option in view.ticket_select.options],
            [choice.id for choice in config.choices],
        )

    def test_setup_view_disables_add_at_discord_option_limit(self):
        for index in range(MAX_TICKET_CHOICES - 2):
            self.store.add_choice(1, f"Opção {index}", "", f"Descreva {index}")
        config = self.store.get_config(1)

        view = TicketSetupView(1, 2, 3, self.store, config)
        add_button = next(
            item for item in view.children if getattr(item, "label", None) == "➕ Adicionar opção"
        )

        self.assertEqual(len(view.choice_select.options), MAX_TICKET_CHOICES)
        self.assertTrue(add_button.disabled)

    def test_setup_view_prevents_removing_final_option(self):
        config = self.store.get_config(1)
        config = self.store.remove_choice(1, config.choices[0].id)

        view = TicketSetupView(1, 2, 3, self.store, config, config.choices[0].id)
        remove_button = next(
            item for item in view.children if getattr(item, "label", None) == "🗑️ Remover opção"
        )

        self.assertTrue(remove_button.disabled)

    def test_panel_embed_uses_configured_color(self):
        config = self.store.update_panel_text(
            1,
            "Ajuda",
            "Fale com a equipe.",
            "#A1b2C3",
        )

        embed = criar_embed_painel_tickets(config)

        self.assertEqual(embed.color.value, 0xA1B2C3)

    def test_text_editor_includes_hex_color_input(self):
        config = self.store.update_panel_text(
            1,
            "Ajuda",
            "Fale com a equipe.",
            "#A1B2C3",
        )
        dashboard_message = SimpleNamespace(
            channel=SimpleNamespace(id=3),
        )

        modal = TicketPanelTextModal(
            self.store,
            1,
            2,
            None,
            config,
            dashboard_message,
        )

        self.assertEqual(modal.color_input.default, "#A1B2C3")
        self.assertEqual(len(modal.children), 3)


class TicketPanelInteractionTests(unittest.IsolatedAsyncioTestCase):
    def test_choice_modal_separates_name_from_emoji_picker(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = TicketConfigStore(Path(temp_dir) / "config.sqlite3")
            config = store.add_choice(
                1,
                "📖 Documentos",
                "Ajuda com documentos",
                "Descreva sua dúvida",
            )
            choice = config.choices[-1]
            dashboard_message = SimpleNamespace(
                channel=SimpleNamespace(id=3),
            )

            modal = TicketChoiceModal(
                store,
                1,
                2,
                choice.id,
                dashboard_message,
                choice,
                "📖",
            )
            emoji_view = TicketChoiceEmojiView(
                store,
                1,
                2,
                choice.id,
                dashboard_message,
                choice,
            )
            default_emoji = next(
                option
                for option in emoji_view.children[0].options
                if option.default
            )

            self.assertEqual(modal.label_input.default, "Documentos")
            self.assertEqual(default_emoji.value, "📖")
            self.assertEqual(modal.existing_prompt, "Descreva sua dúvida")
            self.assertEqual(
                [component["components"][0]["type"] for component in modal.to_dict()["components"]],
                [4, 4],
            )

    async def test_emoji_selection_opens_text_only_modal(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = TicketConfigStore(Path(temp_dir) / "config.sqlite3")
            dashboard_message = SimpleNamespace(
                channel=SimpleNamespace(id=3),
            )
            view = TicketChoiceEmojiView(store, 1, 2, None, dashboard_message)
            select = view.children[0]
            select._values = ["📖"]
            response = SimpleNamespace(modal=None)

            async def send_modal(modal):
                response.modal = modal

            interaction = SimpleNamespace(
                guild_id=1,
                user=SimpleNamespace(
                    id=2,
                    guild_permissions=SimpleNamespace(administrator=True),
                ),
                response=SimpleNamespace(send_modal=send_modal),
            )

            await select.callback(interaction)

            self.assertEqual(response.modal.emoji, "📖")
            self.assertEqual(len(response.modal.children), 2)
            self.assertTrue(
                all(
                    component["components"][0]["type"] == 4
                    for component in response.modal.to_dict()["components"]
                )
            )

    async def test_panel_selection_opens_form_for_configured_choice(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = TicketConfigStore(Path(temp_dir) / "config.sqlite3")
            config = store.add_choice(
                1,
                "Financeiro",
                "Dúvidas financeiras",
                "Descreva sua dúvida",
            )
            choice = config.choices[-1]
            view = PainelTicketView(store, config)
            response = SimpleNamespace(modal=None)

            async def send_modal(modal):
                response.modal = modal

            async def edit_message(**kwargs):
                return None

            interaction = SimpleNamespace(
                guild_id=1,
                data={"values": [choice.id]},
                message=SimpleNamespace(edit=edit_message),
                response=SimpleNamespace(send_modal=send_modal),
            )

            await view.selecionar_preset(interaction)

            self.assertEqual(response.modal.choice.id, choice.id)
            self.assertEqual(response.modal.choice.prompt, "Descreva sua dúvida")


if __name__ == "__main__":
    unittest.main()
