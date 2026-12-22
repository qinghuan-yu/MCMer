"""
运行时配置管理 - 支持前端动态修改 API Keys 等配置
"""
import os
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Optional

from app.utils.log_util import logger


class ConfigManager:
    """运行时配置管理器 - 存储 API Keys 到本地 JSON 文件"""

    BASE_DIR = Path(__file__).resolve().parent.parent.parent
    CONFIG_FILE = BASE_DIR / ".local" / "runtime_config.json"
    LEGACY_CONFIG_FILE = BASE_DIR / "project" / "runtime_config.json"

    def __init__(self):
        self._config: dict = {}
        self._original_env: dict[str, str | None] = {}
        self._load()

    def _load(self) -> None:
        """从文件加载配置"""
        try:
            self._migrate_legacy_config()
            if self.CONFIG_FILE.exists():
                with open(self.CONFIG_FILE, "r", encoding="utf-8") as f:
                    self._config = json.load(f)
                logger.info(f"已加载运行时配置: {len(self._config)} 项")
                self._apply_to_env()
        except Exception as e:
            logger.warning(f"加载运行时配置失败: {e}")
            self._config = {}

    def _save(self, updated: dict) -> None:
        """完整写入后再替换文件。失败时保留旧文件和当前运行配置。"""
        self.CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile("w", dir=self.CONFIG_FILE.parent, encoding="utf-8", delete=False) as stream:
            staged = Path(stream.name)
        try:
            staged.write_text(json.dumps(updated, ensure_ascii=False, indent=2), encoding="utf-8")
            staged.replace(self.CONFIG_FILE)
        finally:
            staged.unlink(missing_ok=True)

    def _migrate_legacy_config(self) -> None:
        """兼容旧位置的本地运行时配置。"""
        if self.CONFIG_FILE.exists() or not self.LEGACY_CONFIG_FILE.exists():
            return

        try:
            self.CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
            self.LEGACY_CONFIG_FILE.replace(self.CONFIG_FILE)
            logger.info("已迁移运行时配置到本地目录: %s", self.CONFIG_FILE)
        except Exception as e:
            logger.warning(f"迁移旧运行时配置失败: {e}")

    def get_all_keys(self) -> dict:
        """获取所有 API Key 配置（脱敏显示）"""
        masked = {}
        for k, v in self._config.items():
            if k == "guidance_connection":
                continue
            if self._should_mask(k, v):
                val = str(v)
                if len(val) > 8:
                    masked[k] = val[:4] + "****" + val[-4:]
                else:
                    masked[k] = "****"
            else:
                masked[k] = v or ""
        return masked

    @staticmethod
    def _should_mask(key: str, value: object) -> bool:
        """仅对敏感凭据脱敏，保留模型名与 base_url 原文。"""
        if not value:
            return False
        upper_key = key.upper()
        sensitive_tokens = ("API_KEY", "TOKEN", "SECRET", "PASSWORD")
        return any(token in upper_key for token in sensitive_tokens)

    def update_keys(self, keys: dict) -> None:
        """更新 API Keys"""
        valid_prefixes = (
            "OPENAI_", "ANTHROPIC_", "DEEPSEEK_", "MIMO_", "E2B_",
            "DEFAULT_MODEL", "COORDINATOR_MODEL", "MODELER_MODEL",
            "CODER_MODEL", "WRITER_MODEL", "OPENAI_BASE_URL", "LLM_PROXY_URL",
        )
        updated = self._config.copy()
        for k, v in keys.items():
            if any(k.startswith(p) for p in valid_prefixes) or k in valid_prefixes:
                if v and v.strip():
                    updated[k] = v.strip()
                else:
                    updated.pop(k, None)

        self._save(updated)
        self._config = updated
        self._apply_to_env()
        logger.info(f"已更新 {len(keys)} 项运行时配置")

    def _apply_to_env(self) -> None:
        """服务商 SDK 可读取凭据。模型覆盖只在解析时生效，保留原始环境。"""
        for k in self._original_env.keys() - self._config.keys():
            original = self._original_env.pop(k)
            if original is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = original
        for k, v in self._config.items():
            if k != "guidance_connection" and not k.endswith("_MODEL"):
                self._original_env.setdefault(k, os.environ.get(k))
                os.environ[k] = str(v)

    def guidance_connection(self) -> tuple[str, str] | None:
        """地址和密钥成对读取，不向旧客户端或其他服务商导出。"""
        pair = self._config.get("guidance_connection")
        if pair is None:
            return None
        if not isinstance(pair, dict) or not pair.get("base_url") or not pair.get("api_key"):
            raise ValueError("AI 连接配置不完整，请重新设置。")
        return pair["base_url"], pair["api_key"]

    def save_guidance_connection(self, base_url: str, api_key: str) -> None:
        updated = {**self._config, "guidance_connection": {"base_url": base_url, "api_key": api_key}}
        self._save(updated)
        self._config = updated

    def get_effective_key(self, key_name: str) -> Optional[str]:
        """获取有效 API Key（运行时配置优先于 .env）"""
        runtime_val = self._config.get(key_name)
        if runtime_val:
            return runtime_val

        from app.config.setting import settings
        return getattr(settings, key_name, None) or os.environ.get(key_name)

    def model_selection(self, key_name: str) -> dict[str, str]:
        """工作流与设置页共用同一优先级，并保留命中的配置项。"""
        from app.config.setting import settings

        for source in ("runtime", "environment"):
            for key in (key_name, "DEFAULT_MODEL"):
                value = (self._config.get(key) if source == "runtime"
                         else getattr(settings, key, None) or os.environ.get(key))
                if value and value.strip():
                    return {"configured_model": value.strip(), "source": source, "key": key}
        return {"configured_model": "", "source": "", "key": ""}

    def get_effective_model(self, key_name: str) -> Optional[str]:
        return self.model_selection(key_name)["configured_model"] or None


# 全局单例
config_manager = ConfigManager()
