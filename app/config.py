"""App configuration.

Precedence: environment variables win; anything not set in the
environment can be managed from the settings UI (stored in AppSetting).
`locked_keys()` tells the UI which fields to render read-only.
"""

from __future__ import annotations

import os

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="DALEEL_", env_file=".env", extra="ignore")

    # Required in any real deployment; the default keeps dev/tests friction-free
    # but startup logs a loud warning if it's unchanged (see main.py).
    secret_key: str = "change-me-daleel-dev-key"

    database_url: str = "sqlite+aiosqlite:////config/daleel.db"
    host: str = "0.0.0.0"
    port: int = 8080
    session_max_age: int = 60 * 60 * 24 * 7  # 7 days
    # Set true when serving Daleel over HTTPS (e.g. behind NPM with a cert)
    cookie_secure: bool = False

    def locked_keys(self) -> set[str]:
        """Setting keys pinned by the environment (shown read-only in UI)."""
        prefix = self.model_config["env_prefix"]
        return {
            k[len(prefix):].lower()
            for k in os.environ
            if k.startswith(prefix)
        }


settings = Settings()
