"""Settings, read from the environment or a .env file."""

import secrets
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic_settings import BaseSettings, SettingsConfigDict

NAIROBI = ZoneInfo("Africa/Nairobi")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    data_dir: Path = Path("data")
    database_url: str = ""
    extractor: Literal["local", "claude"] = "local"
    claude_model: str = "claude-opus-5-6"
    # US dollars per million tokens (input, output), used only to record cost per document.
    claude_input_price: Decimal = Decimal("4")
    claude_output_price: Decimal = Decimal("20")
    secret_key: str = ""
    secure_cookies: bool = False
    allow_signup: bool = True
    run_worker: bool = True

    max_upload_mb: int = 20
    max_pages: int = 20
    max_attempts: int = 3
    # Tills round to the nearest shilling, so totals may differ by this much.
    rounding_allowance: Decimal = Decimal("1.00")
    vat_due_day: int = 20
    timings_needed: int = 10

    @property
    def db_url(self) -> str:
        return self.database_url or f"sqlite:///{self.data_dir / 'extractor.db'}"

    def session_key(self) -> str:
        """The configured key, or one generated once and kept beside the data."""
        if self.secret_key:
            return self.secret_key
        path = self.data_dir / "secret.key"
        if not path.exists():
            self.data_dir.mkdir(parents=True, exist_ok=True)
            path.write_text(secrets.token_urlsafe(48))
            path.chmod(0o600)
        return path.read_text().strip()


@lru_cache
def get_settings() -> Settings:
    return Settings()
