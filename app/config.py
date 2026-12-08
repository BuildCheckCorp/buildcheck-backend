from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

PLACEHOLDERS = {"change-me", "changeme", "admin12345", "password", "secret", ""}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # "production" makes the application refuse to start with development secrets.
    environment: Literal["development", "production"] = "development"

    database_url: str = "postgresql+psycopg://buildcheck:buildcheck@localhost:5432/buildcheck"

    jwt_secret: str = "dev-only-change-me"
    jwt_algorithm: str = "HS256"
    access_token_ttl_minutes: int = 15
    refresh_token_ttl_days: int = 30

    # Must be a deliverable-looking address: reserved domains such as .local are
    # rejected by e-mail validation and the administrator could not log in.
    admin_email: str = "admin@buildcheck.example.com"
    # Login / registration / refresh attempts allowed per client address per minute (0 = off).
    auth_rate_limit_per_minute: int = 20
    admin_password: str = "admin12345"

    # Comma-separated list of allowed origins.
    cors_origins: str = "https://localhost,http://localhost:5173,app://buildcheck"

    seed_on_start: bool = True

    # Parsers
    # Empty = the default of the HTTP client / of Obscura.
    parser_user_agent: str = ""
    # Off by default (the owner's decision): the parsers search per catalogue part, and store
    # robots.txt files close search pages (Regard: "Disallow: *?search=*"). Set
    # PARSER_RESPECT_ROBOTS=true to obey robots.txt again.
    parser_respect_robots: bool = False
    parser_delay_seconds: float = 3.0
    parser_timeout_seconds: float = 20.0
    # Upper bound of pages one store run may request; 0 (the default) = no limit, every
    # night's run searches the whole catalogue. A positive value caps the run, and the
    # next run continues with the parts searched longest ago.
    parser_max_pages_per_run: int = 0
    # Render JS-driven stores (DNS, Citilink) in a browser; off = plain HTTP only.
    # Regard always uses plain HTTP: its pages carry the product data server-side.
    parser_use_browser: bool = True
    # The browser is Obscura: the parser starts it for each run (PARSER_OBSCURA_PATH: name in
    # PATH or a file; the Docker image ships it) and stops it afterwards. PARSER_CDP_URL set:
    # connect to that already running Obscura instead.
    parser_cdp_url: str = ""
    parser_obscura_path: str = "obscura"
    parser_schedule_hour: int = 4
    parser_schedule_minute: int = 0
    parser_timezone: str = "Europe/Moscow"
    # Unexpected store responses (429, captcha, anti-bot page, HTTP error, unparsable page)
    # are saved here as HTML for the admin panel (parsers/snapshots.py); empty = off.
    # The parser worker writes, the backend reads: both need the same directory.
    parser_snapshot_dir: str = ""
    # Catalogue import from DNS requested in the admin panel: listing pages per DNS section.
    catalog_import_pages: int = 3

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    def insecure_defaults(self) -> list[str]:
        """Names of secrets that still have a development / placeholder value."""
        problems = []
        secret = self.jwt_secret
        if secret.startswith("dev-only") or secret in PLACEHOLDERS or len(secret) < 32:
            problems.append("JWT_SECRET")
        if self.admin_password in PLACEHOLDERS or len(self.admin_password) < 10:
            problems.append("ADMIN_PASSWORD")
        return problems

    def assert_production_ready(self) -> None:
        """In production refuse to start with development secrets (forgeable admin tokens)."""
        problems = self.insecure_defaults()
        if self.environment == "production" and problems:
            raise RuntimeError(
                "ENVIRONMENT=production but these settings still have development values: "
                + ", ".join(problems)
            )


@lru_cache
def get_settings() -> Settings:
    return Settings()
