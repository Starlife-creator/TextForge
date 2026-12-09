"""审计 M1/M2：探测接口的设置透传与 URL 校验/凭据剥离。"""
import asyncio

import pytest
from fastapi import HTTPException

import routes.system as sysmod


def test_context_probe_passes_proxy_and_ssl(monkeypatch):
    captured = {}

    async def fake_detect(api_url, model, api_key, proxy, ssl_verify):
        captured.update(proxy=proxy, ssl_verify=ssl_verify)
        return {"limit": 8192, "source": "probe"}

    monkeypatch.setattr(sysmod, "_detect_context", fake_detect)
    out = asyncio.run(sysmod.system_context_probe({
        "api_url": "https://example.com/v1/chat/completions",
        "model": "m", "api_key": "k",
        "proxy": "http://127.0.0.1:7890", "ssl_verify": False,
        "configured": 4096,
    }))
    assert captured == {"proxy": "http://127.0.0.1:7890", "ssl_verify": False}
    assert out["detected"] == 8192


def test_context_probe_rejects_bad_url():
    with pytest.raises(HTTPException) as ei:
        asyncio.run(sysmod.system_context_probe({"api_url": "file:///etc/passwd"}))
    assert ei.value.status_code == 422


def test_models_rejects_bad_url():
    with pytest.raises(HTTPException) as ei:
        asyncio.run(sysmod.system_models({"api_url": "ftp://example.com"}))
    assert ei.value.status_code == 422


def test_safe_url_strips_credentials():
    assert sysmod._safe_url("https://user:secret@example.com/v1") == \
        "https://example.com/v1"
    assert sysmod._safe_url("https://example.com/v1") == "https://example.com/v1"
