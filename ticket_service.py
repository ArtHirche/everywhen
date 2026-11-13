from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any

import discord


TICKET_PRESET_PLACEHOLDERS = {
    "🚨 Denúncia": "Informe o acusado, o ocorrido e links de provas (se houver)...",
    "🛠️ Suporte Geral": "Qual o motivo do seu contato? Descreva sua dúvida ou problema...",
}

TICKET_CREATOR_FIELD = "👤 Autor"
TICKET_CATEGORY_FIELD = "📂 Categoria"
TICKET_STAFF_FIELD = "👮 Staffer Responsável"
TICKET_REASON_FIELD = "📝 Motivo / Descrição"


@dataclass(frozen=True)
class TicketMetadata:
    creator_id: int
    ticket_type: str
    reason: str
    staffer_id: int | None


def parse_ticket_embed(embed: Any) -> TicketMetadata | None:
    title = getattr(embed, "title", None) or ""
    if not title.startswith("🎫 Ticket de Atendimento — "):
        return None

    fields = {field.name: field.value for field in embed.fields}
    creator_match = re.search(r"<@!?(\d+)>", fields.get(TICKET_CREATOR_FIELD, ""))
    ticket_type = fields.get(TICKET_CATEGORY_FIELD)
    reason = fields.get(TICKET_REASON_FIELD)
    if creator_match is None or not ticket_type or reason is None:
        return None

    staffer_match = re.search(r"<@!?(\d+)>", fields.get(TICKET_STAFF_FIELD, ""))
    return TicketMetadata(
        creator_id=int(creator_match.group(1)),
        ticket_type=ticket_type,
        reason=reason,
        staffer_id=int(staffer_match.group(1)) if staffer_match else None,
    )


def get_ticket_placeholder(ticket_type: str) -> str:
    return TICKET_PRESET_PLACEHOLDERS.get(ticket_type, "Descreva o motivo / detalhes...")


def format_rating_stars(nota: int) -> str:
    nota = max(0, min(5, int(nota)))
    estrelas_cheias = "⭐" * nota
    estrelas_vazias = "☆" * (5 - nota)
    return f"{estrelas_cheias}{estrelas_vazias} ({nota}/5)"


def sanitize_channel_name(username: str, prefix: str = "ticket") -> str:
    normalized = unicodedata.normalize("NFKD", username).encode("ascii", "ignore").decode("ascii")
    normalized = normalized.strip().lower().replace(" ", "-")
    normalized = "".join(ch for ch in normalized if ch.isalnum() or ch in {"-", "_"})
    if not normalized:
        normalized = "usuario"
    return f"{prefix}-{normalized}"[:90]


def user_is_staff(member: Any, staff_role_id: int | None) -> bool:
    if getattr(member, "guild_permissions", None) and member.guild_permissions.manage_channels:
        return True

    if staff_role_id is None:
        return False

    staff_role = member.guild.get_role(staff_role_id)
    return bool(staff_role and staff_role in member.roles)


def build_ticket_overwrites(guild: Any, user: Any, staff_role: Any | None) -> dict[Any, discord.PermissionOverwrite]:
    overwrites: dict[Any, discord.PermissionOverwrite] = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        user: discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            read_message_history=True,
            attach_files=True,
        ),
        guild.me: discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            manage_channels=True,
            read_message_history=True,
        ),
    }

    if staff_role is not None:
        overwrites[staff_role] = discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            read_message_history=True,
        )

    return overwrites


def ticket_options() -> list[dict[str, str]]:
    return [
        {
            "label": "Denúncia",
            "value": "🚨 Denúncia",
            "description": "Reporte um membro ou quebra de regras",
            "emoji": "🚨",
        },
        {
            "label": "Outro Motivo / Suporte",
            "value": "🛠️ Suporte Geral",
            "description": "Abra um ticket especificando qualquer outro motivo",
            "emoji": "🛠️",
        },
    ]
