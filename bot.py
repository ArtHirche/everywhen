import asyncio
import logging
from datetime import datetime

import discord
from discord import ui
from discord.ext import commands

from config import settings, validate_settings
from ticket_service import (
    build_ticket_overwrites,
    format_rating_stars,
    parse_ticket_embed,
    sanitize_channel_name,
    user_is_staff,
)
from ticket_store import (
    DEFAULT_TICKET_CONFIG,
    DEFAULT_NEW_TICKET_PROMPT,
    MAX_TICKET_CHOICES,
    TicketChoice,
    TicketConfigStore,
    TicketPanelConfig,
)

logger = logging.getLogger(__name__)

EMOJI_CHOICES = (
    ("🎫", "Atendimento"),
    ("🚨", "Alerta"),
    ("🛠️", "Suporte"),
    ("📖", "Leitura"),
    ("📦", "Pedido"),
    ("💳", "Pagamento"),
    ("🔒", "Segurança"),
    ("👤", "Conta"),
    ("🎮", "Jogos"),
    ("📝", "Relatório"),
    ("📩", "Mensagem"),
    ("🛡️", "Moderação"),
    ("❓", "Dúvida"),
    ("⚙️", "Configuração"),
    ("🆘", "Ajuda"),
    ("📚", "Informações"),
    ("💬", "Conversa"),
    ("🔧", "Problema técnico"),
    ("📢", "Aviso"),
    ("🧾", "Fatura"),
    ("🚚", "Entrega"),
    ("🔑", "Acesso"),
    ("🏠", "Comunidade"),
    ("⭐", "Destaque"),
    ("__none__", "Sem emoji"),
)


class TicketBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        intents.members = True
        intents.message_content = True
        super().__init__(command_prefix="!", intents=intents, help_command=None)
        self._restored_ticket_message_ids: set[int] = set()
        self.ticket_store = TicketConfigStore()

    async def setup_hook(self):
        self.add_view(PainelTicketView(self.ticket_store, DEFAULT_TICKET_CONFIG))
        await self.tree.sync()

    async def refresh_ticket_panels(
        self,
        guild_id: int,
        config: TicketPanelConfig | None = None,
    ) -> list[int]:
        config = config or self.ticket_store.get_config(guild_id)
        failed_channels = []
        for channel_id, message_id in self.ticket_store.list_panels(guild_id):
            channel = self.get_channel(channel_id)
            if channel is None:
                try:
                    channel = await self.fetch_channel(channel_id)
                except discord.NotFound:
                    self.ticket_store.remove_panel(guild_id, channel_id)
                    continue
                except discord.Forbidden:
                    logger.warning("Cannot access saved ticket panel channel %s", channel_id)
                    failed_channels.append(channel_id)
                    continue
                except discord.HTTPException:
                    logger.exception("Failed to fetch saved ticket panel channel %s", channel_id)
                    failed_channels.append(channel_id)
                    continue

            try:
                message = await channel.fetch_message(message_id)
                await message.edit(
                    embed=criar_embed_painel_tickets(config),
                    view=PainelTicketView(self.ticket_store, config),
                )
            except discord.NotFound:
                self.ticket_store.remove_panel(guild_id, channel_id)
            except discord.Forbidden:
                logger.warning("Cannot update saved ticket panel %s", message_id)
                failed_channels.append(channel_id)
            except discord.HTTPException:
                logger.exception("Discord rejected the update for ticket panel %s", message_id)
                failed_channels.append(channel_id)
        return failed_channels

    async def restore_open_ticket_views(self):
        restored = 0
        for guild in self.guilds:
            for channel in guild.text_channels:
                if not (channel.topic or "").startswith("Ticket de "):
                    continue

                async for message in channel.history(limit=1, oldest_first=True):
                    if message.id in self._restored_ticket_message_ids:
                        break
                    if not message.embeds:
                        break

                    metadata = parse_ticket_embed(message.embeds[0])
                    if metadata is None:
                        break

                    self.add_view(
                        ControleTicketView(
                            criador=None,
                            tipo_ticket=metadata.ticket_type,
                            motivo=metadata.reason,
                            criador_id=metadata.creator_id,
                            criador_mention=f"<@{metadata.creator_id}>",
                            staffer_id=metadata.staffer_id,
                            staffer_mention=(
                                f"<@{metadata.staffer_id}>"
                                if metadata.staffer_id is not None
                                else None
                            ),
                        ),
                        message_id=message.id,
                    )
                    self._restored_ticket_message_ids.add(message.id)
                    restored += 1
                    break

        if restored:
            logger.info("Restored controls for %s open ticket(s)", restored)


bot = TicketBot()


class ComentarioAvaliacaoModal(ui.Modal, title="Comentário da Avaliação (Opcional)"):
    comentario = ui.TextInput(
        label="Deixe um comentário sobre o atendimento",
        placeholder="Digite aqui seu feedback (ou deixe em branco)...",
        style=discord.TextStyle.paragraph,
        required=False,
        max_length=500,
    )

    def __init__(self, view_avaliacao: "AvaliacaoView", anonimo: bool):
        super().__init__()
        self.view_avaliacao = view_avaliacao
        self.anonimo = anonimo

    async def on_submit(self, interaction: discord.Interaction):
        avaliacao = self.view_avaliacao
        canal_avaliacoes = (
            bot.get_channel(settings.avaliacoes_channel_id)
            if settings.avaliacoes_channel_id is not None
            else None
        )

        autor_texto = (
            "🕵️ Anônimo"
            if self.anonimo
            else f"{interaction.user.mention} (`{interaction.user.name}`)"
        )

        if canal_avaliacoes:
            embed = discord.Embed(
                title="📊 Nova Avaliação de Atendimento",
                color=discord.Color.gold() if avaliacao.nota >= 3 else discord.Color.orange(),
                timestamp=datetime.now(),
            )
            embed.add_field(
                name="👮 Staffer Avaliado",
                value=avaliacao.staffer.mention if avaliacao.staffer else "Não identificado",
                inline=True,
            )
            embed.add_field(name="👤 Avaliado por", value=autor_texto, inline=True)
            embed.add_field(name="📌 Categoria do Ticket", value=avaliacao.tipo_ticket, inline=True)
            embed.add_field(name="🌟 Nota", value=format_rating_stars(avaliacao.nota), inline=False)

            if self.comentario.value and self.comentario.value.strip():
                embed.add_field(
                    name="💬 Comentário",
                    value=self.comentario.value.strip(),
                    inline=False,
                )

            if not self.anonimo and interaction.user.display_avatar:
                embed.set_thumbnail(url=interaction.user.display_avatar.url)

            await canal_avaliacoes.send(embed=embed)

        for item in avaliacao.children:
            item.disabled = True

        await interaction.response.edit_message(
            content=(
                "✅ **Obrigado! Sua avaliação foi enviada com sucesso"
                f" ({'Anônima' if self.anonimo else 'Pública'}).**"
            ),
            embed=None,
            view=avaliacao,
        )


class AvaliacaoView(ui.View):
    def __init__(self, staffer: discord.Member | discord.User | None, tipo_ticket: str):
        super().__init__(timeout=86400)
        self.staffer = staffer
        self.tipo_ticket = tipo_ticket
        self.nota: int | None = None

    @ui.select(
        placeholder="⭐ Selecione uma nota de 0 a 5 estrelas...",
        options=[
            discord.SelectOption(label="0 Estrelas", value="0", description="Atendimento péssimo", emoji="0️⃣"),
            discord.SelectOption(label="1 Estrela", value="1", description="Atendimento muito ruim", emoji="1️⃣"),
            discord.SelectOption(label="2 Estrelas", value="2", description="Atendimento ruim", emoji="2️⃣"),
            discord.SelectOption(label="3 Estrelas", value="3", description="Atendimento regular", emoji="3️⃣"),
            discord.SelectOption(label="4 Estrelas", value="4", description="Atendimento bom", emoji="4️⃣"),
            discord.SelectOption(label="5 Estrelas", value="5", description="Atendimento excelente!", emoji="5️⃣"),
        ],
        row=0,
    )
    async def selecionar_nota(self, interaction: discord.Interaction, select: ui.Select):
        self.nota = int(select.values[0])
        await interaction.response.defer()

    @ui.button(label="Enviar (Identificado)", style=discord.ButtonStyle.success, emoji="✅", row=1)
    async def enviar_identificado(self, interaction: discord.Interaction, button: ui.Button):
        if self.nota is None:
            return await interaction.response.send_message(
                "⚠️ Por favor, selecione uma nota de **0 a 5 estrelas** no menu acima antes de enviar!",
                ephemeral=True,
            )
        await interaction.response.send_modal(ComentarioAvaliacaoModal(self, anonimo=False))

    @ui.button(label="Enviar (Anônimo)", style=discord.ButtonStyle.secondary, emoji="🕵️", row=1)
    async def enviar_anonimo(self, interaction: discord.Interaction, button: ui.Button):
        if self.nota is None:
            return await interaction.response.send_message(
                "⚠️ Por favor, selecione uma nota de **0 a 5 estrelas** no menu acima antes de enviar!",
                ephemeral=True,
            )
        await interaction.response.send_modal(ComentarioAvaliacaoModal(self, anonimo=True))

    @ui.button(label="Não quero avaliar", style=discord.ButtonStyle.danger, emoji="✖️", row=1)
    async def pular_avaliacao(self, interaction: discord.Interaction, button: ui.Button):
        for item in self.children:
            item.disabled = True
        await interaction.response.edit_message(
            content="👍 Tudo bem! Você optou por não avaliar o atendimento.",
            embed=None,
            view=self,
        )


class ControleTicketView(ui.View):
    def __init__(
        self,
        criador: discord.Member | discord.User | None,
        tipo_ticket: str,
        motivo: str,
        *,
        criador_id: int | None = None,
        criador_mention: str | None = None,
        staffer_id: int | None = None,
        staffer_mention: str | None = None,
    ):
        super().__init__(timeout=None)
        self.criador = criador
        self.criador_id = criador.id if criador else criador_id
        self.criador_mention = criador.mention if criador else criador_mention
        if self.criador_id is None or self.criador_mention is None:
            raise ValueError("O criador do ticket precisa ter ID e menção.")
        self.tipo_ticket = tipo_ticket
        self.motivo = motivo
        self.staffer_responsavel: discord.Member | discord.User | None = None
        self.staffer_responsavel_id = staffer_id
        self.staffer_responsavel_mention = staffer_mention

        if staffer_id is not None:
            assume_button = next(
                item for item in self.children
                if getattr(item, "custom_id", None) == "assumir_ticket_btn"
            )
            assume_button.disabled = True
            assume_button.label = "Ticket assumido"
            assume_button.style = discord.ButtonStyle.secondary

    def usuario_eh_staff(self, member: discord.Member) -> bool:
        return user_is_staff(member, settings.staff_role_id)

    @ui.button(label="Assumir Ticket", style=discord.ButtonStyle.primary, emoji="✋", custom_id="assumir_ticket_btn")
    async def assumir_ticket(self, interaction: discord.Interaction, button: ui.Button):
        if not self.usuario_eh_staff(interaction.user):
            return await interaction.response.send_message(
                "❌ Apenas membros da **Moderação** podem assumir tickets!",
                ephemeral=True,
            )

        self.staffer_responsavel = interaction.user
        self.staffer_responsavel_id = interaction.user.id
        self.staffer_responsavel_mention = interaction.user.mention
        button.disabled = True
        button.label = f"Assumido por {interaction.user.display_name}"
        button.style = discord.ButtonStyle.secondary

        embed = interaction.message.embeds[0]
        embed.set_field_at(
            index=2,
            name="👮 Staffer Responsável",
            value=interaction.user.mention,
            inline=True,
        )

        await interaction.response.edit_message(embed=embed, view=self)
        await interaction.channel.send(
            f"✅ O staffer {interaction.user.mention} assumiu este ticket e irá atendê-lo, {self.criador_mention}!"
        )

    @ui.button(label="Fechar Ticket", style=discord.ButtonStyle.danger, emoji="🔒", custom_id="fechar_ticket_btn")
    async def fechar_ticket(self, interaction: discord.Interaction, button: ui.Button):
        if not self.usuario_eh_staff(interaction.user):
            return await interaction.response.send_message(
                "❌ Apenas membros da **Moderação** podem fechar o ticket!",
                ephemeral=True,
            )

        if self.staffer_responsavel_id is None:
            self.staffer_responsavel = interaction.user
            self.staffer_responsavel_id = interaction.user.id
            self.staffer_responsavel_mention = interaction.user.mention
        elif self.staffer_responsavel is None:
            self.staffer_responsavel = await bot.fetch_user(
                self.staffer_responsavel_id
            )

        for item in self.children:
            item.disabled = True
        await interaction.response.edit_message(view=self)

        await interaction.channel.send(
            "🔒 **Ticket encerrado!** Este canal temporário será deletado em **5 segundos**..."
        )

        try:
            criador = self.criador or await bot.fetch_user(self.criador_id)
            embed_dm = discord.Embed(
                title="🌟 Avalie o seu Atendimento!",
                description=(
                    f"Olá {self.criador_mention}, seu ticket de **{self.tipo_ticket}** foi finalizado!\n\n"
                    f"👮 **Atendido por:** {self.staffer_responsavel_mention}\n"
                    f"📝 **Motivo inicial:** {self.motivo}\n\n"
                    "Sua avaliação de **0 a 5 estrelas** é **opcional** e você pode escolher enviá-la de forma **pública** ou **anônima**."
                ),
                color=discord.Color.blurple(),
            )
            await criador.send(
                embed=embed_dm,
                view=AvaliacaoView(staffer=self.staffer_responsavel, tipo_ticket=self.tipo_ticket),
            )
        except discord.Forbidden:
            logger.info("Could not send ticket rating DM to user %s", self.criador_id)
        except discord.NotFound:
            logger.warning("Ticket creator %s no longer exists", self.criador_id)

        await asyncio.sleep(5)
        await interaction.channel.delete(reason=f"Ticket fechado por {interaction.user}")


class CriarTicketModal(ui.Modal):
    def __init__(self, choice: TicketChoice):
        super().__init__(title=f"Abrir ticket: {choice.label}"[:45])
        self.choice = choice
        self.tipo_ticket = choice.label
        self.motivo = ui.TextInput(
            label="Descreva o motivo / detalhes",
            placeholder=choice.prompt,
            style=discord.TextStyle.paragraph,
            required=True,
            min_length=5,
            max_length=1000,
        )
        self.add_item(self.motivo)

    async def on_submit(self, interaction: discord.Interaction):
        guild = interaction.guild
        usuario = interaction.user
        cargo_staff = guild.get_role(settings.staff_role_id) if settings.staff_role_id else None

        overwrites = build_ticket_overwrites(guild, usuario, cargo_staff)

        categoria = (
            guild.get_channel(settings.categoria_tickets_id)
            if settings.categoria_tickets_id is not None
            else None
        )
        nome_canal = sanitize_channel_name(usuario.name)

        canal_ticket = await guild.create_text_channel(
            name=nome_canal,
            category=categoria,
            overwrites=overwrites,
            topic=f"Ticket de {usuario.name} | Tipo: {self.tipo_ticket}",
        )

        embed = discord.Embed(
            title=f"🎫 Ticket de Atendimento — {self.tipo_ticket}",
            description="Aguarde, um membro da nossa equipe irá atendê-lo em breve.",
            color=discord.Color.green(),
            timestamp=datetime.now(),
        )
        embed.add_field(name="👤 Autor", value=usuario.mention, inline=True)
        embed.add_field(name="📂 Categoria", value=self.tipo_ticket, inline=True)
        embed.add_field(name="👮 Staffer Responsável", value="*Aguardando staffer assumir...*", inline=True)
        embed.add_field(name="📝 Motivo / Descrição", value=self.motivo.value, inline=False)

        mencao_staff = cargo_staff.mention if cargo_staff else "@here"

        await canal_ticket.send(
            content=f"🔔 Olá {usuario.mention}! Novo ticket aberto. Marcando a equipe: {mencao_staff}",
            embed=embed,
            view=ControleTicketView(criador=usuario, tipo_ticket=self.tipo_ticket, motivo=self.motivo.value),
        )

        await interaction.response.send_message(
            f"✅ Seu ticket foi criado com sucesso em {canal_ticket.mention}!",
            ephemeral=True,
        )


class PainelTicketView(ui.View):
    def __init__(
        self,
        store: TicketConfigStore,
        config: TicketPanelConfig,
    ):
        super().__init__(timeout=None)
        self.store = store
        self.ticket_select = ui.Select(
            placeholder="📂 Selecione o tipo de atendimento...",
            custom_id="painel_ticket_select",
            options=[
                discord.SelectOption(
                    label=choice.label,
                    value=choice.id,
                    description=choice.description or None,
                    emoji=choice.emoji,
                )
                for choice in config.choices
            ],
        )
        self.ticket_select.callback = self.selecionar_preset
        self.add_item(self.ticket_select)

    async def selecionar_preset(self, interaction: discord.Interaction):
        if interaction.guild_id is None:
            return await interaction.response.send_message(
                "Este painel só pode ser usado dentro do servidor.",
                ephemeral=True,
            )

        selected_ids = (interaction.data or {}).get("values", [])
        if not selected_ids:
            return await interaction.response.send_message(
                "Selecione uma opção válida.",
                ephemeral=True,
            )

        config = self.store.get_config(interaction.guild_id)
        choice = next(
            (item for item in config.choices if item.id == selected_ids[0]),
            None,
        )
        current_view = PainelTicketView(self.store, config)
        if choice is None:
            await interaction.response.edit_message(
                embed=criar_embed_painel_tickets(config),
                view=current_view,
            )
            await interaction.followup.send(
                "Essa opção não está mais disponível. O painel foi atualizado.",
                ephemeral=True,
            )
            return

        await interaction.message.edit(
            embed=criar_embed_painel_tickets(config),
            view=current_view,
        )
        await interaction.response.send_modal(CriarTicketModal(choice))


def criar_embed_painel_tickets(config: TicketPanelConfig) -> discord.Embed:
    return discord.Embed(
        title=config.title,
        description=config.description,
        color=discord.Color(config.color),
    )


def criar_embed_setup(
    config: TicketPanelConfig,
    selected_choice_id: str | None = None,
) -> discord.Embed:
    embed = discord.Embed(
        title="⚙️ Configuração do painel de tickets",
        description=(
            "Edite o conteúdo e as opções sem alterar o código. "
            "As mudanças também atualizam os painéis já publicados."
        ),
        color=discord.Color(config.color),
    )
    embed.add_field(name="Título", value=config.title, inline=False)
    embed.add_field(name="Cor do embed", value=f"#{config.color:06X}", inline=False)
    embed.add_field(
        name="Texto do painel",
        value=config.description[:1024],
        inline=False,
    )
    lines = [
        f"{choice.emoji + ' ' if choice.emoji else ''}**{choice.label[:45]}**"
        + (f" — {choice.description[:28]}" if choice.description else "")
        for choice in config.choices[:8]
    ]
    if len(config.choices) > 8:
        lines.append(f"... e mais {len(config.choices) - 8} opções.")
    embed.add_field(
        name=f"Opções configuradas ({len(config.choices)}/{MAX_TICKET_CHOICES})",
        value="\n".join(lines),
        inline=False,
    )
    selected = next(
        (choice for choice in config.choices if choice.id == selected_choice_id),
        None,
    )
    if selected:
        embed.add_field(
            name="Opção selecionada",
            value=f"**{selected.label}**\n"
            f"{selected.description or 'Sem descrição'}\n"
            f"Dica do formulário: {selected.prompt}",
            inline=False,
        )
    return embed


def mensagem_atualizacao_paineis(
    mensagem: str,
    failed_channel_ids: list[int],
) -> str:
    if not failed_channel_ids:
        return mensagem
    channels = ", ".join(f"<#{channel_id}>" for channel_id in failed_channel_ids)
    return (
        f"{mensagem} Não foi possível atualizar o(s) painel(is) em {channels}; "
        "verifique as permissões do bot e tente publicar novamente."
    )


async def publicar_painel_tickets(
    channel: discord.abc.Messageable,
    guild_id: int,
    config: TicketPanelConfig,
) -> discord.Message:
    store = bot.ticket_store
    channel_id = channel.id
    message_id = store.get_panel(guild_id, channel_id)
    view = PainelTicketView(store, config)
    embed = criar_embed_painel_tickets(config)

    if message_id is not None:
        try:
            message = await channel.fetch_message(message_id)
        except discord.NotFound:
            store.remove_panel(guild_id, channel_id)
        else:
            return await message.edit(embed=embed, view=view)

    async for old_message in channel.history(limit=100):
        if not old_message.embeds:
            continue
        if not any(
            getattr(component, "custom_id", None) == "painel_ticket_select"
            for row in old_message.components
            for component in getattr(row, "children", [])
        ):
            continue
        store.record_panel(guild_id, channel_id, old_message.id)
        return await old_message.edit(embed=embed, view=view)

    message = await channel.send(embed=embed, view=view)
    store.record_panel(guild_id, channel_id, message.id)
    return message


def setup_interaction_authorized(
    interaction: discord.Interaction,
    guild_id: int,
    owner_id: int,
) -> bool:
    permissions = getattr(interaction.user, "guild_permissions", None)
    return (
        interaction.guild_id == guild_id
        and interaction.user.id == owner_id
        and bool(permissions and permissions.administrator)
    )


class TicketSetupView(ui.View):
    def __init__(
        self,
        guild_id: int,
        owner_id: int,
        channel_id: int,
        store: TicketConfigStore,
        config: TicketPanelConfig,
        selected_choice_id: str | None = None,
    ):
        super().__init__(timeout=900)
        self.guild_id = guild_id
        self.owner_id = owner_id
        self.channel_id = channel_id
        self.store = store
        self.selected_choice_id = selected_choice_id
        self.choice_select = ui.Select(
            placeholder="Selecione uma opção para editar ou remover",
            custom_id="ticket_setup_choice_select",
            options=[
                discord.SelectOption(
                    label=choice.label,
                    value=choice.id,
                    description=choice.description[:100] or None,
                    emoji=choice.emoji,
                )
                for choice in config.choices
            ],
            row=0,
        )
        self.choice_select.callback = self.selecionar_opcao
        self.add_item(self.choice_select)
        for item in self.children:
            label = getattr(item, "label", None)
            if label == "✏️ Editar opção":
                item.disabled = selected_choice_id is None
            elif label == "🗑️ Remover opção":
                item.disabled = (
                    selected_choice_id is None or len(config.choices) <= 1
                )
            elif label == "➕ Adicionar opção":
                item.disabled = len(config.choices) >= MAX_TICKET_CHOICES

    async def _authorize(self, interaction: discord.Interaction) -> bool:
        if setup_interaction_authorized(interaction, self.guild_id, self.owner_id):
            return True
        await interaction.response.send_message(
            "Somente o administrador que iniciou esta configuração pode alterá-la.",
            ephemeral=True,
        )
        return False

    async def selecionar_opcao(self, interaction: discord.Interaction):
        if not await self._authorize(interaction):
            return
        values = (interaction.data or {}).get("values", [])
        if not values:
            return await interaction.response.send_message(
                "Selecione uma opção válida.",
                ephemeral=True,
            )
        config = self.store.get_config(self.guild_id)
        self.selected_choice_id = values[0]
        for item in self.children:
            label = getattr(item, "label", None)
            if label == "✏️ Editar opção":
                item.disabled = False
            elif label == "🗑️ Remover opção":
                item.disabled = len(config.choices) <= 1
        await interaction.response.edit_message(
            embed=criar_embed_setup(config, self.selected_choice_id),
            view=self,
        )

    @ui.button(label="✏️ Editar textos e cor", style=discord.ButtonStyle.secondary, row=1)
    async def editar_textos(self, interaction: discord.Interaction, button: ui.Button):
        if not await self._authorize(interaction):
            return
        config = self.store.get_config(self.guild_id)
        await interaction.response.send_modal(
            TicketPanelTextModal(
                self.store,
                self.guild_id,
                self.owner_id,
                self.selected_choice_id,
                config,
                interaction.message,
            )
        )

    @ui.button(label="➕ Adicionar opção", style=discord.ButtonStyle.success, row=1)
    async def adicionar_opcao(self, interaction: discord.Interaction, button: ui.Button):
        if not await self._authorize(interaction):
            return
        config = self.store.get_config(self.guild_id)
        if len(config.choices) >= MAX_TICKET_CHOICES:
            return await interaction.response.send_message(
                f"O Discord permite no máximo {MAX_TICKET_CHOICES} opções.",
                ephemeral=True,
            )
        await interaction.response.send_message(
            "Selecione o emoji da nova opção:",
            view=TicketChoiceEmojiView(
                self.store,
                self.guild_id,
                self.owner_id,
                self.selected_choice_id,
                interaction.message,
            ),
            ephemeral=True,
        )

    @ui.button(label="✏️ Editar opção", style=discord.ButtonStyle.primary, row=2)
    async def editar_opcao(self, interaction: discord.Interaction, button: ui.Button):
        if not await self._authorize(interaction):
            return
        config = self.store.get_config(self.guild_id)
        choice = next(
            (item for item in config.choices if item.id == self.selected_choice_id),
            None,
        )
        if choice is None:
            return await interaction.response.send_message(
                "Selecione uma opção válida primeiro.",
                ephemeral=True,
            )
        await interaction.response.send_message(
            "Selecione o emoji da opção:",
            view=TicketChoiceEmojiView(
                self.store,
                self.guild_id,
                self.owner_id,
                choice.id,
                interaction.message,
                choice,
            ),
            ephemeral=True,
        )

    @ui.button(label="🗑️ Remover opção", style=discord.ButtonStyle.danger, row=2)
    async def remover_opcao(self, interaction: discord.Interaction, button: ui.Button):
        if not await self._authorize(interaction):
            return
        config = self.store.get_config(self.guild_id)
        choice = next(
            (item for item in config.choices if item.id == self.selected_choice_id),
            None,
        )
        if choice is None:
            return await interaction.response.send_message(
                "Selecione uma opção válida primeiro.",
                ephemeral=True,
            )
        await interaction.response.send_message(
            f"Confirma remover **{choice.label}**? Esta ação não pode ser desfeita.",
            view=ConfirmarRemocaoOpcaoView(
                self.store,
                self.guild_id,
                self.owner_id,
                choice.id,
                interaction.message,
            ),
            ephemeral=True,
        )

    @ui.button(
        label="📢 Publicar / atualizar painel",
        style=discord.ButtonStyle.success,
        row=3,
    )
    async def publicar_painel(self, interaction: discord.Interaction, button: ui.Button):
        if not await self._authorize(interaction):
            return
        if interaction.channel is None:
            return await interaction.response.send_message(
                "Não foi possível identificar o canal para publicar o painel.",
                ephemeral=True,
            )
        await interaction.response.defer(ephemeral=True)
        config = self.store.get_config(self.guild_id)
        try:
            message = await publicar_painel_tickets(
                interaction.channel,
                self.guild_id,
                config,
            )
        except discord.Forbidden:
            return await interaction.followup.send(
                "O bot não tem permissão para publicar neste canal.",
                ephemeral=True,
            )
        except discord.HTTPException:
            logger.exception("Failed to publish ticket panel in channel %s", self.channel_id)
            return await interaction.followup.send(
                "O Discord não conseguiu publicar o painel. Tente novamente.",
                ephemeral=True,
            )
        await interaction.followup.send(
            f"✅ Painel publicado ou atualizado: {message.jump_url}",
            ephemeral=True,
        )


class TicketPanelTextModal(ui.Modal, title="Editar textos e cor do painel"):
    def __init__(
        self,
        store: TicketConfigStore,
        guild_id: int,
        owner_id: int,
        selected_choice_id: str | None,
        config: TicketPanelConfig,
        dashboard_message: discord.Message,
    ):
        super().__init__()
        self.store = store
        self.guild_id = guild_id
        self.owner_id = owner_id
        self.selected_choice_id = selected_choice_id
        self.dashboard_message = dashboard_message
        self.title_input = ui.TextInput(
            label="Título do painel",
            default=config.title,
            max_length=256,
        )
        self.description_input = ui.TextInput(
            label="Texto de apresentação",
            default=config.description,
            style=discord.TextStyle.paragraph,
            max_length=4000,
        )
        self.color_input = ui.TextInput(
            label="Cor do embed (hex)",
            placeholder="#5865F2",
            default=f"#{config.color:06X}",
            min_length=6,
            max_length=7,
        )
        self.add_item(self.title_input)
        self.add_item(self.description_input)
        self.add_item(self.color_input)

    async def on_submit(self, interaction: discord.Interaction):
        if not setup_interaction_authorized(interaction, self.guild_id, self.owner_id):
            return await interaction.response.send_message(
                "Somente o administrador que iniciou esta configuração pode alterá-la.",
                ephemeral=True,
            )
        try:
            config = self.store.update_panel_text(
                self.guild_id,
                self.title_input.value,
                self.description_input.value,
                self.color_input.value,
            )
        except ValueError as exc:
            return await interaction.response.send_message(str(exc), ephemeral=True)

        await interaction.response.defer(ephemeral=True)
        failed_channels = await bot.refresh_ticket_panels(self.guild_id, config)
        await self.dashboard_message.edit(
            embed=criar_embed_setup(config, self.selected_choice_id),
            view=TicketSetupView(
                self.guild_id,
                self.owner_id,
                self.dashboard_message.channel.id,
                self.store,
                config,
                self.selected_choice_id,
            ),
        )
        await interaction.followup.send(
            mensagem_atualizacao_paineis(
                "✅ Textos e cor do painel salvos.",
                failed_channels,
            ),
            ephemeral=True,
        )


class TicketChoiceModal(ui.Modal):
    def __init__(
        self,
        store: TicketConfigStore,
        guild_id: int,
        owner_id: int,
        selected_choice_id: str | None,
        dashboard_message: discord.Message,
        choice: TicketChoice | None = None,
        selected_emoji: str | None = None,
    ):
        super().__init__(title="Editar opção de ticket" if choice else "Adicionar opção")
        self.store = store
        self.guild_id = guild_id
        self.owner_id = owner_id
        self.selected_choice_id = selected_choice_id
        self.dashboard_message = dashboard_message
        self.choice_id = choice.id if choice else None
        label = self._strip_leading_emoji(choice.label) if choice else None
        if selected_emoji is None:
            selected_emoji = self._preferred_emoji(choice)
        self.emoji = None if selected_emoji == "__none__" else selected_emoji
        self.existing_prompt = choice.prompt if choice else DEFAULT_NEW_TICKET_PROMPT
        self.label_input = ui.TextInput(
            label="Nome da opção (sem emoji)",
            default=label,
            max_length=100,
        )
        self.description_input = ui.TextInput(
            label="Descrição curta (opcional)",
            default=choice.description if choice and choice.description else None,
            required=False,
            max_length=100,
        )
        self.add_item(self.label_input)
        self.add_item(self.description_input)

    @staticmethod
    def _leading_emoji(label: str) -> str | None:
        for emoji, _ in sorted(
            (item for item in EMOJI_CHOICES if item[0] != "__none__"),
            key=lambda item: len(item[0]),
            reverse=True,
        ):
            if label.startswith(emoji):
                return emoji
        return None

    @classmethod
    def _strip_leading_emoji(cls, label: str) -> str:
        emoji = cls._leading_emoji(label)
        return label[len(emoji):].lstrip() if emoji else label

    @classmethod
    def _preferred_emoji(cls, choice: TicketChoice | None) -> str:
        if choice is None:
            return "🎫"
        available_emojis = {value for value, _ in EMOJI_CHOICES}
        if choice.emoji in available_emojis:
            return choice.emoji
        return cls._leading_emoji(choice.label) or "__none__"

    async def on_submit(self, interaction: discord.Interaction):
        if not setup_interaction_authorized(interaction, self.guild_id, self.owner_id):
            return await interaction.response.send_message(
                "Somente o administrador que iniciou esta configuração pode alterá-la.",
                ephemeral=True,
            )
        try:
            if self.choice_id is None:
                config = self.store.add_choice(
                    self.guild_id,
                    self.label_input.value,
                    self.description_input.value,
                    DEFAULT_NEW_TICKET_PROMPT,
                    self.emoji,
                )
                selected_choice_id = config.choices[-1].id
                message = "✅ Opção adicionada."
            else:
                config = self.store.update_choice(
                    self.guild_id,
                    self.choice_id,
                    self.label_input.value,
                    self.description_input.value,
                    self.existing_prompt,
                    self.emoji,
                )
                selected_choice_id = self.choice_id
                message = "✅ Opção atualizada."
        except ValueError as exc:
            return await interaction.response.send_message(str(exc), ephemeral=True)

        await interaction.response.defer(ephemeral=True)
        failed_channels = await bot.refresh_ticket_panels(self.guild_id, config)
        await self.dashboard_message.edit(
            embed=criar_embed_setup(config, selected_choice_id),
            view=TicketSetupView(
                self.guild_id,
                self.owner_id,
                self.dashboard_message.channel.id,
                self.store,
                config,
                selected_choice_id,
            ),
        )
        await interaction.followup.send(
            mensagem_atualizacao_paineis(message, failed_channels),
            ephemeral=True,
        )


class TicketChoiceEmojiSelect(ui.Select):
    def __init__(
        self,
        store: TicketConfigStore,
        guild_id: int,
        owner_id: int,
        selected_choice_id: str | None,
        dashboard_message: discord.Message,
        choice: TicketChoice | None,
    ):
        selected_emoji = TicketChoiceModal._preferred_emoji(choice)
        super().__init__(
            placeholder="Selecione o emoji desta opção",
            min_values=1,
            max_values=1,
            options=[
                discord.SelectOption(
                    label=emoji_label,
                    value=emoji_value,
                    emoji=emoji_value if emoji_value != "__none__" else None,
                    default=emoji_value == selected_emoji,
                )
                for emoji_value, emoji_label in EMOJI_CHOICES
            ],
        )
        self.store = store
        self.guild_id = guild_id
        self.owner_id = owner_id
        self.selected_choice_id = selected_choice_id
        self.dashboard_message = dashboard_message
        self.choice = choice

    async def callback(self, interaction: discord.Interaction):
        if not setup_interaction_authorized(
            interaction,
            self.guild_id,
            self.owner_id,
        ):
            return await interaction.response.send_message(
                "Somente o administrador que iniciou esta configuração pode alterá-la.",
                ephemeral=True,
            )
        await interaction.response.send_modal(
            TicketChoiceModal(
                self.store,
                self.guild_id,
                self.owner_id,
                self.selected_choice_id,
                self.dashboard_message,
                self.choice,
                self.values[0],
            )
        )


class TicketChoiceEmojiView(ui.View):
    def __init__(
        self,
        store: TicketConfigStore,
        guild_id: int,
        owner_id: int,
        selected_choice_id: str | None,
        dashboard_message: discord.Message,
        choice: TicketChoice | None = None,
    ):
        super().__init__(timeout=180)
        self.add_item(
            TicketChoiceEmojiSelect(
                store,
                guild_id,
                owner_id,
                selected_choice_id,
                dashboard_message,
                choice,
            )
        )


class ConfirmarRemocaoOpcaoView(ui.View):
    def __init__(
        self,
        store: TicketConfigStore,
        guild_id: int,
        owner_id: int,
        choice_id: str,
        dashboard_message: discord.Message,
    ):
        super().__init__(timeout=60)
        self.store = store
        self.guild_id = guild_id
        self.owner_id = owner_id
        self.choice_id = choice_id
        self.dashboard_message = dashboard_message

    @ui.button(label="Confirmar remoção", style=discord.ButtonStyle.danger)
    async def confirmar(self, interaction: discord.Interaction, button: ui.Button):
        if not setup_interaction_authorized(interaction, self.guild_id, self.owner_id):
            return await interaction.response.send_message(
                "Somente o administrador que iniciou esta configuração pode alterá-la.",
                ephemeral=True,
            )
        try:
            config = self.store.remove_choice(self.guild_id, self.choice_id)
        except ValueError as exc:
            return await interaction.response.send_message(str(exc), ephemeral=True)

        await interaction.response.defer(ephemeral=True)
        failed_channels = await bot.refresh_ticket_panels(self.guild_id, config)
        await self.dashboard_message.edit(
            embed=criar_embed_setup(config),
            view=TicketSetupView(
                self.guild_id,
                self.owner_id,
                self.dashboard_message.channel.id,
                self.store,
                config,
            ),
        )
        await interaction.followup.send(
            mensagem_atualizacao_paineis("✅ Opção removida.", failed_channels),
            ephemeral=True,
        )
        self.stop()

    @ui.button(label="Cancelar", style=discord.ButtonStyle.secondary)
    async def cancelar(self, interaction: discord.Interaction, button: ui.Button):
        if not setup_interaction_authorized(interaction, self.guild_id, self.owner_id):
            return await interaction.response.send_message(
                "Somente o administrador que iniciou esta configuração pode alterá-la.",
                ephemeral=True,
            )
        await interaction.response.edit_message(
            content="Remoção cancelada.",
            view=None,
        )
        self.stop()


@bot.event
async def on_ready():
    print(f"🤖 Bot conectado com sucesso como {bot.user} (ID: {bot.user.id})")
    await bot.restore_open_ticket_views()


@bot.tree.command(
    name="setup",
    description="Abre a interface para configurar o painel de tickets",
)
@discord.app_commands.checks.has_permissions(administrator=True)
async def setup(interaction: discord.Interaction):
    if interaction.guild_id is None or interaction.channel is None:
        return await interaction.response.send_message(
            "O setup só pode ser usado em um canal do servidor.",
            ephemeral=True,
        )
    config = bot.ticket_store.get_config(interaction.guild_id)
    await interaction.response.send_message(
        embed=criar_embed_setup(config),
        view=TicketSetupView(
            interaction.guild_id,
            interaction.user.id,
            interaction.channel.id,
            bot.ticket_store,
            config,
        ),
    )


@bot.tree.command(
    name="painel_tickets",
    description="Publica ou atualiza o painel configurado no canal atual",
)
@discord.app_commands.checks.has_permissions(administrator=True)
async def painel_tickets(interaction: discord.Interaction):
    if interaction.guild_id is None or interaction.channel is None:
        return await interaction.response.send_message(
            "Este comando só pode ser usado em um canal do servidor.",
            ephemeral=True,
        )
    await interaction.response.defer(ephemeral=True)
    config = bot.ticket_store.get_config(interaction.guild_id)
    try:
        message = await publicar_painel_tickets(
            interaction.channel,
            interaction.guild_id,
            config,
        )
    except discord.Forbidden:
        return await interaction.followup.send(
            "O bot não tem permissão para publicar neste canal.",
            ephemeral=True,
        )
    except discord.HTTPException:
        logger.exception("Failed to publish ticket panel in channel %s", interaction.channel.id)
        return await interaction.followup.send(
            "O Discord não conseguiu publicar o painel. Tente novamente.",
            ephemeral=True,
        )
    await interaction.followup.send(
        f"✅ Painel publicado ou atualizado: {message.jump_url}",
        ephemeral=True,
    )


@bot.tree.command(name="ping", description="Exibe a latência atual do bot")
async def ping(interaction: discord.Interaction):
    latency_ms = round(bot.latency * 1000)
    await interaction.response.send_message(
        f"🏓 Pong! Latência: **{latency_ms} ms**",
        ephemeral=True,
    )


@bot.command(name="setup", help="Abre a interface para configurar os tickets.")
@commands.has_permissions(administrator=True)
async def setup_prefix(ctx: commands.Context):
    if ctx.guild is None:
        return
    config = bot.ticket_store.get_config(ctx.guild.id)
    await ctx.send(
        embed=criar_embed_setup(config),
        view=TicketSetupView(
            ctx.guild.id,
            ctx.author.id,
            ctx.channel.id,
            bot.ticket_store,
            config,
        ),
    )


@bot.command(name="ping", help="Exibe a latência atual do bot.")
async def ping_prefix(ctx: commands.Context):
    latency_ms = round(bot.latency * 1000)
    await ctx.send(f"🏓 Pong! Latência: **{latency_ms} ms**")


@bot.command(
    name="ajuda",
    aliases=["help", "commands", "comandos"],
    help="Lista os comandos e as funções disponíveis.",
)
async def ajuda(ctx: commands.Context):
    embed = discord.Embed(
        title="📚 Ajuda do Everywhen",
        description="Comandos e recursos disponíveis:",
        color=discord.Color.blurple(),
    )
    embed.add_field(
        name="Comandos de prefixo",
        value=(
            "`!setup` — abre o editor de tickets (administradores).\n"
            "`!ping` — mostra a latência do bot.\n"
            "`!ajuda`, `!help`, `!commands` ou `!comandos` — exibe esta ajuda."
        ),
        inline=False,
    )
    embed.add_field(
        name="Comandos slash",
        value=(
            "`/setup` — abre o editor de tickets (administradores).\n"
            "`/painel_tickets` — publica ou atualiza o painel configurado.\n"
            "`/ping` — mostra a latência do bot."
        ),
        inline=False,
    )
    embed.add_field(
        name="No painel e nos tickets",
        value=(
            "Abra um ticket de denúncia ou suporte, use **Assumir Ticket** e "
            "**Fechar Ticket**, e avalie o atendimento opcionalmente por DM."
        ),
        inline=False,
    )
    await ctx.send(embed=embed)


def main():
    validate_settings()
    bot.run(settings.token)


if __name__ == "__main__":
    main()
