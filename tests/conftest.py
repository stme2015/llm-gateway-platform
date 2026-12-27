import pytest
from fastapi.testclient import TestClient

from gateway import main
from shared.settings import settings
from tests import fakes


@pytest.fixture(autouse=True)
def short_waits(monkeypatch):
    monkeypatch.setattr(settings, "retry_wait_seconds", 0.01)


@pytest.fixture
def gateway(monkeypatch):
    monkeypatch.setattr(main, "ready_providers", lambda: fakes.ALL)
    with TestClient(main.app) as client:
        yield client
