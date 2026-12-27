"""Environment-only configuration. No secrets in the repo."""
import os


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "") or default)
    except ValueError:
        return default


class Settings:
    def __init__(self) -> None:
        self.database_url = os.getenv("DATABASE_URL", "sqlite:///./dev.db")
        self.app_env = os.getenv("APP_ENV", "dev")
        self.app_secret = os.getenv("APP_SECRET", "dev-only-change-me")
        self.public_base_url = os.getenv("PUBLIC_BASE_URL", "").rstrip("/")
        # Free SMTP path (Gmail app password, Zoho, Brevo...) - optional.
        self.smtp_host = os.getenv("SMTP_HOST", "")
        self.smtp_port = _int("SMTP_PORT", 587)
        self.smtp_user = os.getenv("SMTP_USER", "")
        self.smtp_pass = os.getenv("SMTP_PASS", "")
        self.smtp_from = os.getenv("SMTP_FROM", "") or self.smtp_user
        self.smtp_from_name = os.getenv("SMTP_FROM_NAME", "Sitewala Bookings")
        self.smtp_starttls = os.getenv("SMTP_STARTTLS", "1") != "0"
        self.cookie_secure = os.getenv("COOKIE_SECURE", "1") != "0"

    @property
    def email_ready(self) -> bool:
        return bool(self.smtp_host and self.smtp_from)

    @property
    def is_postgres(self) -> bool:
        return self.database_url.startswith("postgres")


settings = Settings()
