"""Application settings, loaded from environment variables (12-factor style)."""

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_DEFAULT_JWT_SECRET = "change-me-in-production-please-32b"  # noqa: S105  (refused in production)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="HELPDECK_", extra="ignore")

    environment: Literal["development", "test", "production"] = "development"
    app_name: str = "Helpdeck"
    public_url: str = "http://localhost:8000"
    frontend_url: str = "http://localhost:5173"
    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:5173"])

    # Runtime connections use a role WITHOUT bypassrls so PostgreSQL enforces tenant isolation.
    database_url: str = "postgresql+asyncpg://helpdeck_app:helpdeck_app@localhost:5432/helpdeck"
    # Migrations run as the schema owner.
    migration_database_url: str = "postgresql+asyncpg://helpdeck:helpdeck@localhost:5432/helpdeck"
    redis_url: str = "redis://localhost:6379/0"

    jwt_secret: SecretStr = SecretStr(_DEFAULT_JWT_SECRET)
    jwt_algorithm: str = "HS256"
    access_token_minutes: int = 15
    refresh_token_days: int = 14

    github_client_id: str = ""
    github_client_secret: SecretStr = SecretStr("")

    stripe_secret_key: SecretStr = SecretStr("")
    stripe_webhook_secret: SecretStr = SecretStr("")
    stripe_price_pro: str = ""
    stripe_price_business: str = ""

    smtp_host: str = "localhost"
    smtp_port: int = 1025
    mail_from: str = "Helpdeck <no-reply@helpdeck.local>"

    # Deployment profile. "celery" runs jobs on a worker; "inline" runs them in the API process
    # right after the transaction commits (for serverless hosts such as Vercel).
    job_mode: Literal["celery", "inline"] = "celery"
    rate_limit_backend: Literal["redis", "postgres"] = "redis"
    email_backend: Literal["smtp", "log"] = "smtp"
    # Behind a transaction-mode pooler (Supabase Supavisor, PgBouncer) prepared statements
    # must not be cached per connection.
    db_transaction_pooler: bool = False
    # Public demo: plans can be switched without payment and invitation links are returned.
    demo_mode: bool = False
    cron_secret: SecretStr = SecretStr("")
    # Bearer token for /metrics. In production the endpoint is hidden unless this is set.
    metrics_token: SecretStr = SecretStr("")
    # Header carrying the real client IP, set by a trusted proxy that overwrites it
    # (e.g. "x-real-ip" on Vercel). Empty means the TCP peer address.
    client_ip_header: str = ""

    rate_limit_per_minute: int = 120
    login_rate_limit_per_minute: int = 10

    @model_validator(mode="after")
    def _refuse_unsafe_production_config(self) -> "Settings":
        if self.environment != "production":
            return self
        problems = []
        jwt_secret = self.jwt_secret.get_secret_value()
        if jwt_secret == _DEFAULT_JWT_SECRET or len(jwt_secret) < 32:
            problems.append("HELPDECK_JWT_SECRET must be a random value of at least 32 characters")
        if ":helpdeck_app@" in self.database_url or "@localhost" in self.database_url:
            problems.append("HELPDECK_DATABASE_URL still uses the local development credentials")
        for name in ("cron_secret", "metrics_token"):
            value = getattr(self, name).get_secret_value()
            if value and len(value) < 32:
                problems.append(f"HELPDECK_{name.upper()} must be at least 32 characters")
        if any(origin == "*" for origin in self.cors_origins):
            problems.append("HELPDECK_CORS_ORIGINS must list explicit origins")
        if problems:
            raise ValueError("; ".join(problems))
        return self

    @property
    def is_production(self) -> bool:
        return self.environment == "production"

    @property
    def stripe_enabled(self) -> bool:
        return bool(self.stripe_secret_key.get_secret_value())

    @property
    def github_enabled(self) -> bool:
        return bool(self.github_client_id and self.github_client_secret.get_secret_value())


@lru_cache
def get_settings() -> Settings:
    return Settings()
