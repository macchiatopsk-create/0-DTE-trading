import json
import socket
from pathlib import Path

import pytest

import odte
from research import realprice


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def isolate_environment(tmp_path, monkeypatch):
    """All ledger writes go to an empty temporary directory."""
    monkeypatch.setattr(odte, "LOG", tmp_path / "odte_log.json")
    monkeypatch.setattr(odte, "OUT", tmp_path / "index.html")
    monkeypatch.setattr(realprice, "PATH", tmp_path / "realprice.json")
    monkeypatch.setattr(odte, "_CLOSE_CACHE", {})

    def offline(*args, **kwargs):
        pytest.fail("오프라인 테스트에서 네트워크 접근을 시도했습니다")

    monkeypatch.setattr(socket.socket, "connect", offline)
    monkeypatch.setattr(socket.socket, "connect_ex", offline)
    # yfinance can use libcurl instead of Python sockets.
    monkeypatch.setattr(odte.yf, "Ticker", offline)
    monkeypatch.setattr(odte.yf, "download", offline)


@pytest.fixture
def historical_ledgers():
    def read(name):
        with (ROOT / name).open(encoding="utf-8") as stream:
            return json.load(stream)

    return read("odte_log.json"), read("realprice.json")
