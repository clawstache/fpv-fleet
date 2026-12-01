"""`python -m app`: run the server, configured from the environment."""
import logging
import os
import sys

import uvicorn

from .config import ConfigError, Settings


def main() -> int:
    logging.basicConfig(level=logging.INFO)
    try:
        s = Settings.from_env()
        s.check_vault()
        s.check_bind()
        from .main import create_app   # imported late so configuration errors stay one clean line
        from .vault import VaultError
        try:
            app = create_app(s)
        except (VaultError, ValueError, OSError) as e:
            raise ConfigError(str(e)) from None
    except ConfigError as e:
        print(f"fleet-app: {e}", file=sys.stderr)
        return 2
    cert, key = os.environ.get("FLEET_SSL_CERT"), os.environ.get("FLEET_SSL_KEY")
    tls = {"ssl_certfile": cert, "ssl_keyfile": key} if cert and key else {}
    uvicorn.run(app, host=s.host, port=s.port, log_level="info", **tls)
    return 0


if __name__ == "__main__":
    sys.exit(main())
