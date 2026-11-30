"""Local web server, one-shot worker, and chat console."""

import argparse
import json

from waitress import serve

from .app import create_app
from .chat import run_chat


def main():
    parser = argparse.ArgumentParser(description="MemberOps membership operations")
    commands = parser.add_subparsers(dest="command", required=True)
    web = commands.add_parser("serve", help="Run the local storefront and dashboard")
    web.add_argument("--host", default="127.0.0.1")
    web.add_argument("--port", default=8000, type=int)
    commands.add_parser("worker", help="Run one expiry and renewal pass")
    commands.add_parser("chat", help="Open the local customer console")
    args = parser.parse_args()
    app = create_app()
    operations = app.extensions["memberops"]
    if args.command == "serve":
        print(f"MemberOps is listening on {args.host}:{args.port}", flush=True)
        serve(app, host=args.host, port=args.port, threads=4, max_request_body_size=16384)
    elif args.command == "worker":
        print(json.dumps(operations.run_worker()))
    else:
        run_chat(operations)


if __name__ == "__main__":
    main()
