from pathlib import Path
from typing import Literal

from pydantic import AnyHttpUrl, BaseModel, Field, field_validator


class Config(BaseModel):
    battlefield_api_base_url: AnyHttpUrl = AnyHttpUrl("https://api.gametools.network")
    battlefield_connect_timeout: float = Field(default=3, gt=0, le=60)
    battlefield_request_timeout: float = Field(default=8, gt=0, le=60)
    battlefield_default_platform: Literal["pc", "ps4", "xboxone"] = "pc"
    battlefield_default_language: str = Field(default="zh-tw", pattern=r"^[a-zA-Z0-9-]{2,35}$")
    battlefield_cache_ttl: float = Field(default=60, ge=0, le=3600)
    battlefield_server_cache_ttl: float = Field(default=10, ge=0, le=300)
    battlefield_status_cache_ttl: float = Field(default=30, ge=0, le=300)
    battlefield_db_path: Path = Path("data/battlefield/bindings.sqlite3")
    battlefield_output_mode: Literal["image", "text"] = "image"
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

    @field_validator("battlefield_api_base_url")
    @classmethod
    def validate_base_url(cls, url: AnyHttpUrl) -> AnyHttpUrl:
        if url.username or url.password or url.query is not None or url.fragment is not None:
            raise ValueError("API 地址不得包含凭据、查询参数或片段")
        return url
