import tempfile
import unittest
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import AsyncMock, patch

import bot as ticket_bot_module
from bot import (
    PainelTicketView,
    TicketChoiceEmojiView,
    TicketChoiceModal,
    TicketGuildSettingsView,
    TicketPanelTextModal,
    TicketSettingsRoleSelect,
    TicketSetupView,
    criar_embed_log_ticket,
    criar_embed_painel_tickets,
    mensagem_atualizacao_paineis,
    publicar_painel_tickets,
)
from ticket_store import MAX_TICKET_CHOICES, TicketConfigStore, TicketEvent


class FakePanelMessage:
    def __init__(self, channel, message_id):
        self.channel = channel
        self.id = message_id
        self.jump_url = f"https://discord.com/channels/1/{channel.id}/{message_id}"

    async def edit(self, **kwargs):
        return self


class FakePanelChannel:
    def __init__(self, channel_id):
        self.id = channel_id
        self.message = None

    async def fetch_message(self, message_id):
        return self.message

    async def history(self, *, limit):
        if False:
            yield None

    async def send(self, **kwargs):
        self.message = FakePanelMessage(self, 34)
        return self.message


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

    def test_server_settings_ui_exposes_role_and_four_channel_selects(self):
        view = TicketGuildSettingsView(self.store, 1, 2)

        self.assertEqual(len(view.children), 5)
        self.assertEqual(len(view.to_components()), 5)
        role_select = next(
            item for item in view.children
            if isinstance(item, TicketSettingsRoleSelect)
        )
        self.assertEqual(
            [
                item.placeholder
                for item in view.children
                if getattr(item, "placeholder", None) and item is not role_select
            ],
            [
                "Categoria onde tickets novos serão criados",
                "Canal para logs de tickets",
                "Categoria para tickets arquivados",
                "Canal para avaliações",
            ],
        )

    def test_role_picker_paginates_all_assignable_roles_and_marks_current(self):
        roles = [
            SimpleNamespace(
                id=role_id,
                name=f"Cargo {role_id}",
                managed=False,
                is_default=lambda: False,
            )
            for role_id in range(1, 31)
        ]
        roles.insert(
            0,
            SimpleNamespace(
                id=0,
                name="@everyone",
                managed=False,
                is_default=lambda: True,
            ),
        )
        self.store.update_guild_settings(
            1,
            staff_role_id=30,
            ticket_category_id=None,
            ratings_channel_id=None,
            logs_channel_id=None,
            archive_category_id=None,
        )

        first_page = TicketGuildSettingsView(self.store, 1, 2, roles, role_page=0)
        role_select = next(
            item for item in first_page.children
            if isinstance(item, TicketSettingsRoleSelect)
        )
        self.assertEqual(len(role_select.options), 24)
        self.assertFalse(any(option.value == "0" for option in role_select.options))
        self.assertFalse(any(option.value == "30" for option in role_select.options))
        self.assertEqual(role_select.options[-1].value, "__next__")

        second_page = TicketGuildSettingsView(self.store, 1, 2, roles, role_page=1)
        second_role_select = next(
            item for item in second_page.children
            if isinstance(item, TicketSettingsRoleSelect)
        )
        selected_role = next(
            option for option in second_role_select.options
            if option.value == "30"
        )
        self.assertEqual(selected_role.value, "30")
        self.assertTrue(selected_role.default)
        self.assertEqual(second_role_select.options[-1].value, "__previous__")

        selected_page = TicketGuildSettingsView(self.store, 1, 2, roles)
        self.assertEqual(selected_page.role_page, 1)

    def test_panel_edit_confirmation_links_to_updated_message(self):
        self.store.record_panel(1, 12, 34)

        confirmation = mensagem_atualizacao_paineis(
            "✅ Configuração salva.",
            [],
            1,
            self.store,
        )

        self.assertIn("Mensagem editada", confirmation)
        self.assertIn("<#12>", confirmation)
        self.assertIn("https://discord.com/channels/1/12/34", confirmation)

    def test_closed_ticket_log_contains_requester_staff_closer_and_summary(self):
        embed = criar_embed_log_ticket(
            TicketEvent(
                event_id="event-1",
                ticket_id="ticket-1",
                guild_id=1,
                event_type="closed",
                actor_id=44,
                data={
                    "channel_id": 300,
                    "creator_id": 11,
                    "assigned_staff_id": 22,
                    "closed_by_id": 44,
                    "ticket_type": "Suporte",
                    "summary": "Caso resolvido com orientação e testes.",
                },
            )
        )

        fields = {field.name: field.value for field in embed.fields}
        self.assertEqual(fields["Solicitante"], "<@11>")
        self.assertEqual(fields["Atendente que aceitou"], "<@22>")
        self.assertEqual(fields["Finalizado por"], "<@44>")
        self.assertEqual(
            fields["Resumo do atendimento"],
            "Caso resolvido com orientação e testes.",
        )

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
        self.assertEqual(len(modal.children), 4)


class TicketPanelInteractionTests(unittest.IsolatedAsyncioTestCase):
    async def test_publish_panel_reports_new_and_edited_messages(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = TicketConfigStore(Path(temp_dir) / "config.sqlite3")
            channel = FakePanelChannel(12)
            config = store.get_config(1)
            with patch.object(ticket_bot_module.bot, "ticket_store", store):
                published = await publicar_painel_tickets(channel, 1, config)
                self.assertFalse(published.edited)
                self.assertEqual(published.message.id, 34)

                edited = await publicar_painel_tickets(channel, 1, config)
                self.assertTrue(edited.edited)
                self.assertEqual(edited.message.id, 34)

    async def test_role_selection_saves_and_refreshes_setup_controls(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = TicketConfigStore(Path(temp_dir) / "config.sqlite3")
            role = SimpleNamespace(
                id=10,
                name="Equipe",
                managed=False,
                is_default=lambda: False,
            )
            view = TicketGuildSettingsView(store, 1, 2, [role])
            role_select = next(
                item for item in view.children
                if isinstance(item, TicketSettingsRoleSelect)
            )
            role_select._values = ["10"]
            response = SimpleNamespace(edited=None)

            async def edit_message(**kwargs):
                response.edited = kwargs

            interaction = SimpleNamespace(
                guild_id=1,
                guild=SimpleNamespace(roles=[role]),
                user=SimpleNamespace(
                    id=2,
                    guild_permissions=SimpleNamespace(administrator=True),
                ),
                response=SimpleNamespace(edit_message=edit_message),
            )
            with patch.object(
                ticket_bot_module.bot,
                "refresh_ticket_staff_access",
                new_callable=AsyncMock,
                return_value=[],
            ):
                await role_select.callback(interaction)

            self.assertEqual(store.get_config(1).staff_role_id, 10)
            self.assertIsInstance(response.edited["view"], TicketGuildSettingsView)
            self.assertTrue(
                next(
                    option
                    for option in next(
                        item for item in response.edited["view"].children
                        if isinstance(item, TicketSettingsRoleSelect)
                    ).options
                    if option.value == "10"
                ).default
            )

    async def test_role_picker_next_option_changes_page(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = TicketConfigStore(Path(temp_dir) / "config.sqlite3")
            roles = [
                SimpleNamespace(
                    id=role_id,
                    name=f"Cargo {role_id}",
                    managed=False,
                    is_default=lambda: False,
                )
                for role_id in range(1, 26)
            ]
            view = TicketGuildSettingsView(store, 1, 2, roles)
            role_select = next(
                item for item in view.children
                if isinstance(item, TicketSettingsRoleSelect)
            )
            role_select._values = ["__next__"]
            response = SimpleNamespace(edited=None)

            async def edit_message(**kwargs):
                response.edited = kwargs

            interaction = SimpleNamespace(
                guild_id=1,
                user=SimpleNamespace(
                    id=2,
                    guild_permissions=SimpleNamespace(administrator=True),
                ),
                response=SimpleNamespace(edit_message=edit_message),
            )
            await role_select.callback(interaction)

            self.assertEqual(
                next(
                    item for item in response.edited["view"].children
                    if isinstance(item, TicketSettingsRoleSelect)
                ).options[0].value,
                "24",
            )

    async def test_server_channel_selection_is_saved_per_guild(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = TicketConfigStore(Path(temp_dir) / "config.sqlite3")
            view = TicketGuildSettingsView(store, 1, 2)
            response = SimpleNamespace(edited=None)

            async def edit_message(**kwargs):
                response.edited = kwargs

            interaction = SimpleNamespace(
                guild_id=1,
                user=SimpleNamespace(
                    id=2,
                    guild_permissions=SimpleNamespace(administrator=True),
                ),
                response=SimpleNamespace(edit_message=edit_message),
            )

            await view.save_selection(
                interaction,
                "ticket_category_id",
                300,
            )

            self.assertEqual(store.get_config(1).ticket_category_id, 300)
            self.assertIsNone(store.get_config(2).ticket_category_id)
            self.assertIsInstance(response.edited["view"], TicketGuildSettingsView)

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
            config = store.update_guild_settings(
                1,
                staff_role_id=10,
                ticket_category_id=None,
                ratings_channel_id=None,
                logs_channel_id=11,
                archive_category_id=12,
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
