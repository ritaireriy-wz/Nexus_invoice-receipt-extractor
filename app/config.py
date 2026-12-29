"""Settings, read from the environment or a .env file."""

import hashlib
import secrets
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import AliasChoices, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

NAIROBI = ZoneInfo("Africa/Nairobi")


# Hosts such as Vercel keep nothing on disk, stop between requests and are open to anyone.
HOSTED_DEFAULTS = {
    "data_dir": Path("/tmp/extractor"),
    "file_store": "database",
    "run_worker": False,
    "secure_cookies": True,
    "allow_signup": False,
    # Vercel refuses requests over 4.5 MB.
    "max_upload_mb": 4,
}


class Settings(BaseSettings):
    # .env.development.local is where `vercel env pull` and v0 write the project's variables.
    model_config = SettingsConfigDict(env_file=(".env", ".env.development.local"), extra="ignore")

    # Vercel sets VERCEL=1. It changes the defaults to those above.
    hosted: bool = Field(False, validation_alias="VERCEL")
    # The password for the sample accounts on a hosted demo.
    demo_password: str = ""
    # Who runs Nexus HK. The account is made once, during a deployment.
    admin_email: str = ""
    admin_password: str = ""

    data_dir: Path = Path("data")
    file_store: Literal["disk", "database"] = "disk"
    # Neon on Vercel sets both; DATABASE_URL is its pooled address.
    database_url: str = Field("", validation_alias=AliasChoices("DATABASE_URL", "POSTGRES_URL"))
    extractor: Literal["local", "claude"] = "local"
    claude_model: str = "claude-opus-5-6"
    # US dollars per million tokens (input, output), used only to record cost per document.
    claude_input_price: Decimal = Decimal("4")
    claude_output_price: Decimal = Decimal("20")
    secret_key: str = ""
    secure_cookies: bool = False
    allow_signup: bool = True
    # When off, run python -m app.worker yourself. A hosted copy reads during the upload instead.
    run_worker: bool = True

    # Emailed reports. They stay off until the account and its password are set.
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 465
    smtp_user: str = ""
    smtp_password: str = ""
    # The address reports come from, when it isn't the account itself.
    mail_from: str = ""
    # Where demo requests are emailed, when it isn't the account itself.
    demo_requests_to: str = ""
    # Vercel sends this with its daily call, so nobody else can set off the emails.
    cron_secret: str = ""
    # The site's own address, for links in emails.
    site_url: str = ""
    vercel_address: str = Field("", validation_alias="VERCEL_PROJECT_PRODUCTION_URL")

    max_upload_mb: int = 20
    max_pages: int = 20
    max_attempts: int = 3
    # Tills round to the nearest shilling, so totals may differ by this much.
    rounding_allowance: Decimal = Decimal("1.00")
    vat_due_day: int = 20
    timings_needed: int = 10

    @model_validator(mode="after")
    def _use_hosted_defaults(self):
        if self.hosted:
            for name, value in HOSTED_DEFAULTS.items():
                if name not in self.model_fields_set:
                    setattr(self, name, value)
        return self

    @property
    def can_email(self) -> bool:
        return bool(self.smtp_user and self.smtp_password)

    @property
    def address(self) -> str:
        if self.site_url or not self.vercel_address:
            return (self.site_url or "http://localhost:8000").rstrip("/")
        return f"https://{self.vercel_address}"

    @property
    def db_url(self) -> str:
        # Hosts give out postgres:// or postgresql:// addresses; SQLAlchemy needs the driver named.
        for prefix in ("postgres://", "postgresql://"):
            if self.database_url.startswith(prefix):
                return "postgresql+psycopg://" + self.database_url.removeprefix(prefix)
        return self.database_url or f"sqlite:///{self.data_dir / 'extractor.db'}"

    def session_key(self) -> str:
        """The configured key, or one generated once and kept beside the data."""
        if self.secret_key:
            return self.secret_key
        if self.hosted:
            # No disk to keep one on, so take it from the database address, which is itself secret.
            return hashlib.sha256(f"session key:{self.database_url}".encode()).hexdigest()
        path = self.data_dir / "secret.key"
        if not path.exists():
            self.data_dir.mkdir(parents=True, exist_ok=True)
            path.write_text(secrets.token_urlsafe(48))
            path.chmod(0o600)
        return path.read_text().strip()


@lru_cache
def get_settings() -> Settings:
    return Settings()
