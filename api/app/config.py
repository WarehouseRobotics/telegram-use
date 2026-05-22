import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    app_id: int | None
    api_hash: str | None
    session_string: str | None
    session_name: str
    data_dir: str

    @property
    def session_path(self) -> str:
        return os.path.join(self.data_dir, self.session_name)

    @property
    def credentials_configured(self) -> bool:
        return bool(self.app_id and self.api_hash)

    @property
    def session_mode(self) -> str:
        return "string" if self.session_string else "file"


def load_settings() -> Settings:
    app_id = os.getenv("TELEGRAM_APP_ID")
    return Settings(
        app_id=int(app_id) if app_id else None,
        api_hash=os.getenv("TELEGRAM_API_HASH") or None,
        session_string=os.getenv("TELEGRAM_SESSION") or None,
        session_name=os.getenv("TELEGRAM_SESSION_NAME", "telegram"),
        data_dir=os.getenv("DATA_DIR", "/data"),
    )


settings = load_settings()
