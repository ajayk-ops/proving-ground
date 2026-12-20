"""Entry point: ``python -m shop_api`` serves; ``python -m shop_api healthcheck`` probes."""

from __future__ import annotations

import http.client
import os
import sys

from shop_api.server import run


def healthcheck() -> int:
    """Liveness probe for the container HEALTHCHECK (slim images ship no curl/wget)."""
    port = int(os.environ.get("PORT", "8080"))
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        conn.request("GET", "/healthz")
        ok = conn.getresponse().status == 200
        conn.close()
    except (OSError, http.client.HTTPException):
        return 1
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args == ["healthcheck"]:
        return healthcheck()
    if args:
        print("usage: python -m shop_api [healthcheck]", file=sys.stderr)
        return 2
    return run()


if __name__ == "__main__":
    raise SystemExit(main())
