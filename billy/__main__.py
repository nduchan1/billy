"""Entry point: `python -m billy`. Reads the token from the DISCORD_TOKEN environment variable."""

import logging
import os
import sys

from billy.bot import Billy


def main() -> None:
    # billy.service sets TZ=Europe/London, so log times are server time like everything else
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", datefmt="%Y-%m-%d %H:%M:%S %Z"
    )
    token = os.environ.get("DISCORD_TOKEN", "").strip()
    if not token:
        sys.exit("DISCORD_TOKEN is not set (see /opt/billy/.env on the server)")
    Billy().run(token, log_handler=None)


if __name__ == "__main__":
    main()
