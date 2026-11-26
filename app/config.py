from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://buildcheck:buildcheck@localhost:5432/buildcheck"

    jwt_secret: str = "dev-only-change-me"
    jwt_algorithm: str = "HS256"
    access_token_ttl_minutes: int = 15
    refresh_token_ttl_days: int = 30

    admin_email: str = "admin@buildcheck.local"
    admin_password: str = "admin12345"

    # Comma-separated list of allowed origins.
    cors_origins: str = "https://localhost,http://localhost:5173,app://buildcheck"

    seed_on_start: bool = True

    # Parsers
    # Empty = the default of the HTTP client / the bundled Chromium.
    parser_user_agent: str = ""
    parser_respect_robots: bool = True
    parser_delay_seconds: float = 3.0
    parser_timeout_seconds: float = 20.0
    # Upper bound of pages one store run may request.
    parser_max_pages_per_run: int = 100
    parser_use_browser: bool = True
    parser_schedule_hour: int = 4
    parser_schedule_minute: int = 0
    parser_timezone: str = "Europe/Moscow"

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
