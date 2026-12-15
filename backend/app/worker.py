"""The worker process (PROCESS_ROLE=worker): runs the heavy background passes listed in app/process_role.py, with the same start-up and shutdown code as the
web process, and serves no pages. Started by deploy/vm/docker-compose.yml as `python -m app.worker`."""
from __future__ import annotations

import asyncio
import logging
import signal


async def _main() -> None:
    from app import process_role
    from app.main import app, lifespan
    log = logging.getLogger("app.worker")
    if process_role.role() != "worker":
        log.warning("app.worker started with PROCESS_ROLE=%s; set PROCESS_ROLE=worker so the web process and this one do not run the same jobs", process_role.role())
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):  # pragma: no cover - not on this platform
            pass
    async with lifespan(app):
        log.info("worker_started role=%s", process_role.role())
        await stop.wait()
    log.info("worker_stopped")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    asyncio.run(_main())


if __name__ == "__main__":
    main()
