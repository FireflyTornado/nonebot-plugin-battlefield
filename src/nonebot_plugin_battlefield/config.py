from datetime import UTC, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field, SecretStr, field_validator

BF_MANAGER_HOST = "bfm.umrbotech.com"


def trusted_bf_manager_url(url: AnyHttpUrl) -> AnyHttpUrl:
    if (
        url.scheme != "https"
        or url.host != BF_MANAGER_HOST
        or url.port not in (None, 443)
        or url.username is not None
        or url.password is not None
        or url.query is not None
        or url.fragment is not None
        or url.path not in (None, "/", "/api/v1", "/api/v1/")
    ):
        raise ValueError("bf-manager 地址须使用受信任的 HTTPS API")
    return url


def display_zone(name: str) -> tzinfo:
    if name == "UTC":
        return UTC
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError as exc:
        # Windows may have no IANA database. Current Shanghai time is UTC+8.
        if name == "Asia/Shanghai":
            return timezone(timedelta(hours=8))
        raise ValueError("未知显示时区，请检查 IANA 名称和系统 tzdata") from exc


class Config(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    battlefield_api_base_url: AnyHttpUrl = AnyHttpUrl("https://api.gametools.network")
    battlefield_connect_timeout: float = Field(default=3, gt=0, le=60)
    battlefield_request_timeout: float = Field(default=8, gt=0, le=60)
    battlefield_default_platform: Literal["pc", "ps4", "xboxone"] = "pc"
    battlefield_default_language: str = Field(default="zh-tw", pattern=r"^[a-zA-Z0-9-]{2,35}$")
    battlefield_cache_ttl: float = Field(default=60, ge=0, le=3600)
    battlefield_identity_cache_ttl: float | None = Field(default=None, ge=0, le=86400)
    battlefield_profile_cache_ttl: float | None = Field(default=None, ge=0, le=86400)
    battlefield_server_cache_ttl: float = Field(default=10, ge=0, le=300)
    battlefield_status_cache_ttl: float = Field(default=30, ge=0, le=300)
    battlefield_primary_provider: Literal["bf-manager", "gametools"] = "bf-manager"
    battlefield_bf_manager_enabled: bool = False
    battlefield_bf_manager_api_base_url: AnyHttpUrl = AnyHttpUrl(f"https://{BF_MANAGER_HOST}")
    battlefield_bf_manager_api_key: SecretStr | None = Field(default=None, repr=False, exclude=True)
    battlefield_bf_manager_request_timeout: float = Field(default=10, gt=0, le=60)
    battlefield_bf_manager_cache_ttl: float = Field(default=0, ge=0, le=3600)
    battlefield_bf_manager_identity_cache_ttl: float | None = Field(default=None, ge=0, le=86400)
    battlefield_bf_manager_profile_cache_ttl: float | None = Field(default=None, ge=0, le=86400)
    battlefield_bf_manager_persist_bindings: bool = False
    battlefield_bf_manager_requests_per_minute: int = Field(default=60, ge=1)
    battlefield_bf_manager_requests_per_day: int = Field(default=2000, ge=1)
    battlefield_db_path: Path = Path("data/battlefield/bindings.sqlite3")
    battlefield_output_mode: Literal["image", "text"] = "image"
    battlefield_display_timezone: str = "Asia/Shanghai"

    battlefield_render_workers: int = Field(default=2, ge=1, le=4)
    battlefield_render_waiting: int = Field(default=8, ge=0, le=32)
    battlefield_render_timeout: float = Field(default=12, gt=0, le=60)
    battlefield_image_cache_dir: Path = Path("data/battlefield/image-cache")
    battlefield_image_cache_mib: int = Field(default=128, ge=0, le=1024)
    battlefield_image_assets_dir: Path | None = None
    battlefield_image_font_path: Path | None = None
    battlefield_name_catalog_path: Path | None = None
    battlefield_remote_images: bool = False
    battlefield_asset_workers: int = Field(default=4, ge=1, le=8)
    battlefield_asset_timeout: float = Field(default=3, gt=0, le=15)

    @field_validator("battlefield_display_timezone")
    @classmethod
    def validate_timezone(cls, value: str) -> str:
        display_zone(value)
        return value

    @field_validator("battlefield_api_base_url")
    @classmethod
    def validate_base_url(cls, url: AnyHttpUrl) -> AnyHttpUrl:
        if url.username or url.password or url.query is not None or url.fragment is not None:
            raise ValueError("API 地址不得包含凭据、查询参数或片段")
        return url

    @field_validator("battlefield_bf_manager_api_base_url")
    @classmethod
    def validate_bf_manager_base_url(cls, url: AnyHttpUrl) -> AnyHttpUrl:
        return trusted_bf_manager_url(url)
