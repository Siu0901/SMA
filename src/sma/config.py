from pathlib import Path
from typing import Literal

from pydantic import SecretStr, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

from sma.errors import ConfigError


# 일단 걍 이렇게만 하자
Provider = Literal["anthropic", "google"]

DEFAULT_MODELS: dict[Provider, str] = {
    "anthropic": "claude-haiku-5-5",
    "google": "gemini-3.5-flash-lite"
}


class Config(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SMA_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        frozen=True,
    )

    # 사용자가 넣는 값
    discord_token: SecretStr
    llm_api_key: SecretStr
    llm_provider: Provider = "anthropic"
    llm_model: str | None = None

    # 실행 환경
    data_dir: Path = Path("data")
    dev_mode: bool = False  # 맥 개발용

    # 감지
    detect_interval_s: int = 120  # 서버 확인 주기
    disk_percent: int = 90
    memory_percent: int = 90
    restart_loop_count: int = 3
    restart_loop_window_s: int = 300
    slow_factor: float = 3.0  # 평소 시간의 몇 배면 느림인가 - 걍 임의로 정한거
    slow_consecutive: int = 3  # 몇 번 연속이면 사건인가 - 걍 임의로 정한거
    port_timeout_s: float = 10.0
    recovery_confirm_count: int = 2  # 몇 번 연속 정상이면 복구인가
    recovery_watch_hours: int = 24  # 닫힌 뒤 얼마 동안 지켜보는가

    # 진단
    max_steps: int = 15  # 넘으면 원인 불명
    command_timeout_s: float = 20.0
    output_limit_chars: int = 4000
    sandbox_user: str = "sma-ro"  # 리눅스에서 LLM 의 명령을 실행할 읽기 전용 계정

    # 조치
    approval_timeout_s: int = 1800  # 답이 없으면 거절
    action_cooldown_s: int = 600  # 같은 컨테이너 반복 조치 방지

    # 정리
    checkpoint_keep_days: int = 7
    port_samples_keep: int = 300  # 포트 하나당 남기는 표본 수

    @property
    def model(self) -> str:
        return self.llm_model or DEFAULT_MODELS[self.llm_provider]

    @property
    def db_path(self) -> Path:
        return self.data_dir / "sma.db"

    @property
    def checkpoints_path(self) -> Path:
        return self.data_dir / "checkpoints.db"


def load() -> Config:
    """ 설정을 읽음. 빠졌거나 잘못된 값이 있으면 무엇인지 알려 주고 멈춤 """
    try:
        config = Config()
    except ValidationError as e:
        lines = [
            f"  SMA_{'_'.join(map(str, err['loc'])).upper()}: {err['msg']}"
            for err in e.errors()
        ]
        raise ConfigError("설정을 읽지 못했다.\n" + "\n".join(lines)) from None
    config.data_dir.mkdir(parents=True, exist_ok=True)
    return config