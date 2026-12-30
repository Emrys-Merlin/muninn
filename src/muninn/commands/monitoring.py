"""`muninn health` and `muninn status`, for the shell and the container health check."""

import argparse
import json
from http.client import HTTPConnection, HTTPException

from muninn.clock import SystemClock
from muninn.config import load_config
from muninn.config.status import JOBS
from muninn.status import report


def register(subparsers: argparse._SubParsersAction) -> None:
    health = subparsers.add_parser("health", help="ask a running job's /health")
    health.add_argument("job", choices=JOBS)
    health.set_defaults(run=run_health)
    status = subparsers.add_parser("status", help="print what /status reports")
    status.set_defaults(run=run_status)


def run_health(args: argparse.Namespace) -> int:
    port = load_config().status.port(args.job)
    # http.client ignores proxy variables, which must not apply to this request.
    connection = HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        connection.request("GET", "/health")
        code = connection.getresponse().status
    except (OSError, HTTPException) as error:
        print(f"unhealthy: no answer on port {port}: {error}")
        return 1
    finally:
        connection.close()
    print("healthy" if code == 200 else f"unhealthy: /health answered {code}")
    return 0 if code == 200 else 1


def run_status(_args: argparse.Namespace) -> int:
    body = report(load_config(), SystemClock().now())
    print(json.dumps(body, indent=2))
    return 0 if body["ok"] else 1
