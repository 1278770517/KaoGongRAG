"""从环境变量和 .env 读取检索服务配置。"""

from pathlib import Path
from urllib.parse import urlsplit

from pydantic import AnyHttpUrl, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class CorsSettings(BaseSettings):
    """单独读取跨域配置，构建中间件无需加载数据库或模型密钥。"""

    model_config = SettingsConfigDict(
        env_file=".env", extra="ignore", env_prefix="CORS_"
    )
    origins: list[str] = Field(
        default_factory=lambda: [
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "http://localhost:5174",
            "http://127.0.0.1:5174",
            "http://localhost:3000",
            "http://127.0.0.1:3000",
        ]
    )


class Settings(BaseSettings):
    """从环境变量和 .env 加载服务配置，SecretStr 避免意外显示密钥。"""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_db: str = "postgres"
    postgres_user: str = "postgres"
    postgres_password: SecretStr
    embedding_api_key: SecretStr | None = None
    embedding_base_url: str | None = None
    ocr_api_key: SecretStr | None = None
    ocr_base_url: str = (
        "https://ws-nzz9m16u7c5um2ek.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
    )
    embedding_model: str = "text-embedding-v4"
    embedding_dim: int = 1024
    rerank_enabled: bool = False
    rerank_model: str = "qwen3-rerank"
    rerank_timeout: float = Field(default=3, gt=0)
    rerank_api_url: AnyHttpUrl | None = None
    rerank_api_key: SecretStr | None = None
    request_timeout: float = Field(default=30, gt=0)
    concurrency: int = Field(default=8, ge=1, le=64)
    milvus_uri: str = "http://127.0.0.1:19532"
    milvus_collection: str = "kaogong_service_v1"
    milvus_xingce_collection: str = "kaogong_xingce_v1"
    milvus_gk_shadow_collection: str = "kaogong_gk_shadow_v1"
    asset_root: Path = Path("output/rag_assets")
    local_review: bool = False

    @model_validator(mode="after")
    def fallback(self):
        """缺少 embedding 专用凭据时复用 OCR 配置；密钥缺失立即报错。"""
        self.embedding_api_key = self.embedding_api_key or self.ocr_api_key
        self.embedding_base_url = self.embedding_base_url or self.ocr_base_url
        if not self.embedding_api_key:
            raise ValueError("EMBEDDING_API_KEY or OCR_API_KEY required")
        if (
            len(
                {
                    self.milvus_collection,
                    self.milvus_xingce_collection,
                    self.milvus_gk_shadow_collection,
                }
            )
            != 3
        ):
            raise ValueError("Milvus collection names must be distinct")
        if self.rerank_enabled:
            if self.rerank_api_url is None:
                base = urlsplit(self.embedding_base_url)
                host = base.hostname or ""
                if base.scheme != "https" or not host.endswith(".aliyuncs.com"):
                    raise ValueError(
                        "RERANK_API_URL required for this embedding endpoint"
                    )
                self.rerank_api_url = AnyHttpUrl(
                    f"https://{host}/api/v1/services/rerank/text-rerank/text-rerank"
                )
                self.rerank_api_key = self.rerank_api_key or self.embedding_api_key
            elif not self.rerank_api_key:
                raise ValueError("RERANK_API_KEY required with RERANK_API_URL")
        return self

    @property
    def conninfo(self):
        """通过驱动安全构造连接串，避免密码中特殊字符破坏连接参数。"""
        from psycopg.conninfo import make_conninfo

        return make_conninfo(
            host=self.postgres_host,
            port=self.postgres_port,
            dbname=self.postgres_db,
            user=self.postgres_user,
            password=self.postgres_password.get_secret_value(),
            connect_timeout=10,
        )
