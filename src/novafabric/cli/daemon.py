"""``nova daemon start|stop|status`` — control the warm capture daemon.

The daemon imports ``novafabric`` once and serves each run from a fork, so the
fleet-scale cold-start of per-run ``nova capture`` is paid only at startup. See
ADR-0092 (extends ADR-0020).
"""

from __future__ import annotations

import os
import signal
import socket

import typer
from rich.console import Console

from novafabric._paths import daemon_run_dir, daemon_socket_path
from novafabric.cli._markup import safe
from novafabric.daemon.client import SOCKET_TIMEOUT_S, answers, connect
from novafabric.daemon.server import _SO_PEERCRED, _UCRED, CaptureDaemon, DaemonSocketError

app = typer.Typer(help="Control the warm capture daemon (resident emitter).")
console = Console(emoji=False)


def _not_answering() -> str:
    return (
        f"a capture daemon holds {daemon_socket_path()} but is not answering: nothing "
        f"came back in {SOCKET_TIMEOUT_S:g} seconds"
    )


def _socket_alive() -> bool:
    """Whether a daemon answers; BlockingIOError when one is there but does not."""
    path = daemon_socket_path()
    return path.exists() and answers(str(path))


def _listener_pid() -> int | None:
    """PID of the process listening on the daemon socket, or ``None`` if none is.

    Read from the socket's peer credentials (``SO_PEERCRED`` on a connected
    unix socket names the process that called ``listen()``), so it is the daemon
    actually serving captures — never a PID copied from a pidfile that a killed
    or crashed daemon left behind and the kernel has since reused. Returns ``0``
    when a daemon answers but its PID is not visible from this PID namespace.
    Raises BlockingIOError when one is there but takes no connection.
    """
    path = daemon_socket_path()
    if not path.exists():
        return None
    try:
        with connect(str(path)) as sock:
            raw = sock.getsockopt(socket.SOL_SOCKET, _SO_PEERCRED, _UCRED.size)
    except BlockingIOError:
        raise
    except OSError:
        return None
    pid, _uid, _gid = _UCRED.unpack(raw)
    return max(int(pid), 0)


def _hold_standard_descriptors() -> None:
    """Open ``/dev/null`` on a closed stdin, stdout or stderr.

    Otherwise a socket takes the free number, and a worker writes its caller's
    stream over it.
    """
    while (fd := os.open(os.devnull, os.O_RDWR)) <= 2:
        os.set_inheritable(fd, True)
    os.close(fd)


def _warm_up() -> None:
    """Import every command's module now, so that no forked worker has to.

    A capture imports many modules only while it runs. The command line imports just the
    command it was given (``cli/_lazy.py``), so the daemon asks for the whole table.
    """
    from novafabric.cli.main import app as nova_app  # noqa: PLC0415

    _ = nova_app.registered_commands


@app.command()
def start(
    max_concurrency: int = typer.Option(
        64, min=1, help="Maximum concurrent runs (forked workers)."
    ),
) -> None:
    """Start the daemon in the foreground.

    Use a process supervisor (systemd, a Slurm Prolog, or a K8s DaemonSet) to
    keep it running. Invoke ``novacap <cmd>`` to capture via the warm daemon.
    """
    _hold_standard_descriptors()
    try:
        alive = _socket_alive()
    except BlockingIOError:
        # Its socket is not stale: replacing it would leave two daemons.
        typer.echo(f"capture daemon not started: {_not_answering()}", err=True)
        raise typer.Exit(1) from None
    if alive:
        console.print("[yellow]capture daemon already running[/yellow]")
        raise typer.Exit(0)
    _warm_up()
    daemon = CaptureDaemon(
        socket_path=daemon_socket_path(), max_concurrency=max_concurrency
    )
    from novafabric.capsule._manifest_write import check_export_directory  # noqa: PLC0415

    check_export_directory(daemon_run_dir())
    try:
        daemon.bind()
    except DaemonSocketError as exc:
        typer.echo(f"capture daemon not started: {exc}", err=True)
        raise typer.Exit(1) from None
    except OSError as exc:
        typer.echo(
            f"capture daemon not started: cannot listen on {daemon_socket_path()}: "
            f"{exc.strerror or exc}",
            err=True,
        )
        raise typer.Exit(1) from None
    run_dir = daemon_run_dir()
    run_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    pidfile = run_dir / "capture.pid"
    pidfile.write_text(str(os.getpid()))
    console.print(
        f"[green]capture daemon listening[/green] {safe(daemon_socket_path())} "
        f"(max_concurrency={safe(max_concurrency)})"
    )
    try:
        daemon.serve_forever()
    finally:
        daemon.close()
        pidfile.unlink(missing_ok=True)


@app.command()
def stop() -> None:
    """Signal a running daemon to drain and exit (SIGTERM).

    The process signalled is the one listening on the daemon socket. A pidfile
    with no daemon behind it is removed and nothing is signalled: its PID may
    now belong to an unrelated process.
    """
    pidfile = daemon_run_dir() / "capture.pid"
    try:
        pid = _listener_pid()
    except BlockingIOError:
        typer.echo(
            f"{_not_answering()}, so its pid cannot be confirmed; nothing was signalled",
            err=True,
        )
        raise typer.Exit(1) from None
    if pid is None:
        if pidfile.exists():
            pidfile.unlink(missing_ok=True)
            console.print("capture daemon not running (stale pidfile removed)")
        else:
            console.print("capture daemon not running")
        raise typer.Exit(0)
    if pid == 0:
        console.print(
            f"[red]a capture daemon answers on {safe(daemon_socket_path())} but its pid is "
            "not visible from this PID namespace; stop it where it runs[/red]"
        )
        raise typer.Exit(1)
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        pidfile.unlink(missing_ok=True)
        console.print("capture daemon not running (stale pidfile removed)")
        raise typer.Exit(0) from None
    console.print(f"sent SIGTERM to capture daemon pid {safe(pid)}")


@app.command()
def status() -> None:
    """Report whether the daemon is reachable."""
    try:
        alive = _socket_alive()
    except BlockingIOError:
        console.print(f"[yellow]not answering[/yellow] — {safe(daemon_socket_path())}")
        return
    if alive:
        console.print(f"[green]running[/green] — {safe(daemon_socket_path())}")
    else:
        console.print("[yellow]not running[/yellow]")
