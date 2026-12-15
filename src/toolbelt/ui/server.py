"""Run the UI under uvicorn, bound to loopback only."""

import socket
import urllib.request
import webbrowser
from pathlib import Path
from urllib.parse import quote

import typer
import uvicorn

from toolbelt.diff_review.language_servers import language_servers
from toolbelt.git.repo_pull import default_config_path
from toolbelt.ui.app import create_app
from toolbelt.ui.lookup_cache import LookupCache
from toolbelt.ui.merge_queue_pause import merge_queue_pause_hours
from toolbelt.ui.merge_without_review import merge_without_review_repos
from toolbelt.ui.slack_config import slack_config
from toolbelt.ui.status_transitions import StatusTransitionRecorder

HOST = "127.0.0.1"
DEFAULT_PORT = 8765


def serve(*, port: int, cwd_root: Path | None) -> None:
    """Serve until interrupted. ``port`` 0 picks a free one; the URL is
    printed once the socket is bound, so it is always the real one."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((HOST, port))
    bound_port = sock.getsockname()[1]
    typer.echo(f"http://{HOST}:{bound_port}/")
    # Open event streams never finish on their own: without a grace period,
    # Ctrl-C would wait on every connected browser.
    config = uvicorn.Config(
        create_app(
            cwd_root,
            change_gate=True,
            slack_settings=slack_config(default_config_path()),
            merge_without_review=merge_without_review_repos(default_config_path()),
            merge_queue_pause=merge_queue_pause_hours(default_config_path()),
            review_servers=language_servers(default_config_path()),
            lookup_cache=LookupCache(),
            transitions=StatusTransitionRecorder(),
            webhook_url=f"http://{HOST}:{bound_port}/api/github-webhook",
        ),
        log_level="warning",
        timeout_graceful_shutdown=1,
    )
    server = uvicorn.Server(config)
    server.run(sockets=[sock])


def open_in_browser(*, port: int, view: str = "") -> str:
    """Open the ``tt ui`` listening on ``port`` (at ``view``, if given) in the
    default browser and return its URL. Exits with a hint when nothing is
    listening there."""
    base = f"http://{HOST}:{port}/"
    try:
        urllib.request.urlopen(base, timeout=2).close()
    except OSError as error:
        typer.echo(
            f"tt ui is not listening on port {port}. Start it with `tt ui`, or "
            "restart the login service: "
            "`launchctl kickstart -k gui/$(id -u)/com.user.toolbelt.ui`.",
            err=True,
        )
        raise typer.Exit(1) from error
    url = f"{base}?view={quote(view)}" if view else base
    webbrowser.open(url)
    return url
