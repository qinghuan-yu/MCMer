"""Only report the Redis transport that actually won the startup check."""
import asyncio
from types import SimpleNamespace

import pytest
import redis.asyncio

from app import main
from app.services import redis_manager


@pytest.mark.parametrize("available", [False, True])
def test_startup_announces_one_correct_message_transport(tmp_path, monkeypatch, available):
    records = []
    logger = SimpleNamespace(info=records.append, warning=records.append)
    monkeypatch.setattr(main, "logger", logger)
    monkeypatch.setattr(redis_manager, "logger", logger)
    monkeypatch.setattr(main, "redis_manager", redis_manager.RedisManager())
    monkeypatch.setattr(main.settings, "IGNORE_SYSTEM_PROXY", False)
    monkeypatch.setattr(main.settings, "WORK_DIR", str(tmp_path))
    monkeypatch.setattr(main.config_manager, "_apply_to_env", lambda: None)

    async def ping():
        if not available:
            raise ConnectionError("test offline")

    async def close():
        pass

    monkeypatch.setattr(redis.asyncio, "from_url", lambda *a, **k: SimpleNamespace(ping=ping, aclose=close))

    async def start():
        async with main.lifespan(main.app):
            assert main.redis_manager._use_memory is not available

    asyncio.run(start())
    assert sum("Redis 连接成功" in message for message in records) == int(available)
    assert sum("内存模式" in message for message in records) == int(not available)
