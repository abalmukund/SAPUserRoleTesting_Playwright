"""Run the web front door.

    python scripts/serve_portal.py                      # 127.0.0.1:8080, no sign-in (testing only)
    python scripts/serve_portal.py --auth header:X-Forwarded-User --host 0.0.0.0

`--auth header:<Name>` trusts that header to name the user, so it is only safe
behind a reverse proxy that sets it and that is the only way in. The server
refuses a non-loopback address with `--auth none`.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8080)
    p.add_argument("--auth", default=os.environ.get("FIORI_WEB_AUTH", "none"))
    p.add_argument("--data-dir", default=os.environ.get("FIORI_WEB_DATA", str(ROOT / "portal_data")))
    p.add_argument("--retention-days", type=int, default=int(os.environ.get("FIORI_WEB_RETENTION_DAYS", "14")))
    args = p.parse_args(argv)

    if args.auth == "none" and args.host not in LOOPBACK:
        print("Refusing to listen on a network address without sign-in. "
              "Use --auth header:<Name> behind a reverse proxy.", file=sys.stderr)
        return 2

    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
    from portal import create_app
    from portal.app import CENTRAL, central_credentials_present

    users = {u.strip() for u in os.environ.get("FIORI_WEB_USERS", "").split(",") if u.strip()} or None
    app = create_app(args.data_dir, auth=args.auth, allowed_users=users,
                     secret=os.environ.get("FIORI_WEB_SECRET"),
                     shared_roots=tuple(r.strip() for r in os.environ.get("FIORI_WEB_SHARED_ROOTS", "").split(",") if r.strip()), retention_days=args.retention_days)
    if not central_credentials_present():
        print("Note: no shared diagnostic account is set (" + ", ".join(CENTRAL) + "), so each "
              "run asks for one on the page. That is fine for personal use.")
    keep = " Keep this window open: closing it stops the server and any run in progress." \
        if sys.stdout and sys.stdout.isatty() else ""
    print(f"Open http://{args.host}:{args.port} in your browser.{keep}", flush=True)
    try:
        from waitress import serve
        serve(app, host=args.host, port=args.port, threads=8)
    except ImportError:
        app.run(host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
