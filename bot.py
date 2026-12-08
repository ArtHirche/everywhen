import asyncio
import logging
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime

import discord
from discord import ui
from discord.ext import commands

from config import settings, validate_settings
from ticket_service import (
    build_ticket_overwrites,
    format_discord_timestamp,
    format_rating_stars,
    format_ticket_close_timer,
    parse_ticket_embed,
    sanitize_channel_name,
    user_is_staff,
)
from ticket_store import (
    DEFAULT_TICKET_CONFIG,
    DEFAULT_NEW_TICKET_PROMPT,
    MIN_CLOSE_SUMMARY_CHARS,
    MAX_TICKET_CHOICES,
    TICKET_CLOSE_DELAY_SECONDS,
    TicketChoice,
    TicketConfigStore,
    TicketEvent,
    TicketPanelConfig,
    TicketRecord,
)

logger = logging.getLogger(__name__)

TICKET_ROLE_PAGE_SIZE = 23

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


def criar_embed_status_ticket(
    source: discord.Embed | None,
    ticket: TicketRecord,
) -> discord.Embed:
    embed = (
        source.copy()
        if source
        else discord.Embed(title=f"🎫 Ticket de Atendimento — {ticket.ticket_type}")
    )
    archived = ticket.status == "archived"
    closing = ticket.status == "closing" and ticket.close_scheduled_at is not None
    if archived:
        embed.description = "🔒 Ticket arquivado. O histórico foi preservado."
        embed.color = discord.Color.red()
    elif closing:
        timer_text = format_ticket_close_timer(ticket.close_scheduled_at)
        embed.description = (
            "⏳ Fechamento agendado. O ticket permanece ativo e será "
            f"arquivado {timer_text}."
        )
        embed.color = discord.Color.orange()
    else:
        embed.description = "Ticket aberto. A equipe poderá continuar o atendimento."
        embed.color = discord.Color.green()
    for index in reversed(range(len(embed.fields))):
        if embed.fields[index].name in {
            "📝 Resumo do atendimento",
            "🔒 Finalizado por",
            "⏳ Arquivamento previsto",
        }:
            embed.remove_field(index)

    staff_value = (
        f"<@{ticket.assigned_staff_id}>"
        if ticket.assigned_staff_id
        else "*Aguardando alguém assumir...*"
    )
    staff_field_index = next(
        (
            index
            for index, field in enumerate(embed.fields)
            if field.name == "👮 Staffer Responsável"
        ),
        None,
    )
    if staff_field_index is None:
        embed.add_field(
            name="👮 Staffer Responsável",
            value=staff_value,
            inline=True,
        )
    else:
        embed.set_field_at(
            staff_field_index,
            name="👮 Staffer Responsável",
            value=staff_value,
            inline=True,
        )
    if closing:
        embed.add_field(
            name="⏳ Arquivamento previsto",
            value=format_ticket_close_timer(ticket.close_scheduled_at),
            inline=True,
        )
        embed.add_field(
            name="🔒 Finalizado por",
            value=f"<@{ticket.closed_by_id}>",
            inline=True,
        )
        embed.add_field(
            name="📝 Resumo do atendimento",
            value=ticket.closing_summary or "Sem resumo",
            inline=False,
        )
    elif archived:
        embed.add_field(
            name="📝 Resumo do atendimento",
            value=ticket.closing_summary or "Sem resumo",
            inline=False,
        )
        embed.add_field(
            name="🔒 Finalizado por",
            value=f"<@{ticket.closed_by_id}>",
            inline=True,
        )
    return embed


def criar_embed_ticket(ticket: TicketRecord) -> discord.Embed:
    embed = discord.Embed(
        title=f"🎫 Ticket de Atendimento — {ticket.ticket_type}",
        description="Aguarde, um membro da equipe irá atendê-lo em breve.",
        color=discord.Color.green(),
        timestamp=datetime.now(),
    )
    embed.add_field(
        name="👤 Autor",
        value=f"<@{ticket.creator_id}>",
        inline=True,
    )
    embed.add_field(
        name="📂 Categoria",
        value=ticket.ticket_type,
        inline=True,
    )
    embed.add_field(
        name="👮 Staffer Responsável",
        value=(
            f"<@{ticket.assigned_staff_id}>"
            if ticket.assigned_staff_id
            else "*Aguardando alguém assumir...*"
        ),
        inline=True,
    )
    embed.add_field(
        name="📝 Motivo / Descrição",
        value=ticket.reason,
        inline=False,
    )
    return criar_embed_status_ticket(embed, ticket)


class TicketBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        intents.members = True
        intents.message_content = True
        super().__init__(command_prefix="!", intents=intents, help_command=None)
        self._restored_ticket_message_ids: set[int] = set()
        self._close_tasks: dict[int, asyncio.Task] = {}
        self.ticket_store = TicketConfigStore()

    async def setup_hook(self):
        self.add_view(PainelTicketView(self.ticket_store, DEFAULT_TICKET_CONFIG))
        await self.tree.sync()

    async def close(self):
        for channel_id in list(self._close_tasks):
            self.cancel_scheduled_ticket_archive(channel_id)
        await super().close()

    def initialize_guild_settings(self, guild_id: int) -> TicketPanelConfig:
        return self.ticket_store.initialize_legacy_settings(
            guild_id,
            settings.staff_role_id,
            settings.avaliacoes_channel_id,
            settings.categoria_tickets_id,
        )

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
            config = self.initialize_guild_settings(guild.id)
            for channel in getattr(guild, "text_channels", []):
                if not (channel.topic or "").startswith("Ticket de "):
                    continue
                if self.ticket_store.get_ticket(channel.id):
                    continue
                try:
                    async for message in channel.history(limit=1, oldest_first=True):
                        if not message.embeds:
                            break
                        metadata = parse_ticket_embed(message.embeds[0])
                        if metadata is None:
                            break
                        self.ticket_store.import_existing_ticket(
                            guild.id,
                            channel.id,
                            message.id,
                            metadata.creator_id,
                            metadata.ticket_type,
                            metadata.reason,
                            metadata.staffer_id,
                        )
                        break
                except (discord.Forbidden, discord.HTTPException, sqlite3.Error):
                    logger.exception(
                        "Could not import legacy ticket from channel %s",
                        channel.id,
                    )

            for channel_id in self.ticket_store.fail_incomplete_ticket_creations(
                guild.id
            ):
                channel = guild.get_channel(channel_id)
                if channel is None:
                    continue
                try:
                    await channel.delete(reason="Recuperação de ticket incompleto")
                except (discord.Forbidden, discord.HTTPException):
                    logger.exception(
                        "Could not delete incomplete ticket channel %s",
                        channel_id,
                    )

            for ticket in self.ticket_store.get_restorable_tickets(guild.id):
                if ticket.message_id in self._restored_ticket_message_ids:
                    continue
                channel = guild.get_channel(ticket.channel_id)
                if channel is None:
                    try:
                        channel = await self.fetch_channel(ticket.channel_id)
                    except discord.NotFound:
                        logger.warning(
                            "Ticket channel %s no longer exists",
                            ticket.channel_id,
                        )
                        self.ticket_store.mark_ticket_missing(ticket.ticket_id)
                        continue
                    except (discord.Forbidden, discord.HTTPException):
                        logger.exception(
                            "Could not restore ticket channel %s",
                            ticket.channel_id,
                        )
                        continue
                try:
                    message = await channel.fetch_message(ticket.message_id)
                except discord.NotFound:
                    logger.warning(
                        "Ticket control message %s no longer exists",
                        ticket.message_id,
                    )
                    try:
                        if ticket.status == "archived":
                            view = TicketArchivedView(self.ticket_store, ticket)
                        elif (
                            ticket.status == "closing"
                            and ticket.close_scheduled_at is not None
                            and ticket.close_scheduled_at > int(time.time())
                        ):
                            view = TicketClosingView(self.ticket_store, ticket)
                        else:
                            view = ControleTicketView(self.ticket_store, ticket)
                        message = await channel.send(
                            embed=criar_embed_ticket(ticket),
                            view=view,
                        )
                        ticket = self.ticket_store.update_ticket_message(
                            ticket.ticket_id,
                            message.id,
                        )
                    except (discord.Forbidden, discord.HTTPException, sqlite3.Error):
                        logger.exception(
                            "Could not recreate ticket controls for channel %s",
                            ticket.channel_id,
                        )
                        continue
                except (discord.Forbidden, discord.HTTPException):
                    logger.exception(
                        "Could not fetch ticket control message %s",
                        ticket.message_id,
                    )
                    continue

                if ticket.status == "closing":
                    now = int(time.time())
                    if (
                        ticket.close_scheduled_at is not None
                        and ticket.close_scheduled_at > now
                    ):
                        try:
                            await message.edit(
                                embed=criar_embed_status_ticket(
                                    message.embeds[0] if message.embeds else None,
                                    ticket,
                                ),
                                view=TicketClosingView(self.ticket_store, ticket),
                            )
                        except discord.HTTPException:
                            logger.exception(
                                "Could not refresh closing ticket controls %s",
                                ticket.channel_id,
                            )
                        self.add_view(
                            TicketClosingView(self.ticket_store, ticket),
                            message_id=ticket.message_id,
                        )
                        if ticket.close_notice_message_id is not None:
                            self.add_view(
                                TicketClosingView(
                                    self.ticket_store,
                                    ticket,
                                    custom_id="reabrir_ticket_timer_btn",
                                ),
                                message_id=ticket.close_notice_message_id,
                            )
                        self.schedule_ticket_archive(ticket)
                    else:
                        notice_message_id = ticket.close_notice_message_id
                        try:
                            archived_ticket = await archive_ticket_channel(
                                ticket,
                                channel,
                                message,
                                self.ticket_store,
                                config,
                                guild,
                                ticket_bot=self,
                            )
                            self.add_view(
                                TicketArchivedView(self.ticket_store, archived_ticket),
                                message_id=archived_ticket.message_id,
                            )
                            await self._update_close_notice_message(
                                channel,
                                notice_message_id,
                                (
                                    "🔒 **Ticket arquivado** "
                                    f"({format_discord_timestamp(int(time.time()), 'f')}). "
                                    "O histórico foi preservado e a equipe pode reabri-lo "
                                    "pelo botão de controle."
                                ),
                            )
                            await send_ticket_rating_request(
                                archived_ticket,
                                config,
                                ticket_bot=self,
                            )
                        except (discord.HTTPException, ValueError, sqlite3.Error):
                            logger.exception(
                                "Could not finish archiving ticket %s after restart",
                                ticket.channel_id,
                            )
                            continue
                elif ticket.status == "archived":
                    try:
                        await message.edit(
                            embed=criar_embed_status_ticket(
                                message.embeds[0] if message.embeds else None,
                                ticket,
                            ),
                            view=TicketArchivedView(self.ticket_store, ticket),
                        )
                    except discord.HTTPException:
                        logger.exception(
                            "Could not refresh archived ticket controls %s",
                            ticket.channel_id,
                        )
                    self.add_view(
                        TicketArchivedView(self.ticket_store, ticket),
                        message_id=ticket.message_id,
                    )
                else:
                    try:
                        await message.edit(
                            embed=criar_embed_status_ticket(
                                message.embeds[0] if message.embeds else None,
                                ticket,
                            ),
                            view=ControleTicketView(self.ticket_store, ticket),
                        )
                    except discord.HTTPException:
                        logger.exception(
                            "Could not refresh open ticket controls %s",
                            ticket.channel_id,
                        )
                    self.add_view(
                        ControleTicketView(self.ticket_store, ticket),
                        message_id=ticket.message_id,
                    )
                self._restored_ticket_message_ids.add(ticket.message_id)
                restored += 1

            await self.flush_ticket_logs(guild.id)

        if restored:
            logger.info("Restored controls for %s ticket(s)", restored)

    def cancel_scheduled_ticket_archive(self, channel_id: int) -> None:
        task = self._close_tasks.pop(channel_id, None)
        if task is not None and not task.done():
            task.cancel()

    def schedule_ticket_archive(self, ticket: TicketRecord) -> asyncio.Task | None:
        if ticket.channel_id is None or ticket.close_scheduled_at is None:
            return None
        self.cancel_scheduled_ticket_archive(ticket.channel_id)
        delay = max(0.0, ticket.close_scheduled_at - time.time())
        task = asyncio.create_task(
            self._run_scheduled_ticket_archive(
                ticket.channel_id,
                ticket.close_scheduled_at,
                delay,
            )
        )
        self._close_tasks[ticket.channel_id] = task
        return task

    async def _update_close_notice_message(
        self,
        channel: discord.abc.Messageable,
        notice_message_id: int | None,
        content: str,
    ) -> bool:
        if notice_message_id is None:
            return False
        try:
            notice_message = await channel.fetch_message(notice_message_id)
            await notice_message.edit(content=content, view=None)
            return True
        except discord.NotFound:
            return False
        except (discord.Forbidden, discord.HTTPException):
            logger.exception(
                "Could not update close notice message %s",
                notice_message_id,
            )
            return False

    async def _run_scheduled_ticket_archive(
        self,
        channel_id: int,
        expected_close_at: int,
        delay: float,
    ) -> None:
        try:
            if delay > 0:
                await asyncio.sleep(delay)

            ticket = self.ticket_store.get_ticket(channel_id)
            if (
                ticket is None
                or ticket.status != "closing"
                or ticket.close_scheduled_at != expected_close_at
            ):
                return

            guild = self.get_guild(ticket.guild_id)
            if guild is None:
                logger.warning(
                    "Guild %s unavailable for scheduled archive of ticket %s",
                    ticket.guild_id,
                    ticket.ticket_id,
                )
                return

            channel = guild.get_channel(channel_id)
            if channel is None:
                try:
                    channel = await self.fetch_channel(channel_id)
                except discord.NotFound:
                    self.ticket_store.mark_ticket_missing(ticket.ticket_id)
                    return
                except (discord.Forbidden, discord.HTTPException):
                    logger.exception(
                        "Could not fetch channel %s for scheduled archive",
                        channel_id,
                    )
                    return

            try:
                message = await channel.fetch_message(ticket.message_id)
            except discord.NotFound:
                try:
                    message = await channel.send(
                        embed=criar_embed_ticket(ticket),
                        view=TicketClosingView(self.ticket_store, ticket),
                    )
                    ticket = self.ticket_store.update_ticket_message(
                        ticket.ticket_id,
                        message.id,
                    )
                except (discord.Forbidden, discord.HTTPException, sqlite3.Error):
                    logger.exception(
                        "Could not recreate ticket control message %s before archive",
                        channel_id,
                    )
                    return
            except (discord.Forbidden, discord.HTTPException):
                logger.exception(
                    "Could not fetch control message %s for scheduled archive",
                    ticket.message_id,
                )
                return

            config = self.ticket_store.get_config(ticket.guild_id)
            notice_message_id = ticket.close_notice_message_id
            try:
                archived_ticket = await archive_ticket_channel(
                    ticket,
                    channel,
                    message,
                    self.ticket_store,
                    config,
                    guild,
                    ticket_bot=self,
                )
            except (
                discord.Forbidden,
                discord.HTTPException,
                ValueError,
                sqlite3.Error,
            ) as exc:
                logger.exception(
                    "Scheduled archive failed for ticket channel %s",
                    channel_id,
                )
                if not isinstance(exc, sqlite3.Error):
                    current = self.ticket_store.get_ticket(channel_id)
                    if current and current.status == "closing":
                        self.ticket_store.cancel_close_ticket(channel_id)
                        current = self.ticket_store.get_ticket(channel_id)
                    if current and current.status == "open":
                        try:
                            await message.edit(
                                embed=criar_embed_status_ticket(
                                    message.embeds[0] if message.embeds else None,
                                    current,
                                ),
                                view=ControleTicketView(self.ticket_store, current),
                            )
                            self.add_view(
                                ControleTicketView(self.ticket_store, current),
                                message_id=current.message_id,
                            )
                        except (discord.Forbidden, discord.HTTPException):
                            logger.exception(
                                "Could not restore control message after failed archive for %s",
                                channel_id,
                            )
                        updated = await self._update_close_notice_message(
                            channel,
                            notice_message_id,
                            "⚠️ Não foi possível arquivar o ticket automaticamente. "
                            "Ele permanece aberto; verifique as permissões e `/setup`.",
                        )
                        if not updated:
                            try:
                                await channel.send(
                                    "⚠️ Não foi possível arquivar o ticket automaticamente. "
                                    "Ele permanece aberto; verifique as permissões e `/setup`."
                                )
                            except (discord.Forbidden, discord.HTTPException):
                                logger.exception(
                                    "Could not notify channel %s about failed archive",
                                    channel_id,
                                )
                return

            self.add_view(
                TicketArchivedView(self.ticket_store, archived_ticket),
                message_id=archived_ticket.message_id,
            )
            await self._update_close_notice_message(
                channel,
                notice_message_id,
                (
                    "🔒 **Ticket arquivado** "
                    f"({format_discord_timestamp(int(time.time()), 'f')}). "
                    "O histórico foi preservado e a equipe pode reabri-lo "
                    "pelo botão de controle."
                ),
            )
            await send_ticket_rating_request(archived_ticket, config, ticket_bot=self)
        except asyncio.CancelledError:
            raise
        finally:
            if self._close_tasks.get(channel_id) is asyncio.current_task():
                self._close_tasks.pop(channel_id, None)

    async def flush_ticket_logs(self, guild_id: int) -> int:
        config = self.ticket_store.get_config(guild_id)
        if config.logs_channel_id is None:
            return len(self.ticket_store.list_pending_ticket_events(guild_id))
        channel = self.get_channel(config.logs_channel_id)
        if channel is None:
            try:
                channel = await self.fetch_channel(config.logs_channel_id)
            except discord.NotFound:
                logger.warning(
                    "Ticket log channel %s no longer exists",
                    config.logs_channel_id,
                )
                return len(self.ticket_store.list_pending_ticket_events(guild_id))
            except (discord.Forbidden, discord.HTTPException):
                logger.exception(
                    "Could not access ticket log channel %s",
                    config.logs_channel_id,
                )
                return len(self.ticket_store.list_pending_ticket_events(guild_id))
        if not isinstance(channel, discord.TextChannel):
            logger.warning(
                "Configured ticket log channel %s is not a text channel",
                config.logs_channel_id,
            )
            return len(self.ticket_store.list_pending_ticket_events(guild_id))

        failed = 0
        for event in self.ticket_store.list_pending_ticket_events(guild_id):
            try:
                await channel.send(
                    embed=criar_embed_log_ticket(event),
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except (discord.Forbidden, discord.NotFound, discord.HTTPException):
                logger.exception(
                    "Could not deliver ticket log event %s",
                    event.event_id,
                )
                failed += 1
                continue
            try:
                self.ticket_store.mark_ticket_event_delivered(event.event_id)
            except sqlite3.Error:
                logger.exception(
                    "Could not mark ticket log event %s as delivered",
                    event.event_id,
                )
                failed += 1
        return failed

    async def refresh_ticket_staff_access(
        self,
        guild_id: int,
        config: TicketPanelConfig,
    ) -> list[int]:
        guild = self.get_guild(guild_id)
        if guild is None:
            return []
        staff_role = guild.get_role(config.staff_role_id) if config.staff_role_id else None
        failed_channels = []
        for ticket in self.ticket_store.get_restorable_tickets(guild_id):
            channel = guild.get_channel(ticket.channel_id)
            if channel is None:
                try:
                    channel = await self.fetch_channel(ticket.channel_id)
                except (discord.Forbidden, discord.HTTPException):
                    logger.exception(
                        "Could not access ticket channel %s to update staff access",
                        ticket.channel_id,
                    )
                    failed_channels.append(ticket.channel_id)
                    continue
            creator = guild.get_member(ticket.creator_id) or discord.Object(
                id=ticket.creator_id
            )
            try:
                await channel.edit(
                    overwrites=build_ticket_overwrites(
                        guild,
                        creator,
                        staff_role,
                        archived=ticket.status == "archived",
                    ),
                    reason="Atualização do cargo de atendimento",
                )
            except (discord.Forbidden, discord.HTTPException):
                logger.exception(
                    "Could not update staff access for ticket %s",
                    ticket.channel_id,
                )
                failed_channels.append(ticket.channel_id)
        return failed_channels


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
        if avaliacao.ratings_channel_id is None:
            return await interaction.response.send_message(
                "O canal de avaliações não está configurado. Avise a equipe.",
                ephemeral=True,
            )
        canal_avaliacoes = bot.get_channel(avaliacao.ratings_channel_id)
        if canal_avaliacoes is None:
            try:
                canal_avaliacoes = await bot.fetch_channel(
                    avaliacao.ratings_channel_id
                )
            except (discord.Forbidden, discord.NotFound, discord.HTTPException):
                logger.exception(
                    "Could not access ratings channel %s",
                    avaliacao.ratings_channel_id,
                )
                return await interaction.response.send_message(
                    "Não foi possível enviar a avaliação porque o canal está "
                    "indisponível. Avise a equipe.",
                    ephemeral=True,
                )
        if not isinstance(canal_avaliacoes, discord.TextChannel):
            return await interaction.response.send_message(
                "O canal de avaliações configurado não é um canal de texto.",
                ephemeral=True,
            )

        autor_texto = (
            "🕵️ Anônimo"
            if self.anonimo
            else f"{interaction.user.mention} (`{interaction.user.name}`)"
        )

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

        try:
            await canal_avaliacoes.send(embed=embed)
        except (discord.Forbidden, discord.HTTPException):
            logger.exception(
                "Could not publish ticket rating to channel %s",
                avaliacao.ratings_channel_id,
            )
            return await interaction.response.send_message(
                "Não foi possível publicar sua avaliação. Tente novamente mais tarde.",
                ephemeral=True,
            )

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
    def __init__(
        self,
        staffer: discord.Member | discord.User | None,
        tipo_ticket: str,
        ratings_channel_id: int | None,
    ):
        super().__init__(timeout=86400)
        self.staffer = staffer
        self.tipo_ticket = tipo_ticket
        self.ratings_channel_id = ratings_channel_id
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
    def __init__(self, store: TicketConfigStore, ticket: TicketRecord):
        super().__init__(timeout=None)
        self.store = store
        self.ticket = ticket
        if ticket.assigned_staff_id is not None:
            assume_button = next(
                item for item in self.children
                if getattr(item, "custom_id", None) == "assumir_ticket_btn"
            )
            assume_button.disabled = True
            assume_button.label = "Ticket assumido"
            assume_button.style = discord.ButtonStyle.secondary

    def usuario_eh_staff(self, member: discord.Member) -> bool:
        config = self.store.get_config(self.ticket.guild_id)
        return user_is_staff(member, config.staff_role_id)

    @ui.button(label="Assumir Ticket", style=discord.ButtonStyle.primary, emoji="✋", custom_id="assumir_ticket_btn")
    async def assumir_ticket(self, interaction: discord.Interaction, button: ui.Button):
        if (
            interaction.guild_id != self.ticket.guild_id
            or not self.usuario_eh_staff(interaction.user)
        ):
            return await interaction.response.send_message(
                "❌ Apenas a equipe configurada pode assumir tickets!",
                ephemeral=True,
            )

        try:
            ticket = self.store.claim_ticket(
                interaction.channel.id,
                interaction.user.id,
            )
        except ValueError as exc:
            return await interaction.response.send_message(str(exc), ephemeral=True)
        self.ticket = ticket
        button.disabled = True
        button.label = f"Assumido por {interaction.user.display_name}"
        button.style = discord.ButtonStyle.secondary

        embed = interaction.message.embeds[0]
        for index, field in enumerate(embed.fields):
            if field.name == "👮 Staffer Responsável":
                embed.set_field_at(
                    index,
                    name="👮 Staffer Responsável",
                    value=interaction.user.mention,
                    inline=True,
                )
                break

        await interaction.response.edit_message(embed=embed, view=self)
        await interaction.channel.send(
            f"✅ O staffer {interaction.user.mention} assumiu este ticket "
            f"e irá atendê-lo, <@{ticket.creator_id}>!",
            allowed_mentions=discord.AllowedMentions(users=[interaction.user]),
        )
        await bot.flush_ticket_logs(ticket.guild_id)

    @ui.button(label="Fechar Ticket", style=discord.ButtonStyle.danger, emoji="🔒", custom_id="fechar_ticket_btn")
    async def fechar_ticket(self, interaction: discord.Interaction, button: ui.Button):
        if (
            interaction.guild_id != self.ticket.guild_id
            or not self.usuario_eh_staff(interaction.user)
        ):
            return await interaction.response.send_message(
                "❌ Apenas a equipe configurada pode fechar tickets!",
                ephemeral=True,
            )
        await interaction.response.send_modal(
            TicketCloseSummaryModal(
                self.store,
                self.ticket,
                interaction.message,
            )
        )


class TicketCloseSummaryModal(ui.Modal, title="Finalizar ticket"):
    resumo = ui.TextInput(
        label=f"Resumo do atendimento (mín. {MIN_CLOSE_SUMMARY_CHARS} caracteres)",
        placeholder="Descreva o que foi feito e como o caso foi resolvido.",
        style=discord.TextStyle.paragraph,
        min_length=MIN_CLOSE_SUMMARY_CHARS,
        max_length=1000,
    )

    def __init__(
        self,
        store: TicketConfigStore,
        ticket: TicketRecord,
        ticket_message: discord.Message,
    ):
        super().__init__()
        self.store = store
        self.ticket = ticket
        self.ticket_message = ticket_message

    async def on_submit(self, interaction: discord.Interaction):
        config = self.store.get_config(self.ticket.guild_id)
        if (
            interaction.guild_id != self.ticket.guild_id
            or not user_is_staff(interaction.user, config.staff_role_id)
        ):
            return await interaction.response.send_message(
                "Apenas a equipe configurada pode finalizar este ticket.",
                ephemeral=True,
            )
        archive_category = (
            interaction.guild.get_channel(config.archive_category_id)
            if interaction.guild and config.archive_category_id
            else None
        )
        if not isinstance(archive_category, discord.CategoryChannel):
            return await interaction.response.send_message(
                "A categoria de arquivamento não está configurada corretamente. "
                "Revise `/setup` antes de fechar o ticket.",
                ephemeral=True,
            )

        close_scheduled_at = int(time.time()) + TICKET_CLOSE_DELAY_SECONDS
        try:
            ticket = self.store.begin_close_ticket(
                self.ticket.channel_id,
                interaction.user.id,
                self.resumo.value,
                close_scheduled_at=close_scheduled_at,
            )
        except ValueError as exc:
            return await interaction.response.send_message(str(exc), ephemeral=True)
        except sqlite3.Error:
            logger.exception("Could not schedule close for ticket %s", self.ticket.channel_id)
            return await interaction.response.send_message(
                "O banco de tickets falhou ao agendar o fechamento. Tente novamente.",
                ephemeral=True,
            )

        await interaction.response.defer(ephemeral=True)
        timer_text = format_ticket_close_timer(close_scheduled_at)
        notice_message = None
        try:
            notice_view = TicketClosingView(
                self.store,
                ticket,
                custom_id="reabrir_ticket_timer_btn",
            )
            notice_message = await interaction.channel.send(
                content=(
                    f"⏳ **Fechamento agendado por {interaction.user.mention}.**\n"
                    "Este ticket permanecerá ativo e será arquivado "
                    f"automaticamente {timer_text}.\n"
                    "A equipe pode cancelar o encerramento e reabrir o ticket "
                    "pelo botão abaixo."
                ),
                view=notice_view,
                allowed_mentions=discord.AllowedMentions(users=[interaction.user]),
            )
            ticket = self.store.set_close_notice_message(
                ticket.ticket_id,
                notice_message.id,
            )
            control_embed = criar_embed_status_ticket(
                self.ticket_message.embeds[0] if self.ticket_message.embeds else None,
                ticket,
            )
            control_view = TicketClosingView(self.store, ticket)
            await self.ticket_message.edit(
                embed=control_embed,
                view=control_view,
            )
            bot.add_view(control_view, message_id=ticket.message_id)
            bot.add_view(
                TicketClosingView(
                    self.store,
                    ticket,
                    custom_id="reabrir_ticket_timer_btn",
                ),
                message_id=notice_message.id,
            )
            bot.schedule_ticket_archive(ticket)
        except (discord.Forbidden, discord.HTTPException, ValueError, sqlite3.Error):
            logger.exception("Could not schedule archive for ticket %s", ticket.channel_id)
            bot.cancel_scheduled_ticket_archive(ticket.channel_id)
            self.store.cancel_close_ticket(ticket.channel_id)
            if notice_message is not None:
                try:
                    await notice_message.delete()
                except (discord.Forbidden, discord.NotFound, discord.HTTPException):
                    logger.exception(
                        "Could not remove failed close notice message %s",
                        notice_message.id,
                    )
            return await interaction.followup.send(
                "Não foi possível agendar o fechamento do ticket. Ele continua "
                "aberto; verifique as permissões e tente novamente.",
                ephemeral=True,
            )

        delay_minutes = max(1, round(TICKET_CLOSE_DELAY_SECONDS / 60))
        await interaction.followup.send(
            f"⏳ Fechamento agendado! O ticket permanecerá ativo por "
            f"**{delay_minutes} minutos** e será arquivado {timer_text}. "
            "A equipe pode reabri-lo a qualquer momento.",
            ephemeral=True,
        )


class TicketClosingView(ui.View):
    def __init__(
        self,
        store: TicketConfigStore,
        ticket: TicketRecord,
        *,
        custom_id: str = "reabrir_ticket_fechando_btn",
    ):
        super().__init__(timeout=None)
        self.store = store
        self.ticket = ticket
        self.reopen_button = ui.Button(
            label="Reabrir Ticket",
            style=discord.ButtonStyle.success,
            emoji="🔓",
            custom_id=custom_id,
        )
        self.reopen_button.callback = self.reabrir_ticket
        self.add_item(self.reopen_button)

    async def reabrir_ticket(self, interaction: discord.Interaction):
        config = self.store.get_config(self.ticket.guild_id)
        if (
            interaction.guild_id != self.ticket.guild_id
            or not user_is_staff(interaction.user, config.staff_role_id)
        ):
            return await interaction.response.send_message(
                "Apenas a equipe configurada pode reabrir este ticket.",
                ephemeral=True,
            )
        channel = interaction.channel
        if interaction.guild is None or channel is None:
            return await interaction.response.send_message(
                "Não foi possível identificar o servidor ou canal.",
                ephemeral=True,
            )

        await interaction.response.defer(ephemeral=True)
        existing = self.store.get_ticket(channel.id)
        notice_message_id = (
            existing.close_notice_message_id
            if existing is not None
            else self.ticket.close_notice_message_id
        )
        control_message_id = (
            existing.message_id
            if existing is not None
            else self.ticket.message_id
        )

        bot.cancel_scheduled_ticket_archive(channel.id)
        try:
            ticket = self.store.reopen_closing_ticket(channel.id, interaction.user.id)
        except ValueError as exc:
            return await interaction.followup.send(str(exc), ephemeral=True)
        except sqlite3.Error:
            logger.exception("Could not cancel scheduled close for ticket %s", channel.id)
            return await interaction.followup.send(
                "O banco de tickets falhou ao reabrir o ticket. Tente novamente.",
                ephemeral=True,
            )

        control_updated = False
        if control_message_id is not None:
            try:
                control_message = (
                    interaction.message
                    if interaction.message and interaction.message.id == control_message_id
                    else await channel.fetch_message(control_message_id)
                )
                control_view = ControleTicketView(self.store, ticket)
                await control_message.edit(
                    embed=criar_embed_status_ticket(
                        control_message.embeds[0] if control_message.embeds else None,
                        ticket,
                    ),
                    view=control_view,
                )
                bot.add_view(control_view, message_id=ticket.message_id)
                control_updated = True
            except (discord.Forbidden, discord.NotFound, discord.HTTPException):
                logger.exception(
                    "Ticket %s reopened from closing state but control message could not be updated",
                    ticket.channel_id,
                )

        notice_text = (
            f"🔓 **Fechamento cancelado por {interaction.user.mention}.** "
            "O ticket foi reaberto e voltou a ficar ativo."
        )
        notice_updated = False
        if notice_message_id is not None:
            try:
                notice_message = (
                    interaction.message
                    if interaction.message and interaction.message.id == notice_message_id
                    else await channel.fetch_message(notice_message_id)
                )
                await notice_message.edit(content=notice_text, view=None)
                notice_updated = True
            except (discord.Forbidden, discord.NotFound, discord.HTTPException):
                logger.exception(
                    "Could not update close notice message %s on reopen",
                    notice_message_id,
                )
        if not notice_updated:
            try:
                await channel.send(
                    notice_text,
                    allowed_mentions=discord.AllowedMentions(users=[interaction.user]),
                )
            except (discord.Forbidden, discord.HTTPException):
                logger.exception(
                    "Could not announce reopen in channel %s",
                    ticket.channel_id,
                )

        await bot.flush_ticket_logs(ticket.guild_id)
        if not control_updated:
            return await interaction.followup.send(
                "O ticket foi reaberto, mas não foi possível atualizar a mensagem "
                "de controle. Os controles serão reparados na próxima inicialização.",
                ephemeral=True,
            )
        await interaction.followup.send(
            "✅ Ticket reaberto e fechamento automático cancelado.",
            ephemeral=True,
        )


class TicketArchivedView(ui.View):
    def __init__(self, store: TicketConfigStore, ticket: TicketRecord):
        super().__init__(timeout=None)
        self.store = store
        self.ticket = ticket

    @ui.button(
        label="Reabrir Ticket",
        style=discord.ButtonStyle.success,
        emoji="🔓",
        custom_id="reabrir_ticket_btn",
    )
    async def reabrir_ticket(self, interaction: discord.Interaction, button: ui.Button):
        config = self.store.get_config(self.ticket.guild_id)
        if (
            interaction.guild_id != self.ticket.guild_id
            or not user_is_staff(interaction.user, config.staff_role_id)
        ):
            return await interaction.response.send_message(
                "Apenas a equipe configurada pode reabrir este ticket.",
                ephemeral=True,
            )
        guild = interaction.guild
        channel = interaction.channel
        if guild is None or channel is None:
            return await interaction.response.send_message(
                "Não foi possível identificar o servidor ou canal.",
                ephemeral=True,
            )
        archive_category = guild.get_channel(config.archive_category_id)
        if not isinstance(archive_category, discord.CategoryChannel):
            return await interaction.response.send_message(
                "A categoria de arquivamento não está configurada corretamente.",
                ephemeral=True,
            )
        staff_role = guild.get_role(config.staff_role_id) if config.staff_role_id else None
        creator = guild.get_member(self.ticket.creator_id) or discord.Object(
            id=self.ticket.creator_id
        )

        await interaction.response.defer(ephemeral=True)
        active_category = (
            guild.get_channel(config.ticket_category_id)
            if config.ticket_category_id
            else None
        )
        if config.ticket_category_id and not isinstance(
            active_category,
            discord.CategoryChannel,
        ):
            return await interaction.followup.send(
                "A categoria de tickets ativos não existe mais.",
                ephemeral=True,
            )
        try:
            await channel.edit(
                category=active_category,
                overwrites=build_ticket_overwrites(guild, creator, staff_role),
                reason=f"Ticket reaberto por {interaction.user}",
            )
            ticket = self.store.reopen_ticket(channel.id, interaction.user.id)
        except ValueError as exc:
            try:
                await channel.edit(
                    category=archive_category,
                    overwrites=build_ticket_overwrites(
                        guild,
                        creator,
                        staff_role,
                        archived=True,
                    ),
                    reason="Reabertura não concluída",
                )
            except (discord.Forbidden, discord.HTTPException):
                logger.exception(
                    "Could not roll back failed reopening of ticket %s",
                    channel.id,
                )
                return await interaction.followup.send(
                    "A reabertura não foi registrada e o canal não pôde ser "
                    "rearquivado. A equipe deve revisar o acesso manualmente.",
                    ephemeral=True,
                )
            return await interaction.followup.send(str(exc), ephemeral=True)
        except sqlite3.Error:
            logger.exception("Could not save reopened ticket %s", channel.id)
            try:
                await channel.edit(
                    category=archive_category,
                    overwrites=build_ticket_overwrites(
                        guild,
                        creator,
                        staff_role,
                        archived=True,
                    ),
                    reason="Falha ao registrar reabertura",
                )
            except (discord.Forbidden, discord.HTTPException):
                logger.exception(
                    "Could not restore archived permissions for ticket %s",
                    channel.id,
                )
            return await interaction.followup.send(
                "O banco de tickets falhou ao registrar a reabertura. A equipe "
                "deve verificar o canal antes de tentar novamente.",
                ephemeral=True,
            )
        except (discord.Forbidden, discord.HTTPException):
            logger.exception("Could not reopen ticket %s", channel.id)
            return await interaction.followup.send(
                "Não foi possível reabrir o canal. Verifique as permissões do bot.",
                ephemeral=True,
            )

        embed = criar_embed_status_ticket(
            interaction.message.embeds[0] if interaction.message.embeds else None,
            ticket,
        )
        try:
            await interaction.message.edit(
                embed=embed,
                view=ControleTicketView(self.store, ticket),
            )
        except discord.HTTPException:
            bot.add_view(
                ControleTicketView(self.store, ticket),
                message_id=ticket.message_id,
            )
            logger.exception(
                "Ticket %s reopened but its control message could not be updated",
                ticket.channel_id,
            )
            return await interaction.followup.send(
                "O ticket foi reaberto, mas não foi possível atualizar a mensagem "
                "de controle. Os controles serão reparados na próxima inicialização.",
                ephemeral=True,
            )
        bot.add_view(
            ControleTicketView(self.store, ticket),
            message_id=ticket.message_id,
        )
        await bot.flush_ticket_logs(ticket.guild_id)
        await interaction.followup.send("✅ Ticket reaberto.", ephemeral=True)


async def archive_ticket_channel(
    ticket: TicketRecord,
    channel: discord.abc.GuildChannel,
    message: discord.Message,
    store: TicketConfigStore,
    config: TicketPanelConfig,
    guild: discord.Guild,
    *,
    ticket_bot: TicketBot | None = None,
) -> TicketRecord:
    active_bot = ticket_bot or bot
    archive_category = guild.get_channel(config.archive_category_id)
    if not isinstance(archive_category, discord.CategoryChannel):
        raise ValueError("A categoria de arquivamento não está configurada.")
    creator = guild.get_member(ticket.creator_id) or discord.Object(
        id=ticket.creator_id
    )
    staff_role = guild.get_role(config.staff_role_id) if config.staff_role_id else None

    try:
        await channel.edit(
            category=archive_category,
            overwrites=build_ticket_overwrites(
                guild,
                creator,
                staff_role,
                archived=True,
            ),
            reason=f"Ticket finalizado por {ticket.closed_by_id}",
        )
    except (discord.Forbidden, discord.HTTPException):
        store.cancel_close_ticket(ticket.channel_id)
        raise

    try:
        archived_ticket = store.finish_close_ticket(ticket.channel_id)
    except (ValueError, sqlite3.Error):
        active_category = (
            guild.get_channel(config.ticket_category_id)
            if config.ticket_category_id
            else None
        )
        try:
            await channel.edit(
                category=active_category,
                overwrites=build_ticket_overwrites(
                    guild,
                    creator,
                    staff_role,
                ),
                reason="Falha ao registrar o arquivamento",
            )
        except (discord.Forbidden, discord.HTTPException):
            logger.exception(
                "Could not roll back channel permissions for ticket %s",
                ticket.channel_id,
            )
        store.cancel_close_ticket(ticket.channel_id)
        raise
    embed = criar_embed_status_ticket(
        message.embeds[0] if message.embeds else None,
        archived_ticket,
    )
    await message.edit(
        embed=embed,
        view=TicketArchivedView(store, archived_ticket),
    )
    await active_bot.flush_ticket_logs(ticket.guild_id)
    return archived_ticket


async def send_ticket_rating_request(
    ticket: TicketRecord,
    config: TicketPanelConfig,
    *,
    ticket_bot: TicketBot | None = None,
) -> None:
    active_bot = ticket_bot or bot
    if config.ratings_channel_id is None:
        return
    try:
        requester = await active_bot.fetch_user(ticket.creator_id)
        staff_id = ticket.assigned_staff_id or ticket.closed_by_id
        staffer = await active_bot.fetch_user(staff_id) if staff_id else None
        embed = discord.Embed(
            title="🌟 Avalie o seu atendimento",
            description=(
                f"Seu ticket de **{ticket.ticket_type}** foi finalizado.\n"
                f"Motivo inicial: {ticket.reason}\n"
                f"Resumo: {ticket.closing_summary}"
            ),
            color=discord.Color.blurple(),
        )
        await requester.send(
            embed=embed,
            view=AvaliacaoView(
                staffer,
                ticket.ticket_type,
                config.ratings_channel_id,
            ),
        )
    except discord.Forbidden:
        logger.info("Could not send ticket rating DM to user %s", ticket.creator_id)
    except discord.NotFound:
        logger.warning("Ticket creator %s no longer exists", ticket.creator_id)
    except discord.HTTPException:
        logger.exception("Could not send rating request for ticket %s", ticket.ticket_id)


class CriarTicketModal(ui.Modal):
    def __init__(self, store: TicketConfigStore, choice: TicketChoice):
        super().__init__(title=f"Abrir ticket: {choice.label}"[:45])
        self.store = store
        self.choice = choice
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
        if guild is None or interaction.guild_id is None:
            return await interaction.response.send_message(
                "Tickets só podem ser abertos dentro de um servidor.",
                ephemeral=True,
            )
        await interaction.response.defer(ephemeral=True)
        config = bot.initialize_guild_settings(guild.id)
        if config.logs_channel_id is None or config.archive_category_id is None:
            return await interaction.followup.send(
                "A equipe precisa configurar o canal de logs e a categoria "
                "de tickets arquivados em `/setup` antes de receber tickets.",
                ephemeral=True,
            )
        staff_role = guild.get_role(config.staff_role_id) if config.staff_role_id else None
        logs_channel = (
            guild.get_channel(config.logs_channel_id)
            if config.logs_channel_id
            else None
        )
        archive_category = guild.get_channel(config.archive_category_id)
        category = (
            guild.get_channel(config.ticket_category_id)
            if config.ticket_category_id
            else None
        )
        if (
            staff_role is None
            or not isinstance(logs_channel, discord.TextChannel)
            or not isinstance(archive_category, discord.CategoryChannel)
        ):
            return await interaction.followup.send(
                "A configuração do cargo da equipe, canal de logs ou categoria "
                "de arquivo está inválida. Peça a um administrador para revisar `/setup`.",
                ephemeral=True,
            )
        if config.ticket_category_id and not isinstance(category, discord.CategoryChannel):
            return await interaction.followup.send(
                "A categoria de tickets configurada não existe mais.",
                ephemeral=True,
            )

        try:
            ticket_id = self.store.create_ticket(
                guild.id,
                usuario.id,
                self.choice.label,
                self.motivo.value,
            )
        except ValueError as exc:
            return await interaction.followup.send(str(exc), ephemeral=True)
        except sqlite3.Error:
            logger.exception("Could not reserve a ticket for user %s", usuario.id)
            return await interaction.followup.send(
                "O armazenamento dos tickets está indisponível. Tente novamente "
                "em alguns instantes.",
                ephemeral=True,
            )

        channel = None
        try:
            channel = await guild.create_text_channel(
                name=sanitize_channel_name(
                    f"{usuario.name}-{self.choice.label}-{usuario.id}"
                ),
                category=category,
                overwrites=build_ticket_overwrites(guild, usuario, staff_role),
                topic=f"Ticket de {usuario.name} | Tipo: {self.choice.label}",
            )
            self.store.set_ticket_channel(ticket_id, channel.id)
            ticket = self.store.get_ticket(channel.id)
            message = await channel.send(
                content=(
                    f"🔔 Olá {usuario.mention}! Novo ticket. "
                    f"Equipe: {staff_role.mention}"
                ),
                embed=criar_embed_ticket(ticket),
                view=ControleTicketView(self.store, ticket),
                allowed_mentions=discord.AllowedMentions(
                    users=[usuario],
                    roles=[staff_role],
                ),
            )
            ticket = self.store.mark_ticket_open(ticket_id, message.id)
            bot.add_view(
                ControleTicketView(self.store, ticket),
                message_id=message.id,
            )
            bot._restored_ticket_message_ids.add(message.id)
        except (discord.Forbidden, discord.HTTPException, ValueError, sqlite3.Error):
            try:
                self.store.fail_ticket_creation(ticket_id)
            except sqlite3.Error:
                logger.exception("Could not release incomplete ticket %s", ticket_id)
            if channel is not None:
                try:
                    await channel.delete(reason="Falha ao criar o ticket")
                except (discord.Forbidden, discord.HTTPException):
                    logger.exception(
                        "Could not clean up incomplete ticket channel %s",
                        channel.id,
                    )
            logger.exception("Failed to create a ticket for user %s", usuario.id)
            return await interaction.followup.send(
                "Não foi possível criar o ticket. Verifique as permissões do bot "
                "ou tente novamente mais tarde.",
                ephemeral=True,
            )

        pending_logs = await bot.flush_ticket_logs(guild.id)
        confirmation = f"✅ Seu ticket foi criado: {channel.mention}"
        if pending_logs:
            confirmation += (
                " O canal de logs está indisponível no momento; os registros "
                "serão reenviados automaticamente."
            )
        await interaction.followup.send(
            confirmation,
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

        if (
            config.staff_role_id is None
            or config.logs_channel_id is None
            or config.archive_category_id is None
        ):
            return await interaction.response.send_message(
                "O painel ainda não está pronto. A administração precisa "
                "configurar o cargo da equipe, o canal de logs e a categoria "
                "de arquivados em `/setup`.",
                ephemeral=True,
            )

        await interaction.message.edit(
            embed=criar_embed_painel_tickets(config),
            view=current_view,
        )
        await interaction.response.send_modal(
            CriarTicketModal(self.store, choice)
        )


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
        name="Tickets simultâneos por usuário",
        value=str(config.max_open_tickets),
        inline=True,
    )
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


def criar_embed_log_ticket(event: TicketEvent) -> discord.Embed:
    data = event.data
    channel_id = data.get("channel_id")
    channel_text = f"<#{channel_id}>" if channel_id else "Canal não disponível"
    titles = {
        "opened": "🎫 Ticket aberto",
        "assigned": "✋ Ticket assumido",
        "closed": "🔒 Ticket finalizado",
        "reopened": "🔓 Ticket reaberto",
    }
    embed = discord.Embed(
        title=titles.get(event.event_type, "📋 Atualização de ticket"),
        color=(
            discord.Color.red()
            if event.event_type == "closed"
            else discord.Color.green()
        ),
        timestamp=datetime.now(),
    )
    embed.add_field(name="Canal", value=channel_text, inline=True)
    if data.get("ticket_type"):
        embed.add_field(
            name="Categoria",
            value=str(data["ticket_type"]),
            inline=True,
        )
    if data.get("creator_id"):
        embed.add_field(
            name="Solicitante",
            value=f"<@{data['creator_id']}>",
            inline=True,
        )
    if event.event_type == "opened":
        embed.add_field(
            name="Motivo informado",
            value=str(data.get("reason") or "Sem detalhes"),
            inline=False,
        )
    elif event.event_type == "assigned":
        embed.add_field(
            name="Atendente",
            value=f"<@{data.get('staff_id')}>",
            inline=True,
        )
    elif event.event_type == "closed":
        assigned_id = data.get("assigned_staff_id")
        embed.add_field(
            name="Atendente que aceitou",
            value=f"<@{assigned_id}>" if assigned_id else "Não foi assumido",
            inline=True,
        )
        embed.add_field(
            name="Finalizado por",
            value=f"<@{data.get('closed_by_id')}>",
            inline=True,
        )
        embed.add_field(
            name="Resumo do atendimento",
            value=str(data.get("summary") or "Sem resumo"),
            inline=False,
        )
    elif event.event_type == "reopened":
        embed.add_field(
            name="Reaberto por",
            value=f"<@{event.actor_id}>",
            inline=True,
        )
    embed.set_footer(text=f"Evento {event.event_id}")
    return embed


def mensagem_atualizacao_paineis(
    mensagem: str,
    failed_channel_ids: list[int],
    guild_id: int,
    store: TicketConfigStore,
) -> str:
    updated_panels = [
        (channel_id, message_id)
        for channel_id, message_id in store.list_panels(guild_id)
        if channel_id not in failed_channel_ids
    ]
    if updated_panels:
        locations = ", ".join(
            f"<#{channel_id}> ([abrir mensagem](https://discord.com/channels/"
            f"{guild_id}/{channel_id}/{message_id}))"
            for channel_id, message_id in updated_panels
        )
        mensagem += f" Mensagem editada em: {locations}."
    elif not failed_channel_ids:
        mensagem += " Nenhum painel publicado foi encontrado para editar."

    if failed_channel_ids:
        channels = ", ".join(f"<#{channel_id}>" for channel_id in failed_channel_ids)
        mensagem += (
            f" Não foi possível atualizar o(s) painel(is) em {channels}; "
            "verifique as permissões do bot e tente publicar novamente."
        )
    return mensagem


@dataclass(frozen=True)
class TicketPanelPublishResult:
    message: discord.Message
    edited: bool


async def publicar_painel_tickets(
    channel: discord.abc.Messageable,
    guild_id: int,
    config: TicketPanelConfig,
) -> TicketPanelPublishResult:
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
            edited_message = await message.edit(embed=embed, view=view)
            return TicketPanelPublishResult(edited_message, edited=True)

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
        edited_message = await old_message.edit(embed=embed, view=view)
        return TicketPanelPublishResult(edited_message, edited=True)

    message = await channel.send(embed=embed, view=view)
    store.record_panel(guild_id, channel_id, message.id)
    return TicketPanelPublishResult(message, edited=False)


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
            result = await publicar_painel_tickets(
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
        except sqlite3.Error:
            logger.exception(
                "Could not save published ticket panel in channel %s",
                self.channel_id,
            )
            return await interaction.followup.send(
                "O painel foi enviado, mas não foi possível registrar sua localização. "
                "Tente novamente para atualizar o painel.",
                ephemeral=True,
            )
        message = result.message
        action = "Mensagem editada" if result.edited else "Painel publicado"
        await interaction.followup.send(
            f"✅ {action} em <#{message.channel.id}>: "
            f"[abrir mensagem]({message.jump_url})",
            ephemeral=True,
        )

    @ui.button(
        label="⚙️ Configurar servidor",
        style=discord.ButtonStyle.secondary,
        row=4,
    )
    async def configurar_servidor(
        self,
        interaction: discord.Interaction,
        button: ui.Button,
    ):
        if not await self._authorize(interaction):
            return
        config = self.store.get_config(self.guild_id)
        await interaction.response.send_message(
            embed=criar_embed_config_servidor(config),
            view=TicketGuildSettingsView(
                self.store,
                self.guild_id,
                self.owner_id,
                interaction.guild.roles if interaction.guild else (),
            ),
            ephemeral=True,
        )


def _guild_config_value(value: int | None, mention_format: str) -> str:
    return mention_format.format(value=value) if value else "Não configurado"


def criar_embed_config_servidor(
    config: TicketPanelConfig,
    role_page: int = 0,
    role_page_count: int = 1,
) -> discord.Embed:
    embed = discord.Embed(
        title="⚙️ Configurações de tickets deste servidor",
        description=(
            "Selecione cargos e canais abaixo. As alterações são salvas "
            "automaticamente. Selecione **Mais cargos ▶** ou **◀ Cargos "
            "anteriores** no menu de cargos para navegar pela lista completa. "
            "Cargos gerenciados e @everyone não podem ser usados."
        ),
        color=discord.Color(config.color),
    )
    embed.add_field(
        name="Cargo da equipe",
        value=_guild_config_value(config.staff_role_id, "<@&{value}>"),
        inline=True,
    )
    embed.add_field(
        name="Página de cargos",
        value=f"{role_page + 1}/{role_page_count}",
        inline=True,
    )
    embed.add_field(
        name="Categoria de tickets",
        value=_guild_config_value(config.ticket_category_id, "<#{value}>"),
        inline=True,
    )
    embed.add_field(
        name="Canal de logs",
        value=_guild_config_value(config.logs_channel_id, "<#{value}>"),
        inline=True,
    )
    embed.add_field(
        name="Categoria de arquivados",
        value=_guild_config_value(config.archive_category_id, "<#{value}>"),
        inline=True,
    )
    embed.add_field(
        name="Canal de avaliações",
        value=_guild_config_value(config.ratings_channel_id, "<#{value}>"),
        inline=True,
    )
    embed.add_field(
        name="Tickets simultâneos por usuário",
        value=str(config.max_open_tickets),
        inline=True,
    )
    return embed


class TicketGuildSettingsView(ui.View):
    def __init__(
        self,
        store: TicketConfigStore,
        guild_id: int,
        owner_id: int,
        roles: tuple[discord.Role, ...] | list[discord.Role] = (),
        role_page: int | None = None,
    ):
        super().__init__(timeout=900)
        self.store = store
        self.guild_id = guild_id
        self.owner_id = owner_id
        self.roles = tuple(
            role
            for role in roles
            if not role.is_default() and not role.managed
        )
        config = store.get_config(guild_id)
        if role_page is None:
            selected_role_index = next(
                (
                    index
                    for index, role in enumerate(self.roles)
                    if role.id == config.staff_role_id
                ),
                0,
            )
            role_page = selected_role_index // TICKET_ROLE_PAGE_SIZE
        self.role_page = max(
            0,
            min(role_page, (len(self.roles) - 1) // TICKET_ROLE_PAGE_SIZE),
        )
        self.add_item(TicketSettingsRoleSelect(self))
        self.add_item(
            TicketSettingsChannelSelect(
                self,
                "ticket_category_id",
                "Categoria onde tickets novos serão criados",
                [discord.ChannelType.category],
                1,
            )
        )
        self.add_item(
            TicketSettingsChannelSelect(
                self,
                "logs_channel_id",
                "Canal para logs de tickets",
                [discord.ChannelType.text],
                2,
                min_values=1,
            )
        )
        self.add_item(
            TicketSettingsChannelSelect(
                self,
                "archive_category_id",
                "Categoria para tickets arquivados",
                [discord.ChannelType.category],
                3,
                min_values=1,
            )
        )
        self.add_item(
            TicketSettingsChannelSelect(
                self,
                "ratings_channel_id",
                "Canal para avaliações",
                [discord.ChannelType.text],
                4,
            )
        )

    async def change_role_page(
        self,
        interaction: discord.Interaction,
        role_page: int,
    ):
        if not setup_interaction_authorized(
            interaction,
            self.guild_id,
            self.owner_id,
        ):
            return await interaction.response.send_message(
                "Somente o administrador que iniciou esta configuração pode alterá-la.",
                ephemeral=True,
            )
        updated_view = TicketGuildSettingsView(
            self.store,
            self.guild_id,
            self.owner_id,
            self.roles,
            role_page,
        )
        await interaction.response.edit_message(
            embed=criar_embed_config_servidor(
                self.store.get_config(self.guild_id),
                role_page=updated_view.role_page,
                role_page_count=max(
                    1,
                    (len(self.roles) + TICKET_ROLE_PAGE_SIZE - 1)
                    // TICKET_ROLE_PAGE_SIZE,
                ),
            ),
            view=updated_view,
        )

    async def save_selection(
        self,
        interaction: discord.Interaction,
        setting: str,
        selected_id: int | None,
    ):
        if not setup_interaction_authorized(
            interaction,
            self.guild_id,
            self.owner_id,
        ):
            return await interaction.response.send_message(
                "Somente o administrador que iniciou esta configuração pode alterá-la.",
                ephemeral=True,
            )
        config = self.store.get_config(self.guild_id)
        values = {
            "staff_role_id": config.staff_role_id,
            "ticket_category_id": config.ticket_category_id,
            "ratings_channel_id": config.ratings_channel_id,
            "logs_channel_id": config.logs_channel_id,
            "archive_category_id": config.archive_category_id,
        }
        values[setting] = selected_id
        try:
            config = self.store.update_guild_settings(
                self.guild_id,
                **values,
            )
        except sqlite3.Error:
            logger.exception(
                "Could not save ticket settings for guild %s",
                self.guild_id,
            )
            return await interaction.response.send_message(
                "Não foi possível salvar a configuração. Tente novamente.",
                ephemeral=True,
            )
        await interaction.response.edit_message(
            embed=criar_embed_config_servidor(
                config,
                role_page=self.role_page,
                role_page_count=max(
                    1,
                    (len(self.roles) + TICKET_ROLE_PAGE_SIZE - 1)
                    // TICKET_ROLE_PAGE_SIZE,
                ),
            ),
            view=TicketGuildSettingsView(
                self.store,
                self.guild_id,
                self.owner_id,
                (
                    interaction.guild.roles
                    if getattr(interaction, "guild", None)
                    else self.roles
                ),
                self.role_page,
            ),
        )
        if setting == "staff_role_id":
            try:
                failed_channels = await bot.refresh_ticket_staff_access(
                    self.guild_id,
                    config,
                )
            except (discord.Forbidden, discord.HTTPException, sqlite3.Error):
                logger.exception(
                    "Could not refresh staff access for guild %s",
                    self.guild_id,
                )
                await interaction.followup.send(
                    "Cargo salvo, mas não foi possível atualizar o acesso dos "
                    "tickets existentes. Verifique as permissões do bot e os logs.",
                    ephemeral=True,
                )
                failed_channels = []
            if failed_channels:
                await interaction.followup.send(
                    "Cargo salvo, mas não foi possível atualizar o acesso de "
                    f"{len(failed_channels)} ticket(s). Verifique as permissões do bot.",
                    ephemeral=True,
                )
        if setting == "logs_channel_id" and selected_id is not None:
            pending_events = await bot.flush_ticket_logs(self.guild_id)
            if pending_events:
                await interaction.followup.send(
                    f"Canal salvo; ainda há {pending_events} evento(s) de log "
                    "pendente(s). Verifique se o bot pode enviar mensagens e embeds.",
                    ephemeral=True,
                )


class TicketSettingsRoleSelect(ui.Select):
    def __init__(self, view: TicketGuildSettingsView):
        config = view.store.get_config(view.guild_id)
        first_role = view.role_page * TICKET_ROLE_PAGE_SIZE
        page_roles = view.roles[
            first_role:first_role + TICKET_ROLE_PAGE_SIZE
        ]
        options = [
            discord.SelectOption(
                label=role.name[:100],
                value=str(role.id),
                description=f"ID: {role.id}",
                default=role.id == config.staff_role_id,
            )
            for role in page_roles
        ]
        if view.role_page > 0:
            options.append(
                discord.SelectOption(
                    label="◀ Cargos anteriores",
                    value="__previous__",
                )
            )
        if first_role + TICKET_ROLE_PAGE_SIZE < len(view.roles):
            options.append(
                discord.SelectOption(
                    label="Mais cargos ▶",
                    value="__next__",
                )
            )
        if not options:
            options.append(
                discord.SelectOption(
                    label="Nenhum cargo disponível",
                    value="none",
                )
            )
        super().__init__(
            placeholder="Cargo da equipe que atende tickets",
            min_values=1,
            max_values=1,
            row=0,
            options=options,
            disabled=not page_roles,
        )
        self.settings_view = view

    async def callback(self, interaction: discord.Interaction):
        if not self.values:
            return await interaction.response.send_message(
                "Selecione um cargo disponível.",
                ephemeral=True,
            )
        if self.values[0] == "__previous__":
            return await self.settings_view.change_role_page(
                interaction,
                self.settings_view.role_page - 1,
            )
        if self.values[0] == "__next__":
            return await self.settings_view.change_role_page(
                interaction,
                self.settings_view.role_page + 1,
            )
        try:
            role_id = int(self.values[0])
        except ValueError:
            return await interaction.response.send_message(
                "A seleção de cargo é inválida.",
                ephemeral=True,
            )
        if not any(role.id == role_id for role in self.settings_view.roles):
            return await interaction.response.send_message(
                "Esse cargo não está mais disponível. Atualize o `/setup` e tente novamente.",
                ephemeral=True,
            )
        await self.settings_view.save_selection(
            interaction,
            "staff_role_id",
            role_id,
        )


class TicketSettingsChannelSelect(ui.ChannelSelect):
    def __init__(
        self,
        view: TicketGuildSettingsView,
        setting: str,
        placeholder: str,
        channel_types: list[discord.ChannelType],
        row: int,
        min_values: int = 0,
    ):
        super().__init__(
            placeholder=placeholder,
            channel_types=channel_types,
            min_values=min_values,
            max_values=1,
            row=row,
        )
        self.settings_view = view
        self.setting = setting

    async def callback(self, interaction: discord.Interaction):
        channel_id = self.values[0].id if self.values else None
        await self.settings_view.save_selection(
            interaction,
            self.setting,
            channel_id,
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
        self.ticket_limit_input = ui.TextInput(
            label="Tickets abertos por usuário (1–25)",
            default=str(config.max_open_tickets),
            min_length=1,
            max_length=2,
        )
        self.add_item(self.title_input)
        self.add_item(self.description_input)
        self.add_item(self.color_input)
        self.add_item(self.ticket_limit_input)

    async def on_submit(self, interaction: discord.Interaction):
        if not setup_interaction_authorized(interaction, self.guild_id, self.owner_id):
            return await interaction.response.send_message(
                "Somente o administrador que iniciou esta configuração pode alterá-la.",
                ephemeral=True,
            )
        try:
            ticket_limit = int(self.ticket_limit_input.value)
        except ValueError:
            return await interaction.response.send_message(
                "Informe o limite de tickets como um número inteiro entre 1 e 25.",
                ephemeral=True,
            )
        try:
            config = self.store.update_panel_text(
                self.guild_id,
                self.title_input.value,
                self.description_input.value,
                self.color_input.value,
                ticket_limit,
            )
        except ValueError as exc:
            return await interaction.response.send_message(str(exc), ephemeral=True)
        except sqlite3.Error:
            logger.exception(
                "Could not save ticket panel text for guild %s",
                self.guild_id,
            )
            return await interaction.response.send_message(
                "Não foi possível salvar as alterações. Tente novamente.",
                ephemeral=True,
            )

        await interaction.response.defer(ephemeral=True)
        try:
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
        except (discord.Forbidden, discord.NotFound, discord.HTTPException, sqlite3.Error):
            logger.exception(
                "Ticket panel settings saved but the setup UI could not be refreshed "
                "for guild %s",
                self.guild_id,
            )
            return await interaction.followup.send(
                "As alterações foram salvas, mas não foi possível atualizar a "
                "interface ou os painéis existentes. Execute `/setup` novamente "
                "e verifique as permissões do bot.",
                ephemeral=True,
            )
        await interaction.followup.send(
            mensagem_atualizacao_paineis(
                "✅ Textos e cor do painel salvos.",
                failed_channels,
                self.guild_id,
                self.store,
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
        except sqlite3.Error:
            logger.exception(
                "Could not save ticket choice for guild %s",
                self.guild_id,
            )
            return await interaction.response.send_message(
                "Não foi possível salvar a opção. Tente novamente.",
                ephemeral=True,
            )

        await interaction.response.defer(ephemeral=True)
        try:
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
        except (discord.Forbidden, discord.NotFound, discord.HTTPException, sqlite3.Error):
            logger.exception(
                "Ticket choice saved but the setup UI could not be refreshed "
                "for guild %s",
                self.guild_id,
            )
            return await interaction.followup.send(
                "A opção foi salva, mas não foi possível atualizar a interface "
                "ou os painéis existentes. Execute `/setup` novamente e verifique "
                "as permissões do bot.",
                ephemeral=True,
            )
        await interaction.followup.send(
            mensagem_atualizacao_paineis(
                message,
                failed_channels,
                self.guild_id,
                self.store,
            ),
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
            mensagem_atualizacao_paineis(
                "✅ Opção removida.",
                failed_channels,
                self.guild_id,
                self.store,
            ),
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
        result = await publicar_painel_tickets(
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
    except sqlite3.Error:
        logger.exception(
            "Could not save published ticket panel in channel %s",
            interaction.channel.id,
        )
        return await interaction.followup.send(
            "O painel foi enviado, mas não foi possível registrar sua localização. "
            "Tente novamente para atualizar o painel.",
            ephemeral=True,
        )
    message = result.message
    action = "Mensagem editada" if result.edited else "Painel publicado"
    await interaction.followup.send(
        f"✅ {action} em <#{message.channel.id}>: "
        f"[abrir mensagem]({message.jump_url})",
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
            "**Fechar Ticket** (com resumo obrigatório; o ticket permanece ativo "
            "por 10 minutos com timer no chat antes de arquivar), reabra tickets "
            "em encerramento ou arquivados e avalie o atendimento opcionalmente por DM."
        ),
        inline=False,
    )
    await ctx.send(embed=embed)


def main():
    validate_settings()
    bot.run(settings.token)


if __name__ == "__main__":
    main()
