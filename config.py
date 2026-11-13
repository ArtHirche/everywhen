from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv


load_dotenv(dotenv_path=Path(__file__).with_name(".env"), override=False)


@dataclass(frozen=True)
class Settings:
    token: str
    staff_role_id: Optional[int]
    avaliacoes_channel_id: Optional[int]
    categoria_tickets_id: Optional[int]

    @classmethod
    def from_env(cls) -> "Settings":
        def read_int(name: str) -> Optional[int]:
            value = os.getenv(name, "").strip()
            if not value or value.lower() in {"none", "null", "0"}:
                return None
            try:
                return int(value)
            except ValueError as exc:
                raise ValueError(f"A variável {name} deve ser um inteiro válido.") from exc

        return cls(
            token=os.getenv("DISCORD_TOKEN", "").strip()
            or os.getenv("TOKEN", "").strip(),
            staff_role_id=read_int("STAFF_ROLE_ID"),
            avaliacoes_channel_id=read_int("AVALIACOES_CHANNEL_ID"),
            categoria_tickets_id=read_int("CATEGORIA_TICKETS_ID"),
        )


settings = Settings.from_env()


def validate_settings(config: Settings = settings) -> None:
    if not config.token:
        raise ValueError(
            "Token não definido. Informe DISCORD_TOKEN (ou TOKEN) no ambiente ou no arquivo .env."
        )
