import logging

import uvicorn

from backend.app.config.logging import configure_logging
from backend.app.config.settings import Settings
from backend.app.main import create_app


def main() -> None:
    settings = Settings()
    configure_logging(settings.log_level)
    logging.getLogger(__name__).info("api_starting")
    uvicorn.run(create_app(settings), host="0.0.0.0", port=8000, log_config=None, access_log=False)


if __name__ == "__main__":
    main()
