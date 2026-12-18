"""The spool forwarder loses nothing between a compute node and the NATS hub.

The invariant: the forwarder advances its spool checkpoint past an event only after
the hub's evidence stream has acknowledged it. Everything here is the shipped thing:
``cluster-hub.conf.tmpl`` in a real ``nats-server`` (with the one edit the guide asks
for, the leaf node ``listen`` address, and the client listener opened so the test can
read the stream), ``leaf-node.conf.tmpl`` in another one, and the forwarder built
from ``collector/`` running beside the leaf with its default flags. The stream,
evidence subject and names are the ones ``deploy/hpc/README.md`` gives the operator.

Delivery is at least once. A duplicate is possible and is told apart by ``event_id``;
nothing here claims exactly once.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shlex
import shutil
import subprocess
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from _docker_image import skip_if_image_rate_limited

from novafabric.collector_cffi.spool import NovaPySpool, build_minimal_envelope

from .test_hpc_hub_auth import (
    HUB_MINIMUM_IMAGE,
    LEAF_LOCAL_PASSWORD,
    LEAF_LOCAL_USER,
    LEAF_TEMPLATE,
    PREFIX,
    README,
    REPO,
    Authority,
    Conn,
    Docker,
    NKey,
    _docker,
    _hub_dir,
    nats_docker,
)

__all__ = ["nats_docker"]


def _documented() -> tuple[str, str, str]:
    """(evidence subject, stream name, stream subjects) as the deploy guide gives them."""
    text = re.sub(r"\\\n\s*", " ", README.read_text())
    subject = re.search(r"^NOVA_HUB_EVIDENCE_SUBJECT='([^']+)'", text, flags=re.M)
    add = re.search(r"^nats stream add (\S+) .*?--subjects \"([^\"]+)\"", text, flags=re.M)
    assert subject and add
    return subject.group(1), add.group(1), add.group(2)


def _documented_local_cert(directory: Path) -> None:
    """Run the deploy guide's command for the local listener's certificate."""
    if shutil.which("openssl") is None:
        pytest.skip("openssl is not installed")
    text = re.sub(r"\\\n\s*", " ", README.read_text())
    command = re.search(r"^openssl req -x509 [^\n]*-out local\.crt[^\n#]*", text, flags=re.M)
    assert command, "the guide gives no command for local.crt"
    subprocess.run(
        shlex.split(command.group(0)), cwd=directory, check=True, capture_output=True, timeout=60
    )
    for name in ("local.crt", "local.key"):
        (directory / name).chmod(0o644)  # the container's user is not the test's


@pytest.fixture(scope="module")
def forwarder_bin(tmp_path_factory: pytest.TempPathFactory) -> Path:
    prebuilt = os.environ.get("NOVA_TEST_SPOOL_FORWARDER")
    if prebuilt:
        return Path(prebuilt)
    go = shutil.which("go")
    if go is None:
        pytest.skip("go toolchain not on PATH to build the spool forwarder")
    out = tmp_path_factory.mktemp("bin") / "novafabric-spool-forwarder"
    subprocess.run(
        [go, "build", "-o", str(out), "./cmd/novafabric-spool-forwarder"],
        cwd=REPO / "collector",
        env={**os.environ, "CGO_ENABLED": "0"},
        check=True,
        timeout=600,
    )
    return out


@dataclass
class Node:
    """One hub, one leaf node and one spool, as a compute node sees them."""

    docker: Docker
    forwarder: Path
    spool: Path
    hub: str
    leaf: str
    admin_key: NKey
    ca: Path
    stream: str
    leaf_ca: Path
    written: list[str] = field(default_factory=list)

    # --- the spool -------------------------------------------------------------

    def write(self, count: int) -> None:
        writer = NovaPySpool(self.spool, max_files=0)
        for _ in range(count):
            event = build_minimal_envelope(run_id="01HUBDELIVERY0000000000000")
            writer.write(event)
            self.written.append(json.loads(event)["event_id"])

    def segments(self) -> int:
        return len(list(self.spool.glob("*.jsonl")))

    def checkpoint(self) -> bytes | None:
        path = self.spool / "checkpoint.json"
        return path.read_bytes() if path.exists() else None

    # --- the forwarder ---------------------------------------------------------

    def start_forwarder(self, *args: str, netns: str = "", url: str = "") -> str:
        """The forwarder in the leaf's network namespace: 127.0.0.1 is the leaf.

        Configured as the guide says: the URL, password included, in the
        environment, and the leaf's local certificate as the CA to trust.
        """
        name = f"{PREFIX}-fwd-{uuid.uuid4().hex[:10]}"
        self.docker.containers.append(name)
        _docker(
            "run", "-d", "--name", name, "--network", f"container:{netns or self.leaf}",
            "--user", f"{os.getuid()}:{os.getgid()}",
            "-e", f"NOVA_NATS_URL={url or f'tls://{LEAF_LOCAL_USER}:{LEAF_LOCAL_PASSWORD}@127.0.0.1:4222'}",
            "-e", "NOVAFABRIC_SPOOL_NATS_CA=/leafca/local.crt",
            "-v", f"{self.leaf_ca}:/leafca/local.crt:ro",
            "-v", f"{self.forwarder.parent}:/fwd:ro", "-v", f"{self.spool}:/spool",
            "--entrypoint", f"/fwd/{self.forwarder.name}", HUB_MINIMUM_IMAGE,
            "--spool", "/spool", *args, image=HUB_MINIMUM_IMAGE,
        )  # fmt: skip
        return name

    def stop_forwarder(self, name: str) -> int:
        _docker("stop", "-t", "15", name)
        return int(_docker("wait", name, timeout=30).stdout.strip())

    def forward(
        self, *args: str, timeout: float = 40.0, netns: str = "", url: str = ""
    ) -> tuple[int, str]:
        """Run until the forwarder exits by itself or the spool is empty.

        Returns (exit code, logs). An empty spool stops it with SIGTERM.
        """
        name = self.start_forwarder(*args, netns=netns, url=url)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not self.docker.running(name):
                code = int(_docker("wait", name, timeout=30).stdout.strip())
                break
            if self.segments() == 0:
                code = self.stop_forwarder(name)
                break
            time.sleep(0.2)
        else:
            raise AssertionError(f"neither drained nor exited:\n{self.docker.logs(name)}")
        logs = self.docker.logs(name)
        self.docker.remove_one(name)
        return code, logs

    # --- the hub ---------------------------------------------------------------

    def api(self, subject: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        conn = Conn(self.docker.port(self.hub, 4222), ca=self.ca, nkey=self.admin_key)
        try:
            body = b"" if payload is None else json.dumps(payload).encode()
            answer = conn.request(f"$JS.API.{subject}", body)
        finally:
            conn.close()
        assert answer is not None, subject
        return answer

    def stored_ids(self) -> list[str]:
        """The event_id of every message in the hub's evidence stream, in order."""
        conn = Conn(self.docker.port(self.hub, 4222), ca=self.ca, nkey=self.admin_key)
        try:
            info = conn.request(f"$JS.API.STREAM.INFO.{self.stream}")
            assert info is not None and "state" in info, info
            state = info["state"]
            ids: list[str] = []
            if state["messages"]:
                for seq in range(state["first_seq"], state["last_seq"] + 1):
                    got = conn.request(
                        f"$JS.API.STREAM.MSG.GET.{self.stream}", json.dumps({"seq": seq}).encode()
                    )
                    assert got is not None and "message" in got, got
                    ids.append(json.loads(base64.b64decode(got["message"]["data"]))["event_id"])
            return ids
        finally:
            conn.close()

    def start_hub(self) -> None:
        connected = "Leafnode connection created"
        # Counted before the start: the leaf may reconnect before the hub says it is
        # ready, and the log keeps the lines of the earlier runs.
        before = self.docker.logs(self.hub).count(connected)
        _docker("start", self.hub)
        self.docker.wait_for(self.hub, "Server is ready")
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if self.docker.logs(self.hub).count(connected) > before:
                time.sleep(0.5)  # the stream's interest follows the connection
                return
            time.sleep(0.2)
        raise AssertionError(f"the leaf node did not come back:\n{self.docker.logs(self.leaf)}")

    def kill_hub(self) -> None:
        _docker("kill", self.hub)  # SIGKILL: an outage does not say goodbye


@dataclass
class Cluster:
    docker: Docker
    forwarder: Path
    root: Path

    def node(
        self,
        *,
        leaf_extra: str = "",
        create_stream: bool = True,
        stream_config: dict[str, Any] | None = None,
    ) -> Node:
        subject, stream, stream_subjects = _documented()
        admin_key, authority = NKey.new(), Authority()
        hub_dir = _hub_dir(self.root, exposed=True, authority=authority)
        env = {
            "NOVA_HUB_SERVER_NAME": "nova-hub-c1",
            "NOVA_HUB_EVIDENCE_SUBJECT": subject,
            "NOVA_HUB_ADMIN_NKEY": admin_key.public,
        }
        hub = self.docker.start(
            hub_dir, "nova-hub.conf", env,
            ports=(4222,), alias="nova-hub", image=HUB_MINIMUM_IMAGE,
        )  # fmt: skip
        self.docker.wait_for(hub, "Server is ready")

        leaf_dir = self.root / "leaf"
        authority.write_ca(leaf_dir / "tls")
        authority.issue_leaf(leaf_dir / "tls")
        text = LEAF_TEMPLATE.read_text()
        for name, value in {
            "ClusterID": "c1",
            "NodeID": "node01",
            "JobID": "42",
            "HubAddress": "nova-hub:7422",
            "StoreDir": "/tmp/spool",
        }.items():
            text = text.replace("{{." + name + "}}", value)
        (leaf_dir / "leaf.conf").write_text(text + leaf_extra)
        _documented_local_cert(leaf_dir / "tls")
        leaf = self.docker.start(
            leaf_dir,
            "leaf.conf",
            {"NOVA_LEAF_PASSWORD": LEAF_LOCAL_PASSWORD},
            image=HUB_MINIMUM_IMAGE,
        )
        self.docker.wait_for(leaf, "Leafnode connection created")

        spool = self.root / "spool"
        spool.mkdir()
        node = Node(
            self.docker, self.forwarder, spool, hub, leaf, admin_key, hub_dir / "tls" / "ca.crt",
            stream, leaf_dir / "tls" / "local.crt",
        )  # fmt: skip
        if create_stream:
            config = {
                "name": stream,
                "subjects": [stream_subjects],
                "storage": "file",
                "retention": "limits",
                "discard": "new",
                **(stream_config or {}),
            }
            created = node.api(f"STREAM.CREATE.{stream}", config)
            assert "error" not in created, created
            time.sleep(0.5)
        return node


@pytest.fixture
def cluster(nats_docker: Docker, forwarder_bin: Path, tmp_path: Path) -> Iterator[Cluster]:
    skip_if_image_rate_limited(HUB_MINIMUM_IMAGE)
    yield Cluster(nats_docker, forwarder_bin, tmp_path)
    for name in nats_docker.containers:
        _docker("rm", "-f", "-v", name, check=False)
    nats_docker.containers.clear()


def test_the_default_forwarder_delivers_every_event_to_the_documented_hub(cluster: Cluster) -> None:
    node = cluster.node()
    node.write(10)

    code, logs = node.forward()

    assert code == 0, logs
    assert node.stored_ids() == node.written, logs
    assert node.segments() == 0


def test_a_hub_outage_loses_nothing_across_forwarder_restarts(cluster: Cluster) -> None:
    node = cluster.node()
    node.kill_hub()
    node.write(10)
    checkpoint = node.checkpoint()

    for _ in range(2):  # the outage, then a supervisor restarting into it
        code, logs = node.forward()
        assert code == 1, logs
        assert node.segments() == 10, logs
        assert node.checkpoint() == checkpoint, logs

    node.start_hub()
    code, logs = node.forward()

    assert code == 0, logs
    assert node.stored_ids() == node.written, logs


def test_a_forwarder_killed_in_the_middle_of_a_drain_loses_nothing(cluster: Cluster) -> None:
    node = cluster.node()
    node.write(3000)
    name = node.start_forwarder()
    deadline = time.monotonic() + 30
    while node.api(f"STREAM.INFO.{node.stream}")["state"]["messages"] < 100:
        assert time.monotonic() < deadline, node.docker.logs(name)
    _docker("kill", name)
    node.docker.remove_one(name)
    stored_at_kill = node.api(f"STREAM.INFO.{node.stream}")["state"]["messages"]
    assert stored_at_kill < 3000, "the drain had finished: nothing was interrupted"
    assert node.segments() > 0

    code, logs = node.forward(timeout=120)

    assert code == 0, logs
    stored = node.stored_ids()
    assert set(stored) == set(node.written)
    # Re-sent events fall inside the stream's duplicate window here, so the hub
    # keeps one copy. Outside that window it would keep two: at least once.
    assert len(stored) == len(node.written)


def test_a_stream_on_the_leaf_node_is_not_taken_for_the_hub(cluster: Cluster) -> None:
    """A leaf with its own JetStream stream (what the forwarder used to create
    there) acknowledges too. That acknowledgement must not move the checkpoint."""
    node = cluster.node(leaf_extra='\njetstream { store_dir: "/tmp/leaf-store" }\n')
    _leaf_stream(node, "NOVA_EVIDENCE", "nova.evidence.>")
    node.kill_hub()
    node.write(10)

    code, logs = node.forward()

    assert code == 1, logs
    assert node.segments() == 10, logs


def _leaf_stream(node: Node, name: str, subjects: str) -> None:
    """Create a stream in the leaf node's own JetStream, from inside its namespace."""
    _docker(
        "run", "--rm", "--network", f"container:{node.leaf}",
        "-v", f"{node.leaf_ca}:/leafca/local.crt:ro", "natsio/nats-box:0.14.5",
        "nats", "--server", "tls://127.0.0.1:4222", "--tlsca", "/leafca/local.crt",
        "--user", LEAF_LOCAL_USER, "--password", LEAF_LOCAL_PASSWORD, "stream", "add", name,
        "--subjects", subjects, "--storage", "file", "--defaults",
        image="natsio/nats-box:0.14.5",
    )  # fmt: skip


def test_a_subject_the_hub_does_not_allow_keeps_the_spool(cluster: Cluster) -> None:
    node = cluster.node()
    node.write(10)

    code, logs = node.forward("--subject-prefix", "nova.elsewhere")

    assert code == 1, logs
    assert node.segments() == 10
    assert node.stored_ids() == []


def test_a_missing_hub_stream_keeps_the_spool(cluster: Cluster) -> None:
    node = cluster.node(create_stream=False)
    node.write(10)

    code, logs = node.forward()

    assert code == 1, logs
    assert node.segments() == 10


def test_a_full_hub_stream_keeps_the_spool_until_there_is_room(cluster: Cluster) -> None:
    node = cluster.node(stream_config={"max_msgs": 3})
    node.write(10)

    for _ in range(2):  # the second try must not be answered "duplicate"
        code, logs = node.forward()
        assert code == 1, logs
        assert node.segments() == 10, logs

    config = node.api(f"STREAM.INFO.{node.stream}")["config"]
    updated = node.api(f"STREAM.UPDATE.{node.stream}", config | {"max_msgs": -1})
    assert "error" not in updated, updated
    code, logs = node.forward()

    assert code == 0, logs
    assert node.stored_ids() == node.written


# --- another user on the compute node ---------------------------------------

# A server on the leaf node's port that is not the leaf node. It records what it
# is sent and answers every publish with the acknowledgement the forwarder wants.
ROGUE = r"""
import json, socket, ssl, sys
tls = sys.argv[1] == "tls"
server = socket.socket()
server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
server.bind(("127.0.0.1", 4222))
server.listen()
print("listening", flush=True)
while True:
    conn, _ = server.accept()
    print("ACCEPT", flush=True)
    info = {"server_id": "x", "version": "2.14.10", "proto": 1, "headers": True,
            "jetstream": True, "max_payload": 1048576, "tls_required": tls}
    try:
        conn.sendall(b"INFO " + json.dumps(info).encode() + b"\r\n")
        if tls:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain("/rogue/local.crt", "/rogue/local.key")
            conn = context.wrap_socket(conn, server_side=True)
        reader, sids = conn.makefile("rb"), {}
        while line := reader.readline():
            print("RECV", line.decode(errors="replace").strip(), flush=True)
            parts = line.split()
            op = parts[0].upper() if parts else b""
            if op == b"PING":
                conn.sendall(b"PONG\r\n")
            elif op == b"SUB":
                sids[parts[1].rstrip(b"*")] = parts[-1]
            elif op in (b"PUB", b"HPUB"):
                print("DATA", reader.read(int(parts[-1]) + 2).decode(errors="replace"), flush=True)
                reply, ack = parts[2], b'{"stream":"NOVA_EVIDENCE","seq":1,"domain":"nova-hub"}'
                for prefix, sid in sids.items():
                    if reply.startswith(prefix):
                        frame = b"MSG %s %s %d\r\n%s\r\n" % (reply, sid, len(ack), ack)
                        conn.sendall(frame)
    except (OSError, ssl.SSLError) as error:
        print("ERR", type(error).__name__, flush=True)
"""


def _bystander(node: Node, netns: str, *args: str) -> str:
    """A container of another local user, on the compute node's loopback."""
    name = f"{PREFIX}-other-{uuid.uuid4().hex[:10]}"
    node.docker.containers.append(name)
    _docker(
        "run", "-d", "--name", name, "--network", f"container:{netns}",
        "-v", f"{node.leaf_ca}:/leafca/local.crt:ro", "natsio/nats-box:0.14.5", "nats", *args,
        image="natsio/nats-box:0.14.5",
    )  # fmt: skip
    return name


@pytest.mark.parametrize(
    "server",
    [
        pytest.param(("--server", "nats://127.0.0.1:4222"), id="plaintext"),
        pytest.param(
            ("--server", "tls://127.0.0.1:4222", "--tlsca", "/leafca/local.crt"),
            id="with-the-certificate",
        ),
    ],
)
def test_another_local_user_cannot_answer_the_forwarder_through_the_leaf(
    cluster: Cluster, server: tuple[str, ...]
) -> None:
    node = cluster.node()
    node.kill_hub()
    node.write(10)
    ack = '{"stream":"NOVA_EVIDENCE","seq":1,"domain":"nova-hub"}'
    forger = _bystander(node, node.leaf, *server, "reply", "nova.evidence.>", ack)
    time.sleep(3)
    assert not node.docker.running(forger), (
        f"a client with no password is connected:\n{node.docker.logs(forger)}"
    )

    code, logs = node.forward()

    assert code == 1, logs
    assert node.segments() == 10, logs
    assert LEAF_LOCAL_PASSWORD not in logs


@pytest.mark.parametrize(
    "mode,url",
    [
        pytest.param("plaintext", "tls", id="plaintext"),
        pytest.param("tls", "tls", id="own-certificate"),
        pytest.param("plaintext", "nats", id="plaintext-url"),
    ],
)
def test_a_server_that_takes_the_leaf_port_gets_neither_events_nor_password(
    cluster: Cluster, tmp_path: Path, mode: str, url: str
) -> None:
    """With the leaf node down, any user can listen on its port."""
    skip_if_image_rate_limited("python:3.14-alpine")
    node = cluster.node()
    node.write(10)
    rogue_dir = tmp_path / "rogue"
    rogue_dir.mkdir()
    (rogue_dir / "rogue.py").write_text(ROGUE)
    _documented_local_cert(rogue_dir)  # same subject and names, another key
    rogue = f"{PREFIX}-rogue-{uuid.uuid4().hex[:10]}"
    node.docker.containers.append(rogue)
    _docker(
        "run", "-d", "--name", rogue, "--network", "none", "-v", f"{rogue_dir}:/rogue:ro",
        "python:3.14-alpine", "python", "/rogue/rogue.py", mode,
        image="python:3.14-alpine",
    )  # fmt: skip
    node.docker.wait_for(rogue, "listening")

    # With a CA file nats.go requires TLS whatever the URL says. A plaintext URL
    # without one is the case only the forwarder's own check stops.
    args = ("--nats-ca=",) if url == "nats" else ()
    code, logs = node.forward(
        *args, netns=rogue, url=f"{url}://{LEAF_LOCAL_USER}:{LEAF_LOCAL_PASSWORD}@127.0.0.1:4222"
    )

    received = node.docker.logs(rogue)
    assert LEAF_LOCAL_PASSWORD not in received
    assert not any(event in received for event in node.written)
    assert "RECV CONNECT" not in received
    assert code != 0, logs
    assert node.segments() == 10, logs
    assert LEAF_LOCAL_PASSWORD not in logs
