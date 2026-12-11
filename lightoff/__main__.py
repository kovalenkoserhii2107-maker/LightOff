import asyncio
import logging

from .bot import LightOffBot
from .config import load_config


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    asyncio.run(LightOffBot(load_config()).run())


if __name__ == "__main__":
    main()
