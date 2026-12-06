"""Entry point: ``python -m jadock``."""
from __future__ import annotations

import uvicorn

from .config import Settings
from .logs import setup_logging
from .main import build_app


def main() -> None:
    settings = Settings.from_env()
    setup_logging(settings.log_level)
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
