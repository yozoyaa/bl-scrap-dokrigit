"""Centralized configuration loading and validation using pydantic-settings."""

import json
from pathlib import Path
from typing import Annotated, Any, Literal, Optional
from urllib.parse import parse_qsl, urlparse

from pydantic import AliasChoices, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from core.exceptions import UnauthorizedHostError
from models.document import DiscoveryMode


def _parse_csv_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return []
        if stripped.startswith("["):
            parsed = json.loads(stripped)
            return [str(item).strip() for item in parsed if str(item).strip()]
        return [item.strip() for item in stripped.split(",") if item.strip()]
    if isinstance(value, (list, tuple, set)):
        return [str(item).strip() for item in value if str(item).strip()]
    raise ValueError(f"Unsupported list value: {value!r}")


def _parse_query_params(value: Any) -> dict[str, str]:
    if value is None:
        return {}
    if isinstance(value, dict):
        return {str(k).strip(): str(v).strip() for k, v in value.items() if str(k).strip()}
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return {}
        if stripped.startswith("{"):
            parsed = json.loads(stripped)
            if not isinstance(parsed, dict):
                raise ValueError("URL_QUERY_PARAMS JSON value must be an object")
            return {str(k).strip(): str(v).strip() for k, v in parsed.items() if str(k).strip()}
        return {k: v for k, v in parse_qsl(stripped, keep_blank_values=True) if k}
    raise ValueError(f"Unsupported URL_QUERY_PARAMS value: {value!r}")


class AppConfig(BaseSettings):
    """Application settings loaded from environment variables and .env with CLI overrides."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_mode: str = "MOCK"
    base_url: str = "http://127.0.0.1:8000/dokrigit"
    manifest_url: Optional[str] = "http://127.0.0.1:8000/manifest"
    allowed_hosts: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["127.0.0.1", "localhost"]
    )

    document_url_template: str = "{base_url}/{nim}/{document}-{nim}.{extension}"
    url_query_params: Annotated[dict[str, str], NoDecode] = Field(default_factory=dict)
    document_types: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["AKTALAHIR", "KK", "KTP"]
    )
    supported_extensions: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: [
            "jpg",
            "jpeg",
            "png",
            "webp",
            "gif",
            "bmp",
            "tiff",
            "tif",
        ]
    )

    allowed_degree_levels: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["S1"]
    )
    reg_start: Optional[int] = None
    reg_end: Optional[int] = None
    max_consecutive_empty: int = Field(default=0, ge=0)
    discovery_mode: DiscoveryMode = DiscoveryMode.AUTO
    ignore_content_hashes: Annotated[list[str], NoDecode] = Field(default_factory=list)

    data_dir: Path = Path("data")
    download_dir: Path = Path("downloads")
    log_dir: Path = Path("logs")

    request_timeout: float = Field(default=15.0, gt=0)
    max_retries: int = Field(default=3, ge=0, le=10)
    retry_delay: float = Field(default=1.0, ge=0)
    max_workers: int = Field(default=3, ge=1, le=128)
    request_delay_ms: int = Field(default=0, ge=0)
    max_file_size_mb: float = Field(default=25.0, gt=0)
    verify_ssl: bool = True
    overwrite_existing: bool = False
    check_only: bool = False
    http_engine: Literal["async", "sync"] = "async"
    fast_head: bool = False

    # Optional runtime/CLI overrides (also configurable in .env via SCAN_MODE and YEARS)
    scan_mode_override: Optional[Literal["allowlist", "range"]] = Field(
        default=None,
        validation_alias=AliasChoices("SCAN_MODE", "SCAN_MODE_OVERRIDE", "scan_mode_override"),
    )
    filter_years: Annotated[list[str], NoDecode] = Field(
        default_factory=list,
        validation_alias=AliasChoices("YEARS", "FILTER_YEARS", "filter_years"),
    )
    filter_faculties: Annotated[list[str], NoDecode] = Field(default_factory=list)
    filter_programs: Annotated[list[str], NoDecode] = Field(default_factory=list)

    @field_validator("scan_mode_override", mode="before")
    @classmethod
    def _clean_scan_mode_override(cls, value: Any) -> Optional[str]:
        if value is None:
            return None
        cleaned = str(value).strip().lower()
        return cleaned or None

    @field_validator("base_url")
    @classmethod
    def _clean_base_url(cls, value: str) -> str:
        cleaned = value.strip().rstrip("/")
        if not cleaned:
            raise ValueError("BASE_URL cannot be empty")
        return cleaned

    @field_validator("manifest_url", mode="before")
    @classmethod
    def _clean_manifest_url(cls, value: Any) -> Optional[str]:
        if value is None:
            return None
        cleaned = str(value).strip().rstrip("/")
        return cleaned or None

    @field_validator("reg_start", "reg_end", mode="before")
    @classmethod
    def _clean_optional_int(cls, value: Any) -> Optional[int]:
        if value is None:
            return None
        if isinstance(value, str) and not value.strip():
            return None
        parsed = int(value)
        if parsed < 1 or parsed > 9999:
            raise ValueError(f"Registration bound must be between 1 and 9999, got {parsed}")
        return parsed

    @field_validator(
        "allowed_hosts",
        "document_types",
        "supported_extensions",
        "allowed_degree_levels",
        "ignore_content_hashes",
        "filter_years",
        "filter_faculties",
        "filter_programs",
        mode="before",
    )
    @classmethod
    def _validate_csv_lists(cls, value: Any) -> list[str]:
        return _parse_csv_list(value)

    @field_validator("document_types")
    @classmethod
    def _normalize_doc_types(cls, values: list[str]) -> list[str]:
        cleaned = [v.upper() for v in values if v]
        if not cleaned:
            raise ValueError("DOCUMENT_TYPES cannot be empty")
        return cleaned

    @field_validator("supported_extensions")
    @classmethod
    def _normalize_extensions(cls, values: list[str]) -> list[str]:
        cleaned = [v.lower().lstrip(".") for v in values if v.strip(".")]
        if not cleaned:
            raise ValueError("SUPPORTED_EXTENSIONS cannot be empty")
        return cleaned

    @field_validator("allowed_degree_levels")
    @classmethod
    def _normalize_degrees(cls, values: list[str]) -> list[str]:
        cleaned = [v.upper() for v in values if v]
        if not cleaned:
            raise ValueError("ALLOWED_DEGREE_LEVELS cannot be empty")
        return cleaned

    @field_validator("allowed_hosts")
    @classmethod
    def _normalize_hosts(cls, values: list[str]) -> list[str]:
        return [v.lower() for v in values if v]

    @field_validator("ignore_content_hashes")
    @classmethod
    def _normalize_hashes(cls, values: list[str]) -> list[str]:
        return [v.lower() for v in values if v]

    @field_validator("url_query_params", mode="before")
    @classmethod
    def _validate_query_params(cls, value: Any) -> dict[str, str]:
        return _parse_query_params(value)

    @model_validator(mode="after")
    def _validate_cross_fields(self) -> "AppConfig":
        if self.reg_start is not None and self.reg_end is not None:
            if self.reg_start > self.reg_end:
                raise ValueError(
                    f"REG_START ({self.reg_start}) cannot exceed REG_END ({self.reg_end})"
                )

        base_host = urlparse(self.base_url).hostname
        if self.manifest_url:
            manifest_host = urlparse(self.manifest_url).hostname
            if (
                base_host
                and manifest_host
                and base_host.lower() != manifest_host.lower()
                and (
                    self.discovery_mode == DiscoveryMode.EXTENSION_FALLBACK
                    or manifest_host.lower() in {"127.0.0.1", "localhost"}
                )
            ):
                self.manifest_url = None

        self.validate_endpoint_hosts()
        return self

    @staticmethod
    def _host_is_allowed(hostname: str, allowed: set[str]) -> bool:
        if "*" in allowed or hostname in allowed:
            return True
        for pattern in allowed:
            if pattern.startswith("*.") and len(pattern) > 2:
                suffix = pattern[2:]
                if hostname == suffix or hostname.endswith("." + suffix):
                    return True
        return False

    def validate_endpoint_hosts(self) -> None:
        """Verify BASE_URL and MANIFEST_URL hosts are permitted by ALLOWED_HOSTS."""
        allowed = set(self.allowed_hosts)
        if not allowed:
            raise UnauthorizedHostError("ALLOWED_HOSTS cannot be empty")

        for label, raw_url in (("BASE_URL", self.base_url), ("MANIFEST_URL", self.manifest_url)):
            if not raw_url:
                continue
            parsed = urlparse(raw_url)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname:
                raise UnauthorizedHostError(f"{label} must be a valid HTTP(S) URL: {raw_url!r}")
            hostname = parsed.hostname.lower()
            if not self._host_is_allowed(hostname, allowed):
                raise UnauthorizedHostError(
                    f"{label} host '{hostname}' is not in ALLOWED_HOSTS ({sorted(allowed)})."
                )


def load_config(**overrides: Any) -> AppConfig:
    """Load AppConfig from .env/environment, applying non-None overrides."""
    clean_overrides = {k: v for k, v in overrides.items() if v is not None}
    if "base_url" in clean_overrides and "manifest_url" not in clean_overrides:
        base_host = (urlparse(str(clean_overrides["base_url"])).hostname or "").lower()
        if base_host not in {"127.0.0.1", "localhost"}:
            clean_overrides["manifest_url"] = None
    return AppConfig(**clean_overrides)
