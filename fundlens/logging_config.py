import logging


def configure_logging(level: str) -> None:
    logger = logging.getLogger("fundlens")
    logger.setLevel(level)
    logger.propagate = True

    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(
            logging.Formatter(
                fmt="%(asctime)s %(levelname)s %(name)s: %(message)s",
                datefmt="%Y-%m-%d %H:%M:%S",
            )
        )
        logger.addHandler(handler)
