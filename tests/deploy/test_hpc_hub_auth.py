"""The HPC NATS hub and leaf reference configs (deploy/hpc) are closed by default.

The invariant: as shipped, the hub listens on loopback only, asks clients for an
NKey and leaf nodes for a client certificate, both over TLS, and does not start when
the key or a certificate is missing. A leaf node may publish evidence and nothing
else. The stream is in an account leaf nodes are not in.

A leaf node is also played by a raw client holding a valid certificate (``RawLeaf``).
A real ``nats-server`` leaf applies the permissions the hub sends it before it
forwards anything, so it cannot show what the hub itself enforces.

The static tests read the files. The container tests run the shipped hub and leaf
files in a real ``nats-server``; "exposed" means the two hub ``listen`` addresses
are changed to ``0.0.0.0``, the kind of edit an operator makes to serve a cluster. The
NATS protocol is spoken directly so that no NKey library is needed.
"""

from __future__ import annotations

import base64
import contextlib
import datetime as dt
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from _docker_image import run_docker, skip_if_image_rate_limited
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

REPO = Path(__file__).resolve().parents[2]
HPC = REPO / "deploy" / "hpc"
HUB_TEMPLATE = HPC / "cluster-hub.conf.tmpl"
LEAF_TEMPLATE = HPC / "leaf-node.conf.tmpl"
LEAF_GO = REPO / "collector" / "internal" / "hpc" / "leaf.go"
PROLOG = HPC / "prolog.sh"
MIGRATION_DOC = REPO / "docs" / "ops" / "cluster-scale-migration.md"
README = HPC / "README.md"
PLAYBOOK = HPC / "ansible" / "install.yml"

# Most tests run on 2.10, which checks less than later servers: the account
# boundary has to hold there on its own. Every image is pinned to a patch
# release: a floating tag hid that 2.11 releases differ in what they enforce.
NATS_IMAGE = "nats:2.10.29-alpine"
UNPATCHED_IMAGE = "nats:2.11.15-alpine"  # last 2.11 without the publish permission
PATCHED_IMAGE = "nats:2.11.16-alpine"
HUB_MINIMUM_IMAGE = "nats:2.14.10-alpine"  # the version the deploy guide requires
SUBJECT = "nova.c1.>"
STREAM = "nova-c1-aggregate"
# Container and network names start with this, so a run's leftovers can be found.
PREFIX = os.environ.get("NOVA_TEST_DOCKER_PREFIX", "nova-hub-test")
REQUIRED = ("NOVA_HUB_ADMIN_NKEY", "NOVA_HUB_EVIDENCE_SUBJECT")
LEAF_USER = "CN=nova-leaf"


def _code(text: str) -> str:
    """The config without comment lines."""
    return "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith(("#", "//"))
    )


def _listen_addresses(text: str) -> list[str]:
    return re.findall(r'\blisten\s*:\s*"?([^"\s,}]+)', _code(text))


def _go_leaf_template() -> str:
    match = re.search(r"const natsConfigTemplate = `(.*?)`", LEAF_GO.read_text(), flags=re.S)
    assert match, "leaf.go no longer defines natsConfigTemplate"
    return match.group(1)


# --- static -----------------------------------------------------------------


def test_every_hub_listener_is_on_loopback() -> None:
    addresses = _listen_addresses(HUB_TEMPLATE.read_text())
    # one for clients (nats-server's default is every interface), one for leaf nodes
    assert sorted(addresses) == ["127.0.0.1:4222", "127.0.0.1:7422"]


def test_the_hub_template_holds_no_shared_secret_and_no_anonymous_user() -> None:
    code = _code(HUB_TEMPLATE.read_text())
    assert re.findall(r"nkey\s*:\s*([^\s,}]+)", code) == ["$NOVA_HUB_ADMIN_NKEY"]
    assert re.findall(r'user\s*:\s*"([^"]+)"', code) == [LEAF_USER]
    for forbidden in (
        "password",
        "token",
        "no_auth_user",
        "allow_non_tls",
        "http_port",
        "monitor_port",
    ):
        assert forbidden not in code, forbidden
    assert code.count('cert_file: "/') == 2, "clients and leaf nodes both need TLS"
    assert code.count('key_file: "/') == 2


def test_the_hub_template_takes_leaf_node_identity_from_a_client_certificate() -> None:
    # without it nats-server accepts a leaf node that presents no credential at all
    leafnodes = (
        _code(HUB_TEMPLATE.read_text()).split("leafnodes {", 1)[1].split("authorization {")[0]
    )
    assert "verify_and_map: true" in leafnodes
    assert 'ca_file: "/' in leafnodes


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(LEAF_TEMPLATE.read_text(), id="template"),
        pytest.param(_go_leaf_template(), id="go"),
    ],
)
def test_the_leaf_configs_require_a_password_and_tls_from_local_clients(text: str) -> None:
    code = _code(text)
    local = code.split("leafnodes {", 1)[0]
    certificate = r'^tls \{\s*cert_file: "[^"]*/local\.crt"\s*key_file: "[^"]*/local\.key"'
    assert re.search(certificate, local, re.M)
    assert "allow_non_tls" not in code and "no_auth_user" not in code
    assert re.search(
        r'^authorization \{.*user: "nova-forwarder", password: \$NOVA_LEAF_PASSWORD',
        local,
        re.M | re.S,
    )


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(LEAF_TEMPLATE.read_text(), id="template"),
        pytest.param(_go_leaf_template(), id="go"),
    ],
)
def test_the_leaf_configs_listen_on_loopback_and_authenticate_to_the_hub(text: str) -> None:
    assert _listen_addresses(text) == ["127.0.0.1:4222"]
    for setting in ("cert_file", "key_file", "ca_file"):
        assert re.search(rf"{setting}\s*:", _code(text)), setting
    assert "account:" not in _code(text), "no such local account: nats-server refuses to start"


@pytest.mark.parametrize("path", [README, PLAYBOOK], ids=["README", "playbook"])
def test_the_documented_setup_names_every_variable_and_renders_nothing(path: Path) -> None:
    text = path.read_text()
    for name in (*REQUIRED, "NOVA_HUB_SERVER_NAME", "nova-leaf"):
        assert name in text, name
    assert not re.search(r"envsubst[^\n]*cluster-hub", text), "the hub config is used as it is"


def test_the_readme_stream_add_authenticates_and_runs_without_a_terminal() -> None:
    joined = re.sub(r"\\\n\s*", " ", README.read_text())
    adds = [
        line.strip() for line in joined.splitlines() if line.strip().startswith("nats stream add")
    ]
    assert adds
    for add in adds:
        for flag in ("--defaults", "--nkey", "--tlsca", "--max-bytes", "--discard new"):
            assert flag in add, (flag, add)


def test_the_hub_exports_nothing_outside_nova() -> None:
    """The literal cap: a wider evidence subject cannot reach the JetStream API."""
    code = _code(HUB_TEMPLATE.read_text())
    assert re.findall(r"exports\s*:\s*\[\s*\{\s*service\s*:\s*([^\s}]+)", code) == ['"nova.>"']
    assert re.search(r"imports\s*:.*subject\s*:\s*\$NOVA_HUB_EVIDENCE_SUBJECT", code)


def test_private_key_files_are_written_under_a_closed_umask() -> None:
    blocks = re.findall(r"```bash\n(.*?)```", README.read_text(), flags=re.S)
    writing = [b for b in blocks if "admin.keys" in b and "nsc generate" in b or "-keyout" in b]
    assert len(writing) == 3
    for block in writing:
        assert block.splitlines()[0] == "umask 077", block


def test_the_default_hub_address_is_the_leaf_node_listener() -> None:
    assert (
        'NOVAFABRIC_HUB_ADDRESS="${NOVAFABRIC_HUB_ADDRESS:-localhost:7422}"' in PROLOG.read_text()
    )
    assert "default('localhost:7422')" in PLAYBOOK.read_text()
    for path in (PROLOG, PLAYBOOK, README):
        assert "localhost:4222" not in path.read_text(), path.name


def test_no_document_tells_a_node_to_dial_the_client_port() -> None:
    assert "nats://nats-hub:4222" not in MIGRATION_DOC.read_text()


def test_the_guide_requires_a_release_without_the_known_faults() -> None:
    """2.10.29 and 2.11.15 delivered a leaf node's publish outside its permission
    (README section 1), and later releases below this one have published advisories."""
    assert re.search(r"^\| NATS Server \| 2\.14\.10 \|", README.read_text(), flags=re.M)
    assert "2.11 or later" not in README.read_text()


def test_the_hub_acknowledges_only_what_is_on_a_disk_that_stays() -> None:
    code = _code(HUB_TEMPLATE.read_text())
    assert re.search(r"^\s*sync_interval: always$", code, flags=re.M)
    store = re.search(r'store_dir: "([^"]+)"', code)
    assert store and not store.group(1).startswith("/tmp")


def test_the_hub_domain_is_the_one_the_forwarder_expects() -> None:
    publisher = (REPO / "collector" / "internal" / "forwarder" / "nats_publisher.go").read_text()
    expected = re.search(r'DefaultHubDomain = "([^"]+)"', publisher)
    assert expected
    assert re.search(
        rf"^\s*domain: {expected.group(1)}$", _code(HUB_TEMPLATE.read_text()), flags=re.M
    )


def test_the_ca_command_gives_the_certificate_a_key_usage() -> None:
    """Python 3.13 and later refuse a CA certificate without one."""
    joined = re.sub(r"\\\n\s*", " ", README.read_text())
    ca = [line for line in joined.splitlines() if "openssl req -x509" in line]
    assert ca and all("keyUsage=critical,keyCertSign,cRLSign" in line for line in ca)


def test_the_upgrade_saves_a_leaf_nodes_stream_before_its_store_goes() -> None:
    """An earlier forwarder deleted a spooled event once the leaf's own stream had
    it, so that stream may hold the only copy."""
    text = " ".join(README.read_text().split())
    upgrade = text.split("### 2f.", 1)[1].split("**Rolling back.**", 1)[0]
    backup = upgrade.index("nats --server nats://127.0.0.1:4222 stream backup NOVA_EVIDENCE")
    assert backup < upgrade.index("remove any `jetstream` block")
    assert "only copy" in upgrade and "-sd <store_dir>" in upgrade


@pytest.mark.parametrize(
    "path",
    [
        pytest.param(README, id="README"),
        pytest.param(
            REPO / "THREAT_MODEL.md",
            id="threats",
            marks=pytest.mark.skipif(
                not (REPO / "THREAT_MODEL.md").exists(),
                reason="THREAT_MODEL.md is not part of the public tree",
            ),
        ),
    ],
)
def test_the_documents_do_not_say_the_required_release_stops_a_misdirected_ack(path: Path) -> None:
    text = " ".join(path.read_text().split())
    assert "genuine acknowledgement" in text and "on every version" in text


def test_the_guide_requires_limits_retention_and_names_who_can_read() -> None:
    """A stream with interest retention and no consumer acknowledges a publish and
    stores nothing: the forwarder would delete events that exist nowhere."""
    text = " ".join(README.read_text().split())
    assert "must use `--retention limits`" in text
    assert "acknowledges every event and stores none" in text
    left_to_you = text.split("**Left to you:**", 1)[1].split("### 2d.", 1)[0]
    assert "Read access" in left_to_you


def test_the_guide_shuts_a_node_out_by_restarting_not_reloading() -> None:
    text = " ".join(README.read_text().split())
    assert "restart the hub" in text
    assert "a reload does not close" in text


def test_the_guide_says_novafabric_clients_cannot_use_the_client_port() -> None:
    for path in (README, REPO / "docs" / "collector-reference.md", MIGRATION_DOC):
        assert "no option for an NKey" in " ".join(path.read_text().split()), path.name


# --- NKeys and certificates ---------------------------------------------------


def _crc16(data: bytes) -> int:
    crc = 0
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021 if crc & 0x8000 else crc << 1) & 0xFFFF
    return crc


def _b32(payload: bytes) -> str:
    return base64.b32encode(payload + _crc16(payload).to_bytes(2, "little")).decode().rstrip("=")


@dataclass(frozen=True)
class NKey:
    key: Ed25519PrivateKey

    @classmethod
    def new(cls) -> NKey:
        return cls(Ed25519PrivateKey.generate())

    @property
    def public(self) -> str:
        raw = self.key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        return _b32(bytes([20 << 3]) + raw)  # "U…": a user key

    @property
    def seed(self) -> str:
        raw = self.key.private_bytes(
            serialization.Encoding.Raw,
            serialization.PrivateFormat.Raw,
            serialization.NoEncryption(),
        )
        user = 20 << 3
        return _b32(bytes([(18 << 3) | (user >> 5), (user & 31) << 3]) + raw)  # "SU…"

    def sign(self, nonce: str) -> str:
        return base64.urlsafe_b64encode(self.key.sign(nonce.encode())).decode().rstrip("=")


def _write_pair(directory: Path, name: str, cert: x509.Certificate, key: Any) -> None:
    pem = serialization.Encoding.PEM
    (directory / f"{name}.crt").write_bytes(cert.public_bytes(pem))
    (directory / f"{name}.key").write_bytes(
        key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )


@dataclass
class Authority:
    """A throwaway CA."""

    name: str = "test-ca"
    key: Any = field(default_factory=lambda: ec.generate_private_key(ec.SECP256R1()))

    def _cert(self, subject: str, key: Any, extensions: list[tuple[Any, bool]]) -> x509.Certificate:
        now = dt.datetime.now(dt.timezone.utc)
        builder = (
            x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, subject)]))
            .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, self.name)]))
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=5))
            .not_valid_after(now + dt.timedelta(days=1))
        )
        for value, critical in extensions:
            builder = builder.add_extension(value, critical=critical)
        return builder.sign(self.key, hashes.SHA256())

    def write_ca(self, directory: Path) -> Path:
        directory.mkdir(parents=True, exist_ok=True)
        usage = x509.KeyUsage(False, False, False, False, False, True, True, False, False)
        cert = self._cert(
            self.name,
            self.key,
            [
                (x509.BasicConstraints(ca=True, path_length=0), True),
                (usage, True),
                (x509.SubjectKeyIdentifier.from_public_key(self.key.public_key()), False),
            ],
        )
        path = directory / "ca.crt"
        path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        return path

    def issue(
        self, directory: Path, name: str, subject: str, usage: Any, names: list[x509.GeneralName]
    ) -> None:
        key = ec.generate_private_key(ec.SECP256R1())
        extensions: list[tuple[Any, bool]] = [
            (x509.BasicConstraints(ca=False, path_length=None), True),
            (x509.ExtendedKeyUsage([usage]), False),
            (x509.AuthorityKeyIdentifier.from_issuer_public_key(self.key.public_key()), False),
        ]
        if names:
            extensions.append((x509.SubjectAlternativeName(names), False))
        directory.mkdir(parents=True, exist_ok=True)
        _write_pair(directory, name, self._cert(subject, key, extensions), key)

    def issue_hub(self, directory: Path) -> None:
        """For localhost, 127.0.0.1 and nova-hub."""
        names: list[x509.GeneralName] = [
            x509.DNSName("localhost"),
            x509.DNSName("nova-hub"),
            x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
        ]
        self.issue(directory, "hub", "nova-hub", ExtendedKeyUsageOID.SERVER_AUTH, names)

    def issue_local(self, directory: Path) -> None:
        """The certificate of a leaf node's local listener, for this node only."""
        names: list[x509.GeneralName] = [
            x509.DNSName("localhost"),
            x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
        ]
        self.issue(directory, "local", "nova-leaf-local", ExtendedKeyUsageOID.SERVER_AUTH, names)

    def issue_leaf(self, directory: Path, subject: str = "nova-leaf", name: str = "leaf") -> None:
        self.issue(directory, name, subject, ExtendedKeyUsageOID.CLIENT_AUTH, [])


# --- a minimal NATS client ----------------------------------------------------


class Refused(Exception):
    """The server did not let this connection or request through."""


class Conn:
    def __init__(
        self,
        port: int,
        *,
        ca: Path | None = None,
        nkey: NKey | None = None,
        credentials: dict[str, str] | None = None,
        cert: Path | None = None,
    ) -> None:
        self.sock: socket.socket = socket.create_connection(("127.0.0.1", port), timeout=5)
        self.buf = b""
        self._sid = 0
        verb, _, body = self._line().partition(" ")
        assert verb == "INFO", verb
        self.info: dict[str, Any] = json.loads(body)
        if ca is not None:
            context = ssl.create_default_context(cafile=str(ca))
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            if cert is not None:
                context.load_cert_chain(str(cert), str(cert.with_suffix(".key")))
            self.sock = context.wrap_socket(self.sock, server_hostname="localhost")
        connect: dict[str, Any] = {
            "verbose": False,
            "pedantic": False,
            "headers": True,
            **(credentials or {}),
        }
        if nkey is not None:
            connect |= {"nkey": nkey.public, "sig": nkey.sign(self.info["nonce"])}
        self._send(f"CONNECT {json.dumps(connect)}\r\nPING\r\n".encode())
        self._until("PONG")

    def close(self) -> None:
        self.sock.close()

    def _send(self, data: bytes) -> None:
        try:
            self.sock.sendall(data)
        except OSError as exc:
            raise Refused(str(exc)) from exc

    def _fill(self) -> None:
        try:
            chunk = self.sock.recv(65536)
        except TimeoutError:
            raise
        except OSError as exc:
            raise Refused(str(exc)) from exc
        if not chunk:
            raise Refused("connection closed")
        self.buf += chunk

    def _line(self) -> str:
        while b"\r\n" not in self.buf:
            self._fill()
        line, self.buf = self.buf.split(b"\r\n", 1)
        return line.decode(errors="replace")

    def _until(self, wanted: str) -> str:
        while True:
            line = self._line()
            if line == "PING":
                self._send(b"PONG\r\n")
            elif line.startswith("-ERR"):
                raise Refused(line)
            elif line.split(" ", 1)[0] == wanted:
                return line

    def subscribe(self, subject: str) -> None:
        # Counted, not random: the server ignores a second SUB with a used id, and
        # a connection that reads thousands of messages would draw one twice.
        self._sid += 1
        self._send(f"SUB {subject} {self._sid}\r\nPING\r\n".encode())
        self._until("PONG")

    def publish(self, subject: str, payload: bytes, reply: str = "") -> None:
        head = " ".join(p for p in ("PUB", subject, reply, str(len(payload))) if p)
        self._send(head.encode() + b"\r\n" + payload + b"\r\nPING\r\n")
        self._until("PONG")

    def message(self, timeout: float) -> bytes | None:
        """The next delivered payload, or None if nothing arrives in *timeout* seconds.

        A message that crossed accounts arrives as ``HMSG``: the server adds a header.
        """
        self.sock.settimeout(timeout)
        try:
            line = self._line()
            while not line.startswith(("MSG ", "HMSG ")):
                if line == "PING":
                    self._send(b"PONG\r\n")
                elif line.startswith("-ERR"):
                    raise Refused(line)
                line = self._line()
            fields = line.split()
            size = int(fields[-1])
            skip = int(fields[-2]) if fields[0] == "HMSG" else 0
            while len(self.buf) < size + 2:
                self._fill()
        except TimeoutError:
            return None
        finally:
            self.sock.settimeout(5)
        payload, self.buf = self.buf[skip:size], self.buf[size + 2 :]
        return payload

    def request(
        self, subject: str, payload: bytes = b"", timeout: float = 3.0
    ) -> dict[str, Any] | None:
        reply = f"_INBOX.{uuid.uuid4().hex}"
        self.subscribe(reply)
        self._send(f"PUB {subject} {reply} {len(payload)}\r\n".encode() + payload + b"\r\n")
        answer = self.message(timeout)
        return None if answer is None else json.loads(answer)

    def request_with_id(
        self, subject: str, payload: bytes, message_id: str
    ) -> dict[str, Any] | None:
        """A publish with a ``Nats-Msg-Id`` header, returning the acknowledgement."""
        reply = f"_INBOX.{uuid.uuid4().hex}"
        self.subscribe(reply)
        headers = f"NATS/1.0\r\nNats-Msg-Id: {message_id}\r\n\r\n".encode()
        head = f"HPUB {subject} {reply} {len(headers)} {len(headers) + len(payload)}\r\n"
        self._send(head.encode() + headers + payload + b"\r\n")
        answer = self.message(3.0)
        return None if answer is None else json.loads(answer)


class RawLeaf(Conn):
    """The leaf node protocol spoken directly, with no local permission filter."""

    def __init__(self, port: int, *, ca: Path, cert: Path, is_hub: bool = False) -> None:
        self.received: list[tuple[str, bytes]] = []
        super().__init__(port, ca=ca, cert=cert, credentials={"is_hub": True} if is_hub else None)

    def _line(self) -> str:
        """The next protocol line; delivered messages are collected on the way."""
        line = super()._line()
        while line.split(" ", 1)[0] in ("LMSG", "HMSG"):
            subject, size = line.split()[1], int(line.split()[-1])
            while len(self.buf) < size + 2:
                self._fill()
            self.received.append((subject, self.buf[:size]))
            self.buf = self.buf[size + 2 :]
            line = super()._line()
        return line

    def subscribe(self, subject: str) -> None:
        self._send(f"LS+ {subject}\r\nPING\r\n".encode())
        self._until("PONG")

    def publish(self, subject: str, payload: bytes, reply: str = "") -> None:
        head = " ".join(p for p in ("LMSG", subject, reply, str(len(payload))) if p)
        self._send(head.encode() + b"\r\n" + payload + b"\r\nPING\r\n")
        self._until("PONG")

    def drain(self, settle: float = 1.5) -> list[tuple[str, bytes]]:
        time.sleep(settle)
        self._send(b"PING\r\n")
        self._until("PONG")
        return self.received


# --- containers ---------------------------------------------------------------


def _docker(
    *args: str, check: bool = True, timeout: int = 120, image: str | None = None
) -> subprocess.CompletedProcess[str]:
    return run_docker(*args, check=check, timeout=timeout, image=image)


@dataclass
class Docker:
    network: str
    containers: list[str] = field(default_factory=list)

    def start(
        self,
        config_dir: Path,
        config: str,
        env: dict[str, str],
        ports: tuple[int, ...] = (),
        alias: str = "",
        image: str = "",
    ) -> str:
        name = f"{PREFIX}-{uuid.uuid4().hex[:10]}"
        args = ["run", "-d", "--name", name, "--network", self.network]
        if alias:
            args += ["--network-alias", alias]
        for port in ports:
            args += ["-p", f"127.0.0.1:0:{port}"]
        for key, value in env.items():
            args += ["-e", f"{key}={value}"]
        image = image or NATS_IMAGE
        args += ["-v", f"{config_dir}:/etc/nats:ro", image]
        self.containers.append(name)
        _docker(*args, "nats-server", "-c", f"/etc/nats/{config}", image=image)
        return name

    def remove_one(self, name: str) -> None:
        _docker("rm", "-f", name, check=False)

    def logs(self, name: str) -> str:
        result = _docker("logs", name, check=False)
        return result.stdout + result.stderr

    def running(self, name: str) -> bool:
        return _docker("inspect", "-f", "{{.State.Running}}", name).stdout.strip() == "true"

    def wait_for(self, name: str, text: str, timeout: float = 20.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if text in self.logs(name):
                return
            assert self.running(name), self.logs(name)
            time.sleep(0.2)
        raise AssertionError(f"{text!r} never logged:\n{self.logs(name)}")

    def port(self, name: str, port: int) -> int:
        return int(_docker("port", name, str(port)).stdout.splitlines()[0].rsplit(":", 1)[1])

    def remove(self) -> None:
        for name in self.containers:
            _docker("rm", "-f", "-v", name, check=False)
        _docker("network", "rm", self.network, check=False)


@pytest.fixture(scope="module")
def nats_docker() -> Iterator[Docker]:
    """A private Docker network for hub and leaf containers (container tier)."""
    if shutil.which("docker") is None:
        pytest.skip("docker CLI not available")
    if _docker("info", check=False, timeout=60).returncode != 0:
        pytest.skip("docker daemon not reachable")
    skip_if_image_rate_limited(NATS_IMAGE)
    docker = Docker(network=f"{PREFIX}-{uuid.uuid4().hex[:10]}")
    _docker("network", "create", docker.network)
    try:
        yield docker
    finally:
        docker.remove()


def _hub_env(admin: NKey) -> dict[str, str]:
    return {
        "NOVA_HUB_SERVER_NAME": "nova-hub-c1",
        "NOVA_HUB_EVIDENCE_SUBJECT": SUBJECT,
        "NOVA_HUB_ADMIN_NKEY": admin.public,
    }


def _hub_dir(root: Path, *, exposed: bool, authority: Authority | None = None) -> Path:
    directory = root / "hub"
    directory.mkdir()
    text = HUB_TEMPLATE.read_text()
    if exposed:
        text = text.replace('"127.0.0.1:4222"', '"0.0.0.0:4222"')
        text = text.replace('"127.0.0.1:7422"', '"0.0.0.0:7422"')
    (directory / "nova-hub.conf").write_text(text)
    authority = authority or Authority()
    authority.write_ca(directory / "tls")
    authority.issue_hub(directory / "tls")
    return directory


def test_the_shipped_hub_listens_on_loopback_only(nats_docker: Docker, tmp_path: Path) -> None:
    conf = _hub_dir(tmp_path, exposed=False)
    hub = nats_docker.start(conf, "nova-hub.conf", _hub_env(NKey.new()))
    nats_docker.wait_for(hub, "Server is ready")
    listening = re.findall(r"Listening for \w+ connections on (\S+)", nats_docker.logs(hub))
    assert sorted(listening) == ["127.0.0.1:4222", "127.0.0.1:7422"]


def _assert_refuses_to_start(docker: Docker, conf: Path, env: dict[str, str]) -> str:
    name = docker.start(conf, "nova-hub.conf", env)
    code = int(_docker("wait", name, timeout=30).stdout.strip())
    logs = docker.logs(name)
    assert code != 0, logs
    assert "Server is ready" not in logs
    return logs


@pytest.mark.parametrize("variable", REQUIRED)
@pytest.mark.parametrize("state", ["unset", "empty"])
def test_the_hub_does_not_start_without_a_variable(
    nats_docker: Docker, tmp_path: Path, variable: str, state: str
) -> None:
    env = _hub_env(NKey.new())
    if state == "unset":
        del env[variable]
    else:
        env[variable] = ""
    _assert_refuses_to_start(nats_docker, _hub_dir(tmp_path, exposed=False), env)


@pytest.mark.parametrize("missing", ["hub.crt", "hub.key", "ca.crt"])
def test_the_hub_does_not_start_without_a_certificate_file(
    nats_docker: Docker, tmp_path: Path, missing: str
) -> None:
    conf = _hub_dir(tmp_path, exposed=False)
    (conf / "tls" / missing).unlink()
    logs = _assert_refuses_to_start(nats_docker, conf, _hub_env(NKey.new()))
    assert missing in logs


@dataclass
class Hub:
    admin_key: NKey
    authority: Authority
    certs: Path
    client_port: int
    leafnode_port: int
    leaf_client_port: int = 0

    @property
    def ca(self) -> Path:
        return self.certs / "ca.crt"

    def leaf_conn(self) -> Conn:
        """A local client of the leaf node, as the forwarder is one."""
        login = {"user": LEAF_LOCAL_USER, "pass": LEAF_LOCAL_PASSWORD}
        return Conn(self.leaf_client_port, ca=self.ca, credentials=login)

    def admin(self) -> Conn:
        return Conn(self.client_port, ca=self.ca, nkey=self.admin_key)

    def api(self, subject: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        conn = self.admin()
        try:
            body = b"" if payload is None else json.dumps(payload).encode()
            answer = conn.request(f"$JS.API.{subject}", body)
        finally:
            conn.close()
        assert answer is not None, subject
        return answer

    def stored(self) -> int:
        return int(self.state()["messages"])

    def state(self) -> dict[str, Any]:
        info = self.api(f"STREAM.INFO.{STREAM}")
        assert "state" in info, f"the evidence stream is gone: {info.get('error')}"
        state: dict[str, Any] = info["state"]
        return state


def _publish_until_acked(leaf: Conn, subject: str, payload: bytes) -> dict[str, Any]:
    """The hub stream's interest takes a moment to reach a new leaf node."""
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        ack = leaf.request(subject, payload, timeout=1.0)
        if ack is not None and "stream" in ack:
            return ack
        time.sleep(0.2)
    raise AssertionError("the hub never acknowledged the publish from the leaf node")


LEAF_LOCAL_USER = "nova-forwarder"
# A test value, made the way the guide says: a letter first, then 64 hex digits.
LEAF_LOCAL_PASSWORD = "nf" + secrets.token_hex(32)


def _start_leaf(docker: Docker, root: Path, authority: Authority, node: str) -> int:
    """A leaf node from the shipped template; returns its local client port."""
    directory = root / node
    authority.write_ca(directory / "tls")
    authority.issue_leaf(directory / "tls")
    authority.issue_local(directory / "tls")
    text = LEAF_TEMPLATE.read_text()
    for name, value in {
        "ClusterID": "c1",
        "NodeID": node,
        "JobID": "42",
        "HubAddress": "nova-hub:7422",
        "StoreDir": "/tmp/spool",
    }.items():
        text = text.replace("{{." + name + "}}", value)
    text = text.replace('"127.0.0.1:4222"', '"0.0.0.0:4222"')
    (directory / "leaf.conf").write_text(text)
    leaf = docker.start(
        directory, "leaf.conf", {"NOVA_LEAF_PASSWORD": LEAF_LOCAL_PASSWORD}, ports=(4222,)
    )
    docker.wait_for(leaf, "Server is ready")
    return docker.port(leaf, 4222)


@pytest.fixture(scope="module")
def exposed_hub(nats_docker: Docker, tmp_path_factory: pytest.TempPathFactory) -> Hub:
    """The shipped hub opened to the network, its stream, and one shipped leaf node."""
    root = tmp_path_factory.mktemp("exposed")
    admin_key, authority = NKey.new(), Authority()
    hub_dir = _hub_dir(root, exposed=True, authority=authority)
    hub = nats_docker.start(
        hub_dir, "nova-hub.conf", _hub_env(admin_key), ports=(4222, 7422), alias="nova-hub"
    )
    nats_docker.wait_for(hub, "Server is ready")
    state = Hub(
        admin_key=admin_key,
        authority=authority,
        certs=hub_dir / "tls",
        client_port=nats_docker.port(hub, 4222),
        leafnode_port=nats_docker.port(hub, 7422),
    )
    created = state.api(
        f"STREAM.CREATE.{STREAM}",
        {"name": STREAM, "subjects": [SUBJECT], "storage": "file", "retention": "limits"},
    )
    assert "error" not in created, created
    state.leaf_client_port = _start_leaf(nats_docker, root, authority, "node01")
    return state


def test_an_anonymous_client_is_refused(exposed_hub: Hub) -> None:
    with pytest.raises(Refused, match="Authorization Violation"):
        Conn(exposed_hub.client_port, ca=exposed_hub.ca)


def test_an_anonymous_leaf_node_is_refused(exposed_hub: Hub) -> None:
    with pytest.raises(Refused):
        Conn(exposed_hub.leafnode_port, ca=exposed_hub.ca)


@pytest.mark.parametrize(
    "credentials",
    [{}, {"user": LEAF_USER}, {"user": "nova-admin", "pass": ""}],
    ids=["none", "leaf-user-name", "guess"],
)
def test_a_certificate_with_another_name_does_not_make_a_leaf_node(
    exposed_hub: Hub, tmp_path: Path, credentials: dict[str, str]
) -> None:
    """The CA's signature alone is not enough, and there is no anonymous fallback."""
    exposed_hub.authority.issue_leaf(tmp_path, subject="some-other-host")
    with pytest.raises(Refused, match="Authorization Violation"):
        Conn(
            exposed_hub.leafnode_port,
            ca=exposed_hub.ca,
            cert=tmp_path / "leaf.crt",
            credentials=credentials,
        )


def test_a_leaf_certificate_from_another_ca_is_refused(exposed_hub: Hub, tmp_path: Path) -> None:
    Authority(name="other-ca").issue_leaf(tmp_path)
    with pytest.raises(Refused):
        Conn(exposed_hub.leafnode_port, ca=exposed_hub.ca, cert=tmp_path / "leaf.crt")


@pytest.mark.parametrize(
    "credentials",
    [{"user": LEAF_USER}, {"user": LEAF_USER, "pass": ""}, {"user": "nova-admin", "pass": ""}],
    ids=["leaf-user-name", "leaf-empty-password", "guess"],
)
def test_a_user_name_is_not_a_credential_on_the_client_listener(
    exposed_hub: Hub, credentials: dict[str, str]
) -> None:
    with pytest.raises(Refused, match="Authorization Violation"):
        Conn(exposed_hub.client_port, ca=exposed_hub.ca, credentials=credentials)
    exposed_hub.authority.issue_leaf(exposed_hub.certs.parent / "stolen")
    with pytest.raises(Refused, match="Authorization Violation"):
        Conn(
            exposed_hub.client_port,
            ca=exposed_hub.ca,
            cert=exposed_hub.certs.parent / "stolen" / "leaf.crt",
            credentials=credentials,
        )


@pytest.mark.parametrize("listener", ["client_port", "leafnode_port"])
def test_an_unknown_key_is_refused(exposed_hub: Hub, tmp_path: Path, listener: str) -> None:
    exposed_hub.authority.issue_leaf(tmp_path)
    with pytest.raises(Refused, match="Authorization Violation"):
        Conn(
            getattr(exposed_hub, listener),
            ca=exposed_hub.ca,
            cert=tmp_path / "leaf.crt",
            nkey=NKey.new(),
        )


def test_the_operator_key_does_not_open_the_leaf_listener(exposed_hub: Hub, tmp_path: Path) -> None:
    exposed_hub.authority.issue_leaf(tmp_path)
    with pytest.raises(Refused, match="Authorization Violation"):
        Conn(
            exposed_hub.leafnode_port,
            ca=exposed_hub.ca,
            cert=tmp_path / "leaf.crt",
            nkey=exposed_hub.admin_key,
        )


@pytest.mark.parametrize("listener", ["client_port", "leafnode_port"])
def test_a_plaintext_connection_is_refused(exposed_hub: Hub, listener: str) -> None:
    with pytest.raises((Refused, TimeoutError)):
        Conn(getattr(exposed_hub, listener), nkey=exposed_hub.admin_key)


def test_an_event_published_on_a_leaf_node_is_stored_on_the_hub(exposed_hub: Hub) -> None:
    before = exposed_hub.stored()
    leaf = exposed_hub.leaf_conn()
    try:
        ack = _publish_until_acked(leaf, "nova.c1.42.events", uuid.uuid4().bytes)
    finally:
        leaf.close()
    assert ack["stream"] == STREAM
    assert exposed_hub.stored() == before + 1


@pytest.fixture(scope="module")
def stolen_cert(exposed_hub: Hub) -> Path:
    """A valid leaf certificate in hostile hands."""
    directory = exposed_hub.certs.parent / "hostile"
    exposed_hub.authority.issue_leaf(directory)
    return directory / "leaf.crt"


def _hostile_publish(
    hub: Hub, cert: Path, subject: str, payload: bytes = b"", reply: str = "", is_hub: bool = False
) -> None:
    node = RawLeaf(hub.leafnode_port, ca=hub.ca, cert=cert, is_hub=is_hub)
    try:
        with contextlib.suppress(Refused):  # newer servers refuse some of these here
            node.publish(subject, payload, reply)
    finally:
        node.close()


def _seed(hub: Hub, cert: Path, is_hub: bool) -> None:
    """Control: the raw leaf really is a leaf node whose events get stored."""
    before = hub.stored()
    for _ in range(3):
        _hostile_publish(hub, cert, "nova.c1.9.events", b"seed", is_hub=is_hub)
    time.sleep(0.5)
    assert hub.stored() == before + 3


AS_HUB = pytest.mark.parametrize("is_hub", [False, True], ids=["as-leaf", "claims-to-be-a-hub"])


@AS_HUB
def test_a_hostile_leaf_node_cannot_call_the_jetstream_api(
    exposed_hub: Hub, stolen_cert: Path, is_hub: bool
) -> None:
    _seed(exposed_hub, stolen_cert, is_hub)
    before = exposed_hub.state()
    for operation in ("PURGE", "DELETE"):
        _hostile_publish(
            exposed_hub, stolen_cert, f"$JS.API.STREAM.{operation}.{STREAM}", is_hub=is_hub
        )
    time.sleep(1.0)
    after = exposed_hub.state()  # fails if the stream was deleted
    assert after["first_seq"] == before["first_seq"], "purged"
    assert after["messages"] == before["messages"]


@AS_HUB
def test_a_hostile_reply_subject_does_not_purge_the_stream(
    exposed_hub: Hub, stolen_cert: Path, is_hub: bool
) -> None:
    """The server itself publishes the acknowledgement to the reply subject."""
    _seed(exposed_hub, stolen_cert, is_hub)
    before = exposed_hub.state()
    _hostile_publish(
        exposed_hub,
        stolen_cert,
        "nova.c1.9.events",
        b"x",
        reply=f"$JS.API.STREAM.PURGE.{STREAM}",
        is_hub=is_hub,
    )
    time.sleep(1.0)
    assert exposed_hub.state()["first_seq"] == before["first_seq"], "purged"


@AS_HUB
def test_what_a_hostile_leaf_node_publishes_outside_its_subject_does_not_reach_the_operator(
    exposed_hub: Hub, stolen_cert: Path, is_hub: bool
) -> None:
    marker, control = uuid.uuid4().hex.encode(), uuid.uuid4().hex.encode()
    operator = exposed_hub.admin()
    try:
        operator.subscribe(">")
        for subject in ("other.outside", "nova.c2.1.events", "_INBOX.forged", "$JS.EVENT.forged"):
            _hostile_publish(exposed_hub, stolen_cert, subject, marker, is_hub=is_hub)
        _hostile_publish(exposed_hub, stolen_cert, "nova.c1.9.events", control, is_hub=is_hub)
        while (seen := operator.message(timeout=5.0)) != control:
            assert seen is not None, "the control event never arrived"
            assert seen != marker
    finally:
        operator.close()


@AS_HUB
def test_a_hostile_leaf_node_is_delivered_nothing_but_acknowledgements(
    exposed_hub: Hub, stolen_cert: Path, is_hub: bool
) -> None:
    """Another node's events and the operator's replies stay out of reach; its
    acknowledgements (``_INBOX.>``: a stream name, a sequence number and the hub's
    constant domain) do not."""
    snoop = RawLeaf(exposed_hub.leafnode_port, ca=exposed_hub.ca, cert=stolen_cert, is_hub=is_hub)
    node = exposed_hub.leaf_conn()
    try:
        for subject in ("nova.>", "nova.c1.>", "$JS.>", "_INBOX.>", ">"):
            snoop.subscribe(subject)
        seq = _publish_until_acked(node, "nova.c1.42.events", b"evidence")["seq"]
        answer = exposed_hub.api(f"STREAM.MSG.GET.{STREAM}", {"seq": seq})
        assert base64.b64decode(answer["message"]["data"]) == b"evidence"
        assert "hdrs" not in answer["message"], "crossing accounts must not rewrite the event"
        received = snoop.drain()
    finally:
        snoop.close()
        node.close()
    assert received, "control: the other node's acknowledgement is visible"
    for subject, payload in received:
        assert subject.startswith("_INBOX."), subject
        ack = json.loads(payload)
        assert set(ack) <= {"stream", "seq", "duplicate", "domain"}, payload
        assert ack.get("domain") == "nova-hub", payload


def test_a_node_can_have_the_hubs_acknowledgement_sent_to_another_nodes_reply_subject(
    exposed_hub: Hub, stolen_cert: Path
) -> None:
    """A limit the guide states, on the required release too. A publisher names its
    own reply subject, and the stream's genuine acknowledgement goes there. If
    this starts failing, the server or the config closed it: update the guide."""
    other = RawLeaf(exposed_hub.leafnode_port, ca=exposed_hub.ca, cert=stolen_cert)
    node = exposed_hub.leaf_conn()
    try:
        _publish_until_acked(node, "nova.c1.42.events", b"mine")
        node.subscribe("_INBOX.pending.publish")
        other.publish("nova.c1.43.events", b"not mine", reply="_INBOX.pending.publish")
        received = node.message(3.0)
    finally:
        other.close()
        node.close()
    assert received is not None
    ack = json.loads(received)
    assert (ack["stream"], ack["domain"]) == (STREAM, "nova-hub")


@pytest.mark.parametrize("subject", [">", "*.>", "$JS.>", "evidence.>"])
def test_the_hub_does_not_start_with_an_evidence_subject_outside_nova(
    nats_docker: Docker, tmp_path: Path, subject: str
) -> None:
    env = _hub_env(NKey.new()) | {"NOVA_HUB_EVIDENCE_SUBJECT": subject}
    _assert_refuses_to_start(nats_docker, _hub_dir(tmp_path, exposed=False), env)


@pytest.mark.parametrize(
    ("image", "delivered"),
    [(UNPATCHED_IMAGE, True), (PATCHED_IMAGE, False), (HUB_MINIMUM_IMAGE, False)],
    ids=["2.11.15-does", "2.11.16-does-not", "required-release-does-not"],
)
def test_whether_a_node_can_publish_into_another_nodes_reply_inbox(
    nats_docker: Docker, tmp_path: Path, image: str, delivered: bool
) -> None:
    """Why "2.11 or later" was not enough. The 2.11.15 case is the control: it
    shows the receiving node is reachable, so the other results are refusals."""
    skip_if_image_rate_limited(image)
    authority = Authority()
    hub_dir = _hub_dir(tmp_path, exposed=True, authority=authority)
    name = nats_docker.start(
        hub_dir, "nova-hub.conf", _hub_env(NKey.new()), ports=(7422,), image=image
    )
    nats_docker.wait_for(name, "Server is ready")
    authority.issue_leaf(tmp_path / "node")
    ca, cert = hub_dir / "tls" / "ca.crt", tmp_path / "node" / "leaf.crt"
    port = nats_docker.port(name, 7422)
    receiver, sender = RawLeaf(port, ca=ca, cert=cert), RawLeaf(port, ca=ca, cert=cert)
    inbox = f"_INBOX.{uuid.uuid4().hex}"
    try:
        receiver.subscribe(inbox)
        with contextlib.suppress(Refused):
            sender.publish(inbox, b"not from the hub")
        assert ((inbox, b"not from the hub") in receiver.drain()) is delivered
    finally:
        receiver.close()
        sender.close()
        nats_docker.remove_one(name)


def test_a_redelivered_event_is_still_stored_once(exposed_hub: Hub) -> None:
    """The spool forwarder relies on JetStream's Nats-Msg-Id deduplication."""
    leaf = exposed_hub.leaf_conn()
    try:
        _publish_until_acked(leaf, "nova.c1.42.events", b"warm-up")
        before = exposed_hub.stored()
        message_id = uuid.uuid4().hex
        first = leaf.request_with_id("nova.c1.42.events", b"once", message_id)
        second = leaf.request_with_id("nova.c1.42.events", b"once", message_id)
    finally:
        leaf.close()
    assert first is not None and second is not None
    assert second.get("duplicate") is True
    assert exposed_hub.stored() == before + 1
