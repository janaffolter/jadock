"""Composition root: wires settings, storage, Docker, learning, controller and the API."""
from __future__ import annotations

from fastapi import FastAPI

from .api import create_app
from .autostop import AutoStopStore
from .config import Settings
from .controller import Controller
from .docker_client import DockerService, make_client
from .learning import LearnParams, LearningEngine
from .settings_store import SettingsStore
from .storage import Storage


def build_app(settings: Settings | None = None) -> FastAPI:
    base = settings or Settings.from_env()  # environment = the defaults
    storage = Storage(base.db_path)
    store = SettingsStore(base, storage)  # + whatever was saved from the settings page
    autostop = AutoStopStore(storage)  # the Auto-stop checkboxes
    service = DockerService(lambda: make_client(base), base.self_id, lambda: store.current.policy_defaults, autostop)
    learning = LearningEngine(storage, LearnParams.from_settings(store.current), enabled=store.current.learning)
    store.subscribe(lambda s: learning.configure(LearnParams.from_settings(s), s.learning))
    controller = Controller(store, service, storage, learning)
    return create_app(base, service, storage, controller, store=store, autostop=autostop)
