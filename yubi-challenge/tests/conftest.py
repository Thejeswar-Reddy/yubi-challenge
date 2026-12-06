"""Shared fixtures. Each test gets its own SQLite file; workers use tiny backoff so retry tests are fast."""
from __future__ import annotations

from pathlib import Path

import pytest

from src.api.handlers import ApiHandlers
from src.api.runtime import Runtime
from src.detection.config import load_bundle
from src.evaluation.engine import SafetyEvaluator
from src.utils.config import Settings

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = str(ROOT / "config")


def make_settings(tmp_path: Path, **overrides) -> Settings:
    base = dict(database_url=f"sqlite:///{tmp_path}/test.db", config_dir=CONFIG_DIR, worker_concurrency=3,
                max_attempts=3, backoff_base_seconds=0.001, backoff_max_seconds=0.01, sweep_interval_seconds=3600,
                log_level="ERROR", start_workers=True)
    base.update(overrides)
    return Settings(**base)


@pytest.fixture(scope="session")
def bundle():
    return load_bundle(CONFIG_DIR)


@pytest.fixture(scope="session")
def evaluator(bundle):
    return SafetyEvaluator(bundle)


@pytest.fixture
def settings(tmp_path):
    return make_settings(tmp_path)


@pytest.fixture
def runtime(settings):
    rt = Runtime(settings).start()
    yield rt
    rt.stop()


@pytest.fixture
def idle_runtime(tmp_path):
    """Runtime with NO background workers: the test drives processing explicitly."""
    rt = Runtime(make_settings(tmp_path, start_workers=False)).start()
    yield rt
    rt.stop()


@pytest.fixture
def handlers(runtime):
    return ApiHandlers(runtime)


@pytest.fixture
def idle_handlers(idle_runtime):
    return ApiHandlers(idle_runtime)
