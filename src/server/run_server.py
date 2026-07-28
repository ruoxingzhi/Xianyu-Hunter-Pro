from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import uvicorn

from runtime_paths import app_root
from runtime_logging import configure_backend_logging


def configure_event_loop_policy() -> None:
    if sys.platform.startswith("win") and hasattr(asyncio, "WindowsSelectorEventLoopPolicy"):
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


def main() -> int:
    configure_event_loop_policy()
    port = int(os.environ.get("HUNTER_PORT", "8000"))
    host = os.environ.get("HUNTER_HOST", "0.0.0.0")
    log_file = configure_backend_logging()
    if getattr(sys, "frozen", False):
        os.chdir(app_root())
    else:
        app_dir = Path(__file__).resolve().parent
        os.chdir(app_dir)
    import logging

    logging.info("backend server starting host=%s port=%s log_file=%s", host, port, log_file)
    config = uvicorn.Config("main:app", host=host, port=port, loop="asyncio")
    server = uvicorn.Server(config)
    server.run()
    logging.info("backend server stopped host=%s port=%s", host, port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
