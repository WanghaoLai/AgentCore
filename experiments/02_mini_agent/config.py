"""MiniAgent 配置：环境变量 > 同目录 .env > 默认值。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

DEFAULT_SYSTEM_PROMPT = (
    "你是一个简洁的中文助手。需要精确计算、查询当前时间或读取测试文件时请调用工具；"
    "工具出错时说明原因，不要编造结果。"
)


class ConfigError(ValueError):
    """配置缺失或不合法。"""


@dataclass
class Settings:
    api_key: str
    base_url: str = "https://api.openai.com/v1"
    model: str = "gpt-4o-mini"
    system_prompt: str = DEFAULT_SYSTEM_PROMPT
    max_iterations: int = 8
    temperature: float = 0.7
    timeout: float = 60.0
    stream: bool = True
    file_root: Path = BASE_DIR


def load_settings() -> Settings:
    api_key = (
        os.getenv("MINI_AGENT_API_KEY")
        or os.getenv("OPENAI_API_KEY")
        or os.getenv("DEEPSEEK_API_KEY")
    )
    if not api_key:
        raise ConfigError(
            "缺少 API Key：请在 experiments/02_mini_agent/.env 中设置 MINI_AGENT_API_KEY"
        )

    file_root = Path(os.getenv("MINI_AGENT_FILE_ROOT", str(BASE_DIR))).expanduser()
    if not file_root.is_absolute():
        file_root = BASE_DIR / file_root

    return Settings(
        api_key=api_key.strip(),
        base_url=(os.getenv("MINI_AGENT_BASE_URL") or "https://api.openai.com/v1").rstrip("/"),
        model=os.getenv("MINI_AGENT_MODEL", "gpt-4o-mini"),
        system_prompt=os.getenv("MINI_AGENT_SYSTEM_PROMPT", DEFAULT_SYSTEM_PROMPT),
        max_iterations=int(os.getenv("MINI_AGENT_MAX_ITERATIONS", "8")),
        temperature=float(os.getenv("MINI_AGENT_TEMPERATURE", "0.7")),
        timeout=float(os.getenv("MINI_AGENT_TIMEOUT", "60")),
        stream=os.getenv("MINI_AGENT_STREAM", "true").lower() not in {"0", "false", "no"},
        file_root=file_root,
    )
