from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterator


MAX_TICKET_CHOICES = 25
DEFAULT_PANEL_COLOR = 0x5865F2
DEFAULT_PANEL_TITLE = "🎧 Central de Suporte e Atendimento"
DEFAULT_PANEL_DESCRIPTION = (
    "Precisa de ajuda ou quer falar com a nossa equipe?\n"
    "Selecione uma das opções no menu abaixo para abrir um **ticket privado**:\n\n"
    "🚨 **Denúncia:** Reporte comportamentos inadequados com sigilo.\n"
    "🛠️ **Outro Motivo / Suporte:** Tire dúvidas ou solicite auxílio geral."
)
DEFAULT_NEW_TICKET_PROMPT = "Descreva os detalhes do seu ticket..."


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
                    color INTEGER NOT NULL DEFAULT {DEFAULT_PANEL_COLOR}
                )
                """
            )
            columns = {
                row[1]
                for row in connection.execute(
                    "PRAGMA table_info(guild_ticket_config)"
                )
            }
            if "color" not in columns:
                connection.execute(
                    "ALTER TABLE guild_ticket_config "
                    f"ADD COLUMN color INTEGER NOT NULL DEFAULT {DEFAULT_PANEL_COLOR}"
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
                "SELECT title, description, choices_json, color "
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
        )

    def update_panel_text(
        self,
        guild_id: int,
        title: str,
        description: str,
        color_hex: str | None = None,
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
        updated = TicketPanelConfig(title, description, config.choices, color)
        self._save(guild_id, updated)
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
        updated = TicketPanelConfig(
            config.title,
            config.description,
            (*config.choices, choice),
            config.color,
        )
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
        updated = TicketPanelConfig(
            config.title,
            config.description,
            tuple(choice if item.id == choice_id else item for item in config.choices),
            config.color,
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

        updated = TicketPanelConfig(
            config.title,
            config.description,
            choices,
            config.color,
        )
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
                guild_id, title, description, choices_json, color
            )
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(guild_id) DO UPDATE SET
                title = excluded.title,
                description = excluded.description,
                choices_json = excluded.choices_json,
                color = excluded.color
            """,
            (
                guild_id,
                config.title,
                config.description,
                choices_json,
                config.color,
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
