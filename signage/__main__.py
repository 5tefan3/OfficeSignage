"""Start the server:  python -m signage"""
import logging
from logging.handlers import RotatingFileHandler

import uvicorn

from .config import DATA_DIR, load_config


def main() -> None:
    log_dir = DATA_DIR / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[
            RotatingFileHandler(log_dir / "signage.log", maxBytes=5_000_000, backupCount=5, encoding="utf-8"),
            logging.StreamHandler(),
        ],
    )
    cfg = load_config()
    # log_config=None: uvicorn's loggers propagate to the handlers above.
    uvicorn.run("signage.app:app", host=cfg["host"], port=int(cfg["port"]), log_config=None)


if __name__ == "__main__":
    main()
