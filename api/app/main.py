from fastapi import FastAPI

from app.config import settings

app = FastAPI(title="Telegram Client API", version="0.1.0")


@app.get("/health")
def health() -> dict[str, object]:
    return {
        "status": "ok",
        "credentials_configured": settings.credentials_configured,
        "session_mode": settings.session_mode,
    }
