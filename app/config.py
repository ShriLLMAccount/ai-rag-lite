"""Application configuration and secret management for ai-rag-lite."""

from __future__ import annotations

import os
import secrets
import stat
from dataclasses import dataclass, field
from pathlib import Path

APP_NAME = "ai-rag-lite"
APP_VERSION = "0.1.0"

MAX_UPLOAD_BYTES = 1024 * 1024  # 1 MiB
ALLOWED_EXTENSIONS = (".txt", ".md")
DEFAULT_CHUNK_SIZE = 1200
DEFAULT_CHUNK_OVERLAP = 150
MAX_QUESTION_CHARS = 2000
MAX_CONTEXT_CHARS = 4800
DEFAULT_TOP_K = 4
MAX_TOP_K = 4
DEFAULT_MAX_OUTPUT_TOKENS = 512
MAX_ALLOWED_OUTPUT_TOKENS = 2048
MAX_PROVIDER_RESPONSE_BYTES = 2 * 1024 * 1024  # 2 MiB
MAX_INFERENCE_TIMEOUT_SECONDS = 120
DEFAULT_INFERENCE_TIMEOUT_SECONDS = 30
DEFAULT_SESSION_TTL_SECONDS = 8 * 3600  # 8 hours


def default_data_dir() -> Path:
    """Return a private user data directory outside the Git repository."""
    if os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            return Path(local_app_data) / APP_NAME
        return Path.home() / "AppData" / "Local" / APP_NAME
    xdg_data_home = os.environ.get("XDG_DATA_HOME")
    if xdg_data_home:
        return Path(xdg_data_home) / APP_NAME
    return Path.home() / ".local" / "share" / APP_NAME


def _ensure_private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass


def _load_or_create_secret_key(data_dir: Path, explicit_key: str | None) -> str:
    if explicit_key and explicit_key.strip():
        return explicit_key.strip()
    _ensure_private_dir(data_dir)
    key_file = data_dir / "secret_key"
    if key_file.is_file():
        existing = key_file.read_text(encoding="utf-8").strip()
        if len(existing) >= 32:
            return existing
    generated = secrets.token_hex(32)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    mode = 0o600
    fd = os.open(str(key_file), flags, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(generated)
    except Exception:
        raise
    if os.name != "nt":
        try:
            current_mode = stat.S_IMODE(os.stat(key_file).st_mode)
            if current_mode & 0o077:
                os.chmod(key_file, 0o600)
        except OSError:
            pass
    return generated


def _parse_trusted_hosts(raw: str | None) -> tuple[str, ...]:
    if not raw or not raw.strip():
        return ("127.0.0.1", "localhost")
    hosts = tuple(h.strip().lower() for h in raw.split(",") if h.strip())
    return hosts or ("127.0.0.1", "localhost")


def _parse_int(value: str | None, default: int, minimum: int, maximum: int) -> int:
    if value is None or not value.strip():
        return default
    try:
        parsed = int(value.strip())
    except ValueError:
        return default
    return max(minimum, min(maximum, parsed))


def _load_dotenv(env_path: Path) -> None:
    """Load simple KEY=VALUE entries from a .env file without overriding os.environ."""
    if not env_path.is_file():
        return
    try:
        text = env_path.read_text(encoding="utf-8")
    except OSError:
        return
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


@dataclass(frozen=True)
class AppConfig:
    data_dir: Path
    db_path: Path
    secret_key: str
    host: str = "127.0.0.1"
    port: int = 8080
    trusted_hosts: tuple[str, ...] = ("127.0.0.1", "localhost")
    session_ttl_seconds: int = DEFAULT_SESSION_TTL_SECONDS
    cookie_secure: bool = False
    chunk_size: int = DEFAULT_CHUNK_SIZE
    chunk_overlap: int = DEFAULT_CHUNK_OVERLAP
    default_top_k: int = DEFAULT_TOP_K
    max_top_k: int = MAX_TOP_K
    max_upload_bytes: int = MAX_UPLOAD_BYTES
    max_question_chars: int = MAX_QUESTION_CHARS
    max_context_chars: int = MAX_CONTEXT_CHARS
    gemini_api_key: str = field(default="", repr=False)
    gemini_model: str = ""
    inference_timeout_seconds: int = DEFAULT_INFERENCE_TIMEOUT_SECONDS
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS
    max_provider_response_bytes: int = MAX_PROVIDER_RESPONSE_BYTES
    testing: bool = False
    storage_budget_mb: int = 0
    storage_warn_percent: int = 80
    require_db: bool = False

    def get_initial_preferences(self) -> dict[str, str]:
        return {
            "provider": "mock",
            "external_inference_enabled": "0",
            "top_k": str(self.default_top_k),
            "theme": "light",
            "max_output_tokens": str(self.max_output_tokens),
        }


    @classmethod
    def from_env(
        cls,
        *,
        data_dir: Path | str | None = None,
        db_path: Path | str | None = None,
        secret_key: str | None = None,
        load_dotenv: bool = True,
        testing: bool = False,
    ) -> "AppConfig":
        if load_dotenv and not testing:
            repo_env = Path(__file__).resolve().parent.parent / ".env"
            _load_dotenv(repo_env)

        env_data_dir = os.environ.get("AI_RAG_LITE_DATA_DIR", "").strip()
        resolved_data_dir = Path(data_dir) if data_dir is not None else (
            Path(env_data_dir) if env_data_dir else default_data_dir()
        )
        _ensure_private_dir(resolved_data_dir)

        resolved_db_path = (
            Path(db_path) if db_path is not None else resolved_data_dir / "ai_rag_lite.sqlite3"
        )
        resolved_secret = _load_or_create_secret_key(
            resolved_data_dir,
            secret_key if secret_key is not None else os.environ.get("AI_RAG_LITE_SECRET_KEY"),
        )

        host = os.environ.get("AI_RAG_LITE_HOST", "127.0.0.1").strip() or "127.0.0.1"
        raw_port = os.environ.get("AI_RAG_LITE_PORT") or os.environ.get("PORT") or "8080"
        if not raw_port.isdecimal() or len(raw_port) > 5 or not 1 <= int(raw_port) <= 65535:
            raise ValueError("Invalid application port.")
        port = int(raw_port)
        trusted_hosts = _parse_trusted_hosts(os.environ.get("AI_RAG_LITE_TRUSTED_HOSTS"))
        session_ttl = _parse_int(
            os.environ.get("AI_RAG_LITE_SESSION_TTL_SECONDS"),
            DEFAULT_SESSION_TTL_SECONDS,
            300,
            7 * 24 * 3600,
        )
        timeout = _parse_int(
            os.environ.get("AI_RAG_LITE_INFERENCE_TIMEOUT_SECONDS"),
            DEFAULT_INFERENCE_TIMEOUT_SECONDS,
            1,
            MAX_INFERENCE_TIMEOUT_SECONDS,
        )
        max_output_tokens = _parse_int(
            os.environ.get("AI_RAG_LITE_MAX_OUTPUT_TOKENS"),
            DEFAULT_MAX_OUTPUT_TOKENS,
            32,
            MAX_ALLOWED_OUTPUT_TOKENS,
        )
        cookie_secure = os.environ.get("AI_RAG_LITE_COOKIE_SECURE", "").strip().lower() in (
            "1",
            "true",
            "yes",
        )
        gemini_api_key = os.environ.get("GEMINI_API_KEY", "").strip()
        gemini_model = os.environ.get("GEMINI_MODEL", "").strip()

        required = os.environ.get("AI_RAG_LITE_REQUIRE_DB", "0").strip()
        if required not in ("0", "1"):
            raise ValueError("AI_RAG_LITE_REQUIRE_DB must be 0 or 1.")

        return cls(
            data_dir=resolved_data_dir,
            db_path=resolved_db_path,
            secret_key=resolved_secret,
            host=host,
            port=port,
            trusted_hosts=trusted_hosts,
            session_ttl_seconds=session_ttl,
            cookie_secure=cookie_secure,
            gemini_api_key=gemini_api_key,
            gemini_model=gemini_model,
            inference_timeout_seconds=timeout,
            max_output_tokens=max_output_tokens,
            testing=testing,
            storage_budget_mb=_parse_int(os.getenv("AI_RAG_LITE_STORAGE_MB"), 0, 0, 10000000),
            storage_warn_percent=_parse_int(os.getenv("AI_RAG_LITE_WARN_PERCENT"), 80, 1, 100),
            require_db=required == "1",
        )
