"""Entry point: ``python -m napdock``."""
from __future__ import annotations

import logging
import os
from typing import Mapping

import uvicorn

from .config import Settings
from .logs import setup_logging
from .main import build_app


def legacy_env_names(env: Mapping[str, str]) -> list[str]:
    """Variables still using the former name (JADOCK_*): they are ignored."""
    return sorted(k for k in env if k.startswith("JADOCK_"))


def main() -> None:
    settings = Settings.from_env()
    setup_logging(settings.log_level)
    legacy = legacy_env_names(os.environ)
    if legacy:
        logging.getLogger(__name__).warning(
            "ignoring JADOCK_* variables: the program is now called Napdock, rename them to NAPDOCK_*",
            extra={"variables": legacy},
        )
    # log_config=None keeps our JSON logging for uvicorn's own loggers;
    # access_log is off because the UI polls every 3 seconds.
    uvicorn.run(
        build_app(settings),
        host=settings.host,
        port=settings.port,
        log_config=None,
        access_log=False,
    )


if __name__ == "__main__":
    main()
