"""``dp-hub`` - run the API and UI."""

from __future__ import annotations

import logging

import uvicorn

from dp_core.settings import Settings


def main() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s"
    )
    settings = Settings()
    uvicorn.run(
        "dp_hub.app:create_app",
        factory=True,
        host=settings.host,
        port=settings.port,
        log_level="info",
    )


if __name__ == "__main__":
    main()
