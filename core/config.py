from typing import Optional, List
from pydantic import EmailStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # pydantic v2 settings configuration
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    TITLE: Optional[str] = "山竹记账接口"

    DESC: Optional[str] = """
    - 山竹记账接口，基于饥人谷山竹记账项目
    - 实现： FastAPI ....
    """

    # 邮件发送相关
    MAIL_FROM: EmailStr
    MAIL_PASSWORD: str = ""

    # JWT
    # token相关
    ALGORITHM: str = "HS256"  # 加密算法
    SECRET_KEY: str = "1234567890abcdef"  # 加密密钥，生产环境请使用更复杂的密钥

    ORIGINS: List[str] = [
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost",
        "http://localhost:8000",
        "http://127.0.0.1:8000",
        "http://mangosteen.lichen404.top",
    ]



settings = Settings()
