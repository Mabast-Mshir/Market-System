from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class OwnerDatabaseUrlMissing(RuntimeError):
    """A command that needs the owner role ran where its URL is not configured."""

    def __init__(self) -> None:
        super().__init__(
            "SUPERMARKET_OWNER_DATABASE_URL is not set: this command needs the database "
            "owner role. Run it in the worker or migrate service (docker compose run --rm "
            "worker supermarket ...), not in the api service."
        )


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SUPERMARKET_")

    database_url: str  # runtime role, sm_app
    # Migrations and maintenance (sm_owner). Optional: the api service runs without it, so
    # a compromised API process holds no owner credentials (I3). Read it via owner_url.
    owner_database_url: str | None = None
    session_idle_minutes: int = 60
    session_absolute_hours: int = 12
    login_max_failures: int = 5
    login_lockout_minutes: int = 15
    cookie_secure: bool = True
    max_upload_mb: int = 50
    backup_dir: Path = Path("/backups")
    wal_archive_dir: Path = Path("/wal-archive")
    backup_recipient: str | None = None  # age X25519 public key
    backup_identity_file: Path | None = None
    offsite_target: str | None = None  # file:///... or s3://bucket/prefix
    s3_endpoint_url: str | None = None
    backup_keep_daily: int = 14
    backup_keep_weekly: int = 4
    wal_segment_size: int = 16 * 1024 * 1024  # bytes; PostgreSQL's default
    pg_bin_dir: Path | None = None
    # The disk_space job fails (banner warning) below either threshold.
    disk_low_free_gib: float = 5
    disk_low_free_percent: float = 10
    # Outgoing mail, used by the worker only. Read from SM_SMTP_* (no SUPERMARKET_ prefix).
    # The password comes from the environment only, never a flag, and is never logged.
    smtp_host: str | None = Field(None, validation_alias="SM_SMTP_HOST")
    smtp_port: int = Field(587, validation_alias="SM_SMTP_PORT")
    smtp_user: str | None = Field(None, validation_alias="SM_SMTP_USER")
    smtp_password: SecretStr | None = Field(None, validation_alias="SM_SMTP_PASSWORD")
    smtp_from: str | None = Field(None, validation_alias="SM_SMTP_FROM")
    smtp_starttls: bool = Field(True, validation_alias="SM_SMTP_STARTTLS")

    @property
    def owner_url(self) -> str:
        """The owner URL, or OwnerDatabaseUrlMissing with a message saying where to run."""
        if not self.owner_database_url:
            raise OwnerDatabaseUrlMissing()
        return self.owner_database_url
