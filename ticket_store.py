from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Iterator


MAX_TICKET_CHOICES = 25
DEFAULT_MAX_OPEN_TICKETS = 5
MIN_CLOSE_SUMMARY_CHARS = 50
TICKET_CLOSE_DELAY_SECONDS = 600
DEFAULT_PANEL_COLOR = 0x5865F2
DEFAULT_PANEL_TITLE = "🎧 Central de Suporte e Atendimento"
DEFAULT_PANEL_DESCRIPTION = (
    "Precisa de ajuda ou quer falar com a nossa equipe?\n"
    "Selecione uma das opções no menu abaixo para abrir um **ticket privado**:\n\n"
    "🚨 **Denúncia:** Reporte comportamentos inadequados com sigilo.\n"
    "🛠️ **Outro Motivo / Suporte:** Tire dúvidas ou solicite auxílio geral."
)
DEFAULT_NEW_TICKET_PROMPT = "Descreva os detalhes do seu ticket..."
TICKET_SELECT_COLUMNS = (
    "ticket_id, guild_id, channel_id, message_id, creator_id, ticket_type, "
    "reason, status, assigned_staff_id, closed_by_id, closing_summary, "
    "close_scheduled_at, close_notice_message_id"
)


@dataclass(frozen=True)
class TicketChoice:
    id: str
    label: str
    description: str
    prompt: str
    emoji: str | None = None


@dataclass(frozen=True)
class TicketPanelConfig:
    title: str
    description: str
    choices: tuple[TicketChoice, ...]
    color: int = DEFAULT_PANEL_COLOR
    staff_role_id: int | None = None
    ticket_category_id: int | None = None
    ratings_channel_id: int | None = None
    logs_channel_id: int | None = None
    archive_category_id: int | None = None
    max_open_tickets: int = DEFAULT_MAX_OPEN_TICKETS


@dataclass(frozen=True)
class TicketRecord:
    ticket_id: str
    guild_id: int
    channel_id: int | None
    message_id: int | None
    creator_id: int
    ticket_type: str
    reason: str
    status: str
    assigned_staff_id: int | None
    closed_by_id: int | None
    closing_summary: str | None
    close_scheduled_at: int | None = None
    close_notice_message_id: int | None = None


@dataclass(frozen=True)
class TicketEvent:
    event_id: str
    ticket_id: str
    guild_id: int
    event_type: str
    actor_id: int
    data: dict[str, str | int | None]


DEFAULT_TICKET_CONFIG = TicketPanelConfig(
    title=DEFAULT_PANEL_TITLE,
    description=DEFAULT_PANEL_DESCRIPTION,
    choices=(
        TicketChoice(
            id="🚨 Denúncia",
            label="Denúncia",
            description="Reporte um membro ou quebra de regras",
            prompt="Informe o acusado, o ocorrido e links de provas (se houver)...",
            emoji="🚨",
        ),
        TicketChoice(
            id="🛠️ Suporte Geral",
            label="Outro Motivo / Suporte",
            description="Abra um ticket especificando qualquer outro motivo",
            prompt="Qual o motivo do seu contato? Descreva sua dúvida ou problema...",
            emoji="🛠️",
        ),
    ),
)


class TicketConfigStore:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else Path(__file__).with_name("ticket_config.sqlite3")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute(
                f"""
                CREATE TABLE IF NOT EXISTS guild_ticket_config (
                    guild_id INTEGER PRIMARY KEY,
                    title TEXT NOT NULL,
                    description TEXT NOT NULL,
                    choices_json TEXT NOT NULL,
                    color INTEGER NOT NULL DEFAULT {DEFAULT_PANEL_COLOR},
                    staff_role_id INTEGER,
                    ticket_category_id INTEGER,
                    ratings_channel_id INTEGER,
                    logs_channel_id INTEGER,
                    archive_category_id INTEGER,
                    max_open_tickets INTEGER NOT NULL DEFAULT {DEFAULT_MAX_OPEN_TICKETS},
                    settings_initialized INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            columns = {
                row[1] for row in connection.execute(
                    "PRAGMA table_info(guild_ticket_config)"
                )
            }
            migrations = {
                "color": f"INTEGER NOT NULL DEFAULT {DEFAULT_PANEL_COLOR}",
                "staff_role_id": "INTEGER",
                "ticket_category_id": "INTEGER",
                "ratings_channel_id": "INTEGER",
                "logs_channel_id": "INTEGER",
                "archive_category_id": "INTEGER",
                "max_open_tickets": (
                    f"INTEGER NOT NULL DEFAULT {DEFAULT_MAX_OPEN_TICKETS}"
                ),
                "settings_initialized": "INTEGER NOT NULL DEFAULT 0",
            }
            for name, definition in migrations.items():
                if name not in columns:
                    connection.execute(
                        f"ALTER TABLE guild_ticket_config "
                        f"ADD COLUMN {name} {definition}"
                    )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS ticket_panels (
                    guild_id INTEGER NOT NULL,
                    channel_id INTEGER NOT NULL,
                    message_id INTEGER NOT NULL,
                    PRIMARY KEY (guild_id, channel_id)
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS tickets (
                    ticket_id TEXT PRIMARY KEY,
                    guild_id INTEGER NOT NULL,
                    channel_id INTEGER UNIQUE,
                    message_id INTEGER,
                    creator_id INTEGER NOT NULL,
                    ticket_type TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    status TEXT NOT NULL,
                    assigned_staff_id INTEGER,
                    closed_by_id INTEGER,
                    closing_summary TEXT,
                    close_scheduled_at INTEGER,
                    close_notice_message_id INTEGER,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            ticket_columns = {
                row[1] for row in connection.execute("PRAGMA table_info(tickets)")
            }
            ticket_migrations = {
                "close_scheduled_at": "INTEGER",
                "close_notice_message_id": "INTEGER",
            }
            for name, definition in ticket_migrations.items():
                if name not in ticket_columns:
                    connection.execute(
                        f"ALTER TABLE tickets ADD COLUMN {name} {definition}"
                    )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_tickets_guild_creator_status "
                "ON tickets (guild_id, creator_id, status)"
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS ticket_events (
                    event_id TEXT PRIMARY KEY,
                    ticket_id TEXT NOT NULL,
                    guild_id INTEGER NOT NULL,
                    event_type TEXT NOT NULL,
                    actor_id INTEGER NOT NULL,
                    data_json TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    delivered_at TEXT,
                    FOREIGN KEY(ticket_id) REFERENCES tickets(ticket_id)
                )
                """
            )

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=10)
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def get_config(self, guild_id: int) -> TicketPanelConfig:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT title, description, choices_json, color, staff_role_id,
                    ticket_category_id, ratings_channel_id, logs_channel_id,
                    archive_category_id, max_open_tickets
                """
                "FROM guild_ticket_config WHERE guild_id = ?",
                (guild_id,),
            ).fetchone()
            if row is None:
                self._save_config(connection, guild_id, DEFAULT_TICKET_CONFIG)
                return DEFAULT_TICKET_CONFIG

        choices = tuple(TicketChoice(**item) for item in json.loads(row[2]))
        return TicketPanelConfig(
            title=row[0],
            description=row[1],
            choices=choices,
            color=row[3],
            staff_role_id=row[4],
            ticket_category_id=row[5],
            ratings_channel_id=row[6],
            logs_channel_id=row[7],
            archive_category_id=row[8],
            max_open_tickets=row[9],
        )

    def update_panel_text(
        self,
        guild_id: int,
        title: str,
        description: str,
        color_hex: str | None = None,
        max_open_tickets: int | None = None,
    ) -> TicketPanelConfig:
        title = title.strip()
        description = description.strip()
        if not title or len(title) > 256:
            raise ValueError("O título deve ter entre 1 e 256 caracteres.")
        if not description or len(description) > 4000:
            raise ValueError("A descrição deve ter entre 1 e 4000 caracteres.")

        config = self.get_config(guild_id)
        color = (
            self._parse_panel_color(color_hex)
            if color_hex is not None
            else config.color
        )
        limit = (
            max_open_tickets
            if max_open_tickets is not None
            else config.max_open_tickets
        )
        self._validate_ticket_limit(limit)
        updated = replace(
            config,
            title=title,
            description=description,
            color=color,
            max_open_tickets=limit,
        )
        self._save(guild_id, updated)
        return updated

    def initialize_legacy_settings(
        self,
        guild_id: int,
        staff_role_id: int | None,
        ratings_channel_id: int | None,
        ticket_category_id: int | None,
    ) -> TicketPanelConfig:
        config = self.get_config(guild_id)
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE guild_ticket_config SET
                    staff_role_id = COALESCE(staff_role_id, ?),
                    ratings_channel_id = COALESCE(ratings_channel_id, ?),
                    ticket_category_id = COALESCE(ticket_category_id, ?),
                    settings_initialized = 1
                WHERE guild_id = ? AND settings_initialized = 0
                """,
                (
                    staff_role_id,
                    ratings_channel_id,
                    ticket_category_id,
                    guild_id,
                ),
            )
        return self.get_config(guild_id)

    def update_guild_settings(
        self,
        guild_id: int,
        *,
        staff_role_id: int | None,
        ticket_category_id: int | None,
        ratings_channel_id: int | None,
        logs_channel_id: int | None,
        archive_category_id: int | None,
    ) -> TicketPanelConfig:
        config = self.get_config(guild_id)
        updated = replace(
            config,
            staff_role_id=staff_role_id,
            ticket_category_id=ticket_category_id,
            ratings_channel_id=ratings_channel_id,
            logs_channel_id=logs_channel_id,
            archive_category_id=archive_category_id,
        )
        self._save(guild_id, updated)
        with self._connect() as connection:
            connection.execute(
                "UPDATE guild_ticket_config SET settings_initialized = 1 "
                "WHERE guild_id = ?",
                (guild_id,),
            )
        return updated

    def add_choice(
        self,
        guild_id: int,
        label: str,
        description: str,
        prompt: str,
        emoji: str | None = None,
    ) -> TicketPanelConfig:
        config = self.get_config(guild_id)
        if len(config.choices) >= MAX_TICKET_CHOICES:
            raise ValueError(f"O Discord permite no máximo {MAX_TICKET_CHOICES} opções.")

        choice = self._validated_choice(
            TicketChoice(
                id=uuid.uuid4().hex,
                label=label,
                description=description,
                prompt=prompt,
                emoji=emoji,
            )
        )
        self._ensure_unique_label(config.choices, choice.label)
        updated = replace(config, choices=(*config.choices, choice))
        self._save(guild_id, updated)
        return updated

    def update_choice(
        self,
        guild_id: int,
        choice_id: str,
        label: str,
        description: str,
        prompt: str,
        emoji: str | None = None,
    ) -> TicketPanelConfig:
        config = self.get_config(guild_id)
        existing = next((choice for choice in config.choices if choice.id == choice_id), None)
        if existing is None:
            raise ValueError("A opção selecionada não existe mais.")

        choice = self._validated_choice(
            TicketChoice(
                id=existing.id,
                label=label,
                description=description,
                prompt=prompt,
                emoji=emoji,
            )
        )
        self._ensure_unique_label(
            (item for item in config.choices if item.id != choice_id),
            choice.label,
        )
        updated = replace(
            config,
            choices=tuple(
                choice if item.id == choice_id else item
                for item in config.choices
            ),
        )
        self._save(guild_id, updated)
        return updated

    def remove_choice(self, guild_id: int, choice_id: str) -> TicketPanelConfig:
        config = self.get_config(guild_id)
        choices = tuple(choice for choice in config.choices if choice.id != choice_id)
        if len(choices) == len(config.choices):
            raise ValueError("A opção selecionada não existe mais.")
        if not choices:
            raise ValueError("Mantenha pelo menos uma opção para abrir tickets.")

        updated = replace(config, choices=choices)
        self._save(guild_id, updated)
        return updated

    def record_panel(self, guild_id: int, channel_id: int, message_id: int) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO ticket_panels (guild_id, channel_id, message_id)
                VALUES (?, ?, ?)
                ON CONFLICT(guild_id, channel_id)
                DO UPDATE SET message_id = excluded.message_id
                """,
                (guild_id, channel_id, message_id),
            )

    def get_panel(self, guild_id: int, channel_id: int) -> int | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT message_id FROM ticket_panels "
                "WHERE guild_id = ? AND channel_id = ?",
                (guild_id, channel_id),
            ).fetchone()
        return row[0] if row else None

    def list_panels(self, guild_id: int) -> list[tuple[int, int]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT channel_id, message_id FROM ticket_panels "
                "WHERE guild_id = ? ORDER BY channel_id",
                (guild_id,),
            ).fetchall()
        return [(row[0], row[1]) for row in rows]

    def remove_panel(self, guild_id: int, channel_id: int) -> None:
        with self._connect() as connection:
            connection.execute(
                "DELETE FROM ticket_panels WHERE guild_id = ? AND channel_id = ?",
                (guild_id, channel_id),
            )

    def create_ticket(
        self,
        guild_id: int,
        creator_id: int,
        ticket_type: str,
        reason: str,
    ) -> str:
        config = self.get_config(guild_id)
        ticket_id = uuid.uuid4().hex
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            active_count = connection.execute(
                """
                SELECT COUNT(*) FROM tickets
                WHERE guild_id = ? AND creator_id = ?
                    AND status IN ('creating', 'open', 'closing')
                """,
                (guild_id, creator_id),
            ).fetchone()[0]
            if active_count >= config.max_open_tickets:
                raise ValueError(
                    "Você já atingiu o limite de tickets abertos "
                    f"({config.max_open_tickets})."
                )
            connection.execute(
                """
                INSERT INTO tickets (
                    ticket_id, guild_id, creator_id, ticket_type, reason, status
                ) VALUES (?, ?, ?, ?, ?, 'creating')
                """,
                (ticket_id, guild_id, creator_id, ticket_type, reason),
            )
        return ticket_id

    def set_ticket_channel(self, ticket_id: str, channel_id: int) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE tickets SET channel_id = ?, updated_at = CURRENT_TIMESTAMP
                WHERE ticket_id = ? AND status = 'creating'
                """,
                (channel_id, ticket_id),
            )

    def update_ticket_message(
        self,
        ticket_id: str,
        message_id: int,
    ) -> TicketRecord:
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE tickets SET message_id = ?, updated_at = CURRENT_TIMESTAMP
                WHERE ticket_id = ? AND status IN ('open', 'closing', 'archived')
                """,
                (message_id, ticket_id),
            )
            return self._get_ticket_by_id(connection, ticket_id)

    def mark_ticket_missing(self, ticket_id: str) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE tickets SET status = 'missing',
                    updated_at = CURRENT_TIMESTAMP
                WHERE ticket_id = ? AND status IN ('open', 'closing', 'archived')
                """,
                (ticket_id,),
            )

    def fail_ticket_creation(self, ticket_id: str) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE tickets SET status = 'failed',
                    updated_at = CURRENT_TIMESTAMP
                WHERE ticket_id = ? AND status = 'creating'
                """,
                (ticket_id,),
            )

    def mark_ticket_open(
        self,
        ticket_id: str,
        message_id: int,
    ) -> TicketRecord:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            cursor = connection.execute(
                """
                UPDATE tickets SET message_id = ?, status = 'open',
                    updated_at = CURRENT_TIMESTAMP
                WHERE ticket_id = ? AND status = 'creating'
                """,
                (message_id, ticket_id),
            )
            if cursor.rowcount != 1:
                raise ValueError("Não foi possível registrar o ticket como aberto.")
            record = self._get_ticket_by_id(connection, ticket_id)
            self._add_ticket_event(
                connection,
                record,
                "opened",
                record.creator_id,
                {
                    "channel_id": record.channel_id,
                    "ticket_type": record.ticket_type,
                    "reason": record.reason,
                },
            )
            return record

    def get_ticket(self, channel_id: int) -> TicketRecord | None:
        with self._connect() as connection:
            row = connection.execute(
                f"SELECT {TICKET_SELECT_COLUMNS} FROM tickets WHERE channel_id = ?",
                (channel_id,),
            ).fetchone()
        return self._ticket_from_row(row) if row else None

    def get_restorable_tickets(self, guild_id: int) -> list[TicketRecord]:
        with self._connect() as connection:
            rows = connection.execute(
                f"""
                SELECT {TICKET_SELECT_COLUMNS} FROM tickets
                WHERE guild_id = ? AND status IN ('open', 'closing', 'archived')
                    AND channel_id IS NOT NULL AND message_id IS NOT NULL
                """,
                (guild_id,),
            ).fetchall()
        return [self._ticket_from_row(row) for row in rows]

    def import_existing_ticket(
        self,
        guild_id: int,
        channel_id: int,
        message_id: int,
        creator_id: int,
        ticket_type: str,
        reason: str,
        assigned_staff_id: int | None,
    ) -> TicketRecord:
        with self._connect() as connection:
            row = connection.execute(
                f"SELECT {TICKET_SELECT_COLUMNS} FROM tickets WHERE channel_id = ?",
                (channel_id,),
            ).fetchone()
            if row:
                return self._ticket_from_row(row)
            ticket_id = uuid.uuid4().hex
            connection.execute(
                """
                INSERT INTO tickets (
                    ticket_id, guild_id, channel_id, message_id, creator_id,
                    ticket_type, reason, status, assigned_staff_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'open', ?)
                """,
                (
                    ticket_id,
                    guild_id,
                    channel_id,
                    message_id,
                    creator_id,
                    ticket_type,
                    reason,
                    assigned_staff_id,
                ),
            )
            return self._get_ticket_by_id(connection, ticket_id)

    def fail_incomplete_ticket_creations(self, guild_id: int) -> list[int]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT channel_id FROM tickets
                WHERE guild_id = ? AND status = 'creating'
                """,
                (guild_id,),
            ).fetchall()
            connection.execute(
                """
                UPDATE tickets SET status = 'failed',
                    updated_at = CURRENT_TIMESTAMP
                WHERE guild_id = ? AND status = 'creating'
                """,
                (guild_id,),
            )
        return [row[0] for row in rows if row[0] is not None]

    def claim_ticket(self, channel_id: int, staff_id: int) -> TicketRecord:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            cursor = connection.execute(
                """
                UPDATE tickets SET assigned_staff_id = ?, updated_at = CURRENT_TIMESTAMP
                WHERE channel_id = ? AND status = 'open'
                    AND assigned_staff_id IS NULL
                """,
                (staff_id, channel_id),
            )
            if cursor.rowcount != 1:
                raise ValueError("Este ticket já foi assumido ou não está aberto.")
            record = self._get_ticket_by_channel(connection, channel_id)
            self._add_ticket_event(
                connection,
                record,
                "assigned",
                staff_id,
                {
                    "channel_id": channel_id,
                    "creator_id": record.creator_id,
                    "staff_id": staff_id,
                    "ticket_type": record.ticket_type,
                },
            )
            return record

    def begin_close_ticket(
        self,
        channel_id: int,
        closer_id: int,
        summary: str,
        close_scheduled_at: int | None = None,
    ) -> TicketRecord:
        summary = summary.strip()
        if len(summary) < MIN_CLOSE_SUMMARY_CHARS:
            raise ValueError(
                "O resumo deve ter pelo menos "
                f"{MIN_CLOSE_SUMMARY_CHARS} caracteres."
            )
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            record = self._get_ticket_by_channel(connection, channel_id)
            if record.status != "open":
                raise ValueError("Este ticket não está aberto.")
            cursor = connection.execute(
                """
                UPDATE tickets SET status = 'closing', closed_by_id = ?,
                    closing_summary = ?, close_scheduled_at = ?,
                    close_notice_message_id = NULL,
                    updated_at = CURRENT_TIMESTAMP
                WHERE channel_id = ? AND status = 'open'
                """,
                (closer_id, summary, close_scheduled_at, channel_id),
            )
            if cursor.rowcount != 1:
                raise ValueError("Este ticket já está sendo finalizado.")
            return self._get_ticket_by_channel(connection, channel_id)

    def set_close_notice_message(
        self,
        ticket_id: str,
        notice_message_id: int | None,
    ) -> TicketRecord:
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE tickets SET close_notice_message_id = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE ticket_id = ? AND status = 'closing'
                """,
                (notice_message_id, ticket_id),
            )
            return self._get_ticket_by_id(connection, ticket_id)

    def finish_close_ticket(self, channel_id: int) -> TicketRecord:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            cursor = connection.execute(
                """
                UPDATE tickets SET status = 'archived',
                    close_scheduled_at = NULL,
                    close_notice_message_id = NULL,
                    updated_at = CURRENT_TIMESTAMP
                WHERE channel_id = ? AND status = 'closing'
                """,
                (channel_id,),
            )
            if cursor.rowcount != 1:
                raise ValueError("O ticket não está aguardando arquivamento.")
            record = self._get_ticket_by_channel(connection, channel_id)
            self._add_ticket_event(
                connection,
                record,
                "closed",
                record.closed_by_id or record.creator_id,
                {
                    "channel_id": channel_id,
                    "creator_id": record.creator_id,
                    "assigned_staff_id": record.assigned_staff_id,
                    "closed_by_id": record.closed_by_id,
                    "ticket_type": record.ticket_type,
                    "reason": record.reason,
                    "summary": record.closing_summary,
                },
            )
            return record

    def cancel_close_ticket(self, channel_id: int) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE tickets SET status = 'open', closed_by_id = NULL,
                    closing_summary = NULL, close_scheduled_at = NULL,
                    close_notice_message_id = NULL,
                    updated_at = CURRENT_TIMESTAMP
                WHERE channel_id = ? AND status = 'closing'
                """,
                (channel_id,),
            )

    def reopen_closing_ticket(
        self,
        channel_id: int,
        actor_id: int,
    ) -> TicketRecord:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            record = self._get_ticket_by_channel(connection, channel_id)
            if record.status != "closing":
                raise ValueError("Este ticket não está aguardando encerramento.")
            connection.execute(
                """
                UPDATE tickets SET status = 'open', closed_by_id = NULL,
                    closing_summary = NULL, close_scheduled_at = NULL,
                    close_notice_message_id = NULL,
                    updated_at = CURRENT_TIMESTAMP
                WHERE channel_id = ? AND status = 'closing'
                """,
                (channel_id,),
            )
            record = self._get_ticket_by_channel(connection, channel_id)
            self._add_ticket_event(
                connection,
                record,
                "reopened",
                actor_id,
                {
                    "channel_id": channel_id,
                    "creator_id": record.creator_id,
                    "ticket_type": record.ticket_type,
                    "actor_id": actor_id,
                },
            )
            return record

    def reopen_ticket(self, channel_id: int, actor_id: int) -> TicketRecord:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            record = self._get_ticket_by_channel(connection, channel_id)
            if record.status != "archived":
                raise ValueError("Este ticket não está arquivado.")
            config_row = connection.execute(
                "SELECT max_open_tickets FROM guild_ticket_config WHERE guild_id = ?",
                (record.guild_id,),
            ).fetchone()
            max_open_tickets = (
                config_row[0] if config_row else DEFAULT_MAX_OPEN_TICKETS
            )
            active_count = connection.execute(
                """
                SELECT COUNT(*) FROM tickets
                WHERE guild_id = ? AND creator_id = ?
                    AND status IN ('creating', 'open', 'closing')
                """,
                (record.guild_id, record.creator_id),
            ).fetchone()[0]
            if active_count >= max_open_tickets:
                raise ValueError(
                    "O solicitante já atingiu o limite de tickets abertos."
                )
            connection.execute(
                """
                UPDATE tickets SET status = 'open', assigned_staff_id = NULL,
                    closed_by_id = NULL, closing_summary = NULL,
                    close_scheduled_at = NULL, close_notice_message_id = NULL,
                    updated_at = CURRENT_TIMESTAMP
                WHERE channel_id = ? AND status = 'archived'
                """,
                (channel_id,),
            )
            record = self._get_ticket_by_channel(connection, channel_id)
            self._add_ticket_event(
                connection,
                record,
                "reopened",
                actor_id,
                {
                    "channel_id": channel_id,
                    "creator_id": record.creator_id,
                    "ticket_type": record.ticket_type,
                    "actor_id": actor_id,
                },
            )
            return record

    def list_pending_ticket_events(self, guild_id: int) -> list[TicketEvent]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT event_id, ticket_id, guild_id, event_type, actor_id,
                    data_json
                FROM ticket_events
                WHERE guild_id = ? AND delivered_at IS NULL
                ORDER BY rowid
                """,
                (guild_id,),
            ).fetchall()
        return [
            TicketEvent(
                event_id=row[0],
                ticket_id=row[1],
                guild_id=row[2],
                event_type=row[3],
                actor_id=row[4],
                data=json.loads(row[5]),
            )
            for row in rows
        ]

    def mark_ticket_event_delivered(self, event_id: str) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE ticket_events SET delivered_at = CURRENT_TIMESTAMP
                WHERE event_id = ?
                """,
                (event_id,),
            )

    @staticmethod
    def _ticket_from_row(row) -> TicketRecord:
        return TicketRecord(
            ticket_id=row[0],
            guild_id=row[1],
            channel_id=row[2],
            message_id=row[3],
            creator_id=row[4],
            ticket_type=row[5],
            reason=row[6],
            status=row[7],
            assigned_staff_id=row[8],
            closed_by_id=row[9],
            closing_summary=row[10],
            close_scheduled_at=row[11],
            close_notice_message_id=row[12],
        )

    @classmethod
    def _get_ticket_by_id(
        cls,
        connection: sqlite3.Connection,
        ticket_id: str,
    ) -> TicketRecord:
        row = connection.execute(
            f"SELECT {TICKET_SELECT_COLUMNS} FROM tickets WHERE ticket_id = ?",
            (ticket_id,),
        ).fetchone()
        if row is None:
            raise ValueError("O ticket não foi encontrado.")
        return cls._ticket_from_row(row)

    @classmethod
    def _get_ticket_by_channel(
        cls,
        connection: sqlite3.Connection,
        channel_id: int,
    ) -> TicketRecord:
        row = connection.execute(
            f"SELECT {TICKET_SELECT_COLUMNS} FROM tickets WHERE channel_id = ?",
            (channel_id,),
        ).fetchone()
        if row is None:
            raise ValueError("Este canal não é um ticket registrado.")
        return cls._ticket_from_row(row)

    @staticmethod
    def _add_ticket_event(
        connection: sqlite3.Connection,
        record: TicketRecord,
        event_type: str,
        actor_id: int,
        data: dict[str, str | int | None],
    ) -> None:
        connection.execute(
            """
            INSERT INTO ticket_events (
                event_id, ticket_id, guild_id, event_type, actor_id, data_json
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                uuid.uuid4().hex,
                record.ticket_id,
                record.guild_id,
                event_type,
                actor_id,
                json.dumps(data, ensure_ascii=False),
            ),
        )

    @staticmethod
    def _validate_ticket_limit(limit: int) -> None:
        if not 1 <= limit <= 25:
            raise ValueError("O limite de tickets por usuário deve estar entre 1 e 25.")

    def _save(self, guild_id: int, config: TicketPanelConfig) -> None:
        with self._connect() as connection:
            self._save_config(connection, guild_id, config)

    @staticmethod
    def _save_config(
        connection: sqlite3.Connection,
        guild_id: int,
        config: TicketPanelConfig,
    ) -> None:
        choices_json = json.dumps(
            [asdict(choice) for choice in config.choices],
            ensure_ascii=False,
        )
        connection.execute(
            """
            INSERT INTO guild_ticket_config (
                guild_id, title, description, choices_json, color,
                staff_role_id, ticket_category_id, ratings_channel_id,
                logs_channel_id, archive_category_id, max_open_tickets
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(guild_id) DO UPDATE SET
                title = excluded.title,
                description = excluded.description,
                choices_json = excluded.choices_json,
                color = excluded.color,
                staff_role_id = excluded.staff_role_id,
                ticket_category_id = excluded.ticket_category_id,
                ratings_channel_id = excluded.ratings_channel_id,
                logs_channel_id = excluded.logs_channel_id,
                archive_category_id = excluded.archive_category_id,
                max_open_tickets = excluded.max_open_tickets
            """,
            (
                guild_id,
                config.title,
                config.description,
                choices_json,
                config.color,
                config.staff_role_id,
                config.ticket_category_id,
                config.ratings_channel_id,
                config.logs_channel_id,
                config.archive_category_id,
                config.max_open_tickets,
            ),
        )

    @staticmethod
    def _parse_panel_color(color_hex: str) -> int:
        value = color_hex.strip()
        if value.startswith("#"):
            value = value[1:]
        if len(value) != 6 or any(
            character not in "0123456789abcdefABCDEF"
            for character in value
        ):
            raise ValueError("A cor deve estar no formato hexadecimal #RRGGBB.")
        return int(value, 16)

    @staticmethod
    def _validated_choice(choice: TicketChoice) -> TicketChoice:
        label = choice.label.strip()
        description = choice.description.strip()
        prompt = choice.prompt.strip()
        emoji = choice.emoji.strip() if choice.emoji else None
        if not label or len(label) > 100:
            raise ValueError("O nome da opção deve ter entre 1 e 100 caracteres.")
        if len(description) > 100:
            raise ValueError("A descrição da opção não pode passar de 100 caracteres.")
        if not prompt or len(prompt) > 100:
            raise ValueError("A dica do formulário deve ter entre 1 e 100 caracteres.")
        if emoji and len(emoji) > 100:
            raise ValueError("O emoji não pode passar de 100 caracteres.")
        return TicketChoice(choice.id, label, description, prompt, emoji or None)

    @staticmethod
    def _ensure_unique_label(choices, label: str) -> None:
        if any(choice.label.casefold() == label.casefold() for choice in choices):
            raise ValueError("Já existe uma opção com esse nome.")
