"""Composition root: wires settings, storage, Docker, learning, controller and the API."""
from __future__ import annotations

from fastapi import FastAPI

from .api import create_app
from .config import Settings
from .controller import Controller
from .docker_client import DockerService, make_client
from .learning import LearnParams, LearningEngine
from .storage import Storage


def build_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    storage = Storage(settings.db_path)
    service = DockerService(lambda: make_client(settings), settings.self_id)
    learning = LearningEngine(storage, LearnParams.from_settings(settings), enabled=settings.learning)
    controller = Controller(settings, service, storage, learning)
    return create_app(settings, service, storage, controller)
