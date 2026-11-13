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
    get_ticket_placeholder,
    parse_ticket_embed,
    sanitize_channel_name,
    ticket_options,
    user_is_staff,
)

logger = logging.getLogger(__name__)


class TicketBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        intents.members = True
        intents.message_content = True
        super().__init__(command_prefix="!", intents=intents, help_command=None)
        self._restored_ticket_message_ids: set[int] = set()

    async def setup_hook(self):
        self.add_view(PainelTicketView())
        await self.tree.sync()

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
    def __init__(self, tipo_ticket: str, placeholder_texto: str):
        super().__init__(title=f"Abrir Ticket: {tipo_ticket}")
        self.tipo_ticket = tipo_ticket
        self.motivo = ui.TextInput(
            label="Descreva o motivo / detalhes",
            placeholder=placeholder_texto,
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
    def __init__(self):
        super().__init__(timeout=None)

    @ui.select(
        placeholder="📂 Selecione o tipo de atendimento...",
        custom_id="painel_ticket_select",
        options=[discord.SelectOption(**option) for option in ticket_options()],
    )
    async def selecionar_preset(self, interaction: discord.Interaction, select: ui.Select):
        escolha = select.values[0]
        ticket_types = {option["value"] for option in ticket_options()}
        if escolha not in ticket_types:
            await interaction.response.edit_message(view=PainelTicketView())
            await interaction.followup.send(
                "Essa opção foi removida. O painel foi atualizado; escolha uma opção disponível.",
                ephemeral=True,
            )
            return

        await interaction.message.edit(view=PainelTicketView())
        await interaction.response.send_modal(
            CriarTicketModal(
                tipo_ticket=escolha,
                placeholder_texto=get_ticket_placeholder(escolha),
            )
        )


@bot.event
async def on_ready():
    print(f"🤖 Bot conectado com sucesso como {bot.user} (ID: {bot.user.id})")
    await bot.restore_open_ticket_views()


def criar_embed_painel_tickets() -> discord.Embed:
    return discord.Embed(
        title="🎧 Central de Suporte e Atendimento",
        description=(
            "Precisa de ajuda ou quer falar com a nossa equipe?\n"
            "Selecione uma das opções no menu abaixo para abrir um **ticket privado**:\n\n"
            "🚨 **Denúncia:** Reporte comportamentos inadequados com sigilo.\n"
            "🛠️ **Outro Motivo / Suporte:** Tire dúvidas ou solicite auxílio geral."
        ),
        color=discord.Color.blurple(),
    )


async def enviar_painel_tickets(interaction: discord.Interaction):
    embed = criar_embed_painel_tickets()
    await interaction.channel.send(embed=embed, view=PainelTicketView())
    await interaction.response.send_message("✅ Painel enviado!", ephemeral=True)


@bot.tree.command(
    name="setup",
    description="Configura o canal atual com o painel de abertura de tickets",
)
@discord.app_commands.checks.has_permissions(administrator=True)
async def setup(interaction: discord.Interaction):
    await enviar_painel_tickets(interaction)


@bot.tree.command(
    name="painel_tickets",
    description="Envia o painel de criação de tickets no canal atual",
)
@discord.app_commands.checks.has_permissions(administrator=True)
async def painel_tickets(interaction: discord.Interaction):
    await enviar_painel_tickets(interaction)


@bot.tree.command(name="ping", description="Exibe a latência atual do bot")
async def ping(interaction: discord.Interaction):
    latency_ms = round(bot.latency * 1000)
    await interaction.response.send_message(
        f"🏓 Pong! Latência: **{latency_ms} ms**",
        ephemeral=True,
    )


@bot.command(name="setup", help="Publica o painel de abertura de tickets neste canal.")
@commands.has_permissions(administrator=True)
async def setup_prefix(ctx: commands.Context):
    await ctx.send(embed=criar_embed_painel_tickets(), view=PainelTicketView())
    await ctx.send("✅ Painel de tickets publicado!")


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
            "`!setup` — publica o painel de tickets (administradores).\n"
            "`!ping` — mostra a latência do bot.\n"
            "`!ajuda`, `!help`, `!commands` ou `!comandos` — exibe esta ajuda."
        ),
        inline=False,
    )
    embed.add_field(
        name="Comandos slash",
        value=(
            "`/setup` — publica o painel de tickets (administradores).\n"
            "`/painel_tickets` — alternativa compatível ao `/setup`.\n"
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
