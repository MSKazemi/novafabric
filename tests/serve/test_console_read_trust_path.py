"""``trust-path verify`` as a console read: the caller pins the anchors, as PEM text.

The command takes each anchor as a key file. The server is never given a path: the text of
a public key comes in the request, the run is named by its id, and the answer is what
``nova trust-path verify --json`` prints for the same pins.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from cryptography.hazmat.primitives.asymmetric import ec, rsa  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import (  # noqa: E402
    Ed25519PrivateKey,
)
from cryptography.hazmat.primitives.serialization import (  # noqa: E402
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)
from fastapi.testclient import TestClient  # noqa: E402
from typer.testing import CliRunner  # noqa: E402

from novafabric.cli.trust_path import trust_path_app  # noqa: E402
from novafabric.federation.trust_path import PinnedAnchor, key_digest, sign_hop  # noqa: E402
from novafabric.serve import token_store  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "t" * 32
RUN = "01HZZZZZZZZZZZZZZZZZZZZZZA"
ROUTE = "/api/console/read/trust-path-verify"
#: Never in an answer: it is only in a capsule outside the capsule directory.
SECRET = "outside-4b81d0"

ROOT_KEY = Ed25519PrivateKey.from_private_bytes(b"\x02" * 32)
MIDDLE_KEY = ec.generate_private_key(ec.SECP256R1())
LEAF_KEY = Ed25519PrivateKey.from_private_bytes(b"\x03" * 32)


def _pem(key: Any) -> str:
    return str(
        key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo).decode()
    )


ROOT_PIN = {"org": "org:a", "public_key": _pem(ROOT_KEY)}


def _hops(max_path_length: int | None = None) -> list[dict[str, Any]]:
    """org:a vouches for org:b, which vouches for org:c."""
    anchor = PinnedAnchor.from_public_key("org:a", ROOT_KEY.public_key()).digest
    first = sign_hop(
        ROOT_KEY,
        from_org="org:a",
        to_org="org:b",
        subject_public_key=MIDDLE_KEY.public_key(),
        anchor_digest=anchor,
        max_path_length=max_path_length,
    )
    second = sign_hop(
        MIDDLE_KEY,
        from_org="org:b",
        to_org="org:c",
        subject_public_key=LEAF_KEY.public_key(),
        anchor_digest=anchor,
    )
    return [hop.model_dump(exclude_none=True) for hop in (first, second)]


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    home = tmp_path / "home"
    (home / "capsules").mkdir(parents=True)
    for name in (
        "NOVAFABRIC_CAPSULE_DIR",
        "NOVAFABRIC_SERVE_TENANCY",
        "NOVAFABRIC_DB_PATH",
        "NOVAFABRIC_SERVE_PATH_ROOTS",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "config"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home / "nova"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(home / "nova" / "audit.jsonl"))
    yield home


def _run(directory: Path, path: Any = None, **fields: Any) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, Any] = {"run_id": RUN, **fields}
    if path is not None:
        manifest["facets"] = {"federation": {"schema_version": "0.1.0", "trust_path": path}}
    (directory / "capsule.yaml").write_text(json.dumps(manifest), encoding="utf-8")
    return directory


def _client(home: Path, scope: str | None = None) -> TestClient:
    app = create_app(token=TOKEN, capsule_dir=home / "capsules", console_read_enabled=True)
    secret = TOKEN
    if scope is not None:
        secret = f"issued-{scope}-" + "k" * 20
        token_store.issue(f"test-{scope}", secret, scope)
    return TestClient(
        app,
        base_url="http://127.0.0.1",
        headers={"Authorization": f"Bearer {secret}"},
        raise_server_exceptions=False,
    )


def _printed(run: Path, tmp_path: Path, pins: list[dict[str, str]], *more: str) -> Any:
    """What the command prints for the same pins, given to it as key files."""
    arguments = ["verify", "--capsule", str(run), "--json", *more]
    for number, pin in enumerate(pins):
        key = tmp_path / f"anchor-{number}.pem"
        key.write_text(pin["public_key"], encoding="utf-8")
        arguments += ["--anchor", f"{pin['org']}={key}"]
    result = CliRunner().invoke(trust_path_app, arguments)
    assert result.exit_code in (0, 1), result.output
    return json.loads(result.stdout)


def _assert_as_the_command(
    home: Path,
    tmp_path: Path,
    run: Path,
    params: dict[str, Any],
    *more: str,
) -> dict[str, Any]:
    response = _client(home).post(ROUTE, json={"run_id": RUN, "anchors": [ROOT_PIN], **params})

    assert response.status_code == 200, response.text
    result: dict[str, Any] = response.json()["result"]
    assert result == _printed(run, tmp_path, params.get("anchors", [ROOT_PIN]), *more)
    return result


def test_a_path_to_a_pinned_anchor_passes_as_the_command_says(
    home: Path, tmp_path: Path
) -> None:
    run = _run(home / "capsules" / RUN, _hops())

    result = _assert_as_the_command(home, tmp_path, run, {})

    assert result["path_walk_ok"] is True
    assert result["leaf_org"] == "org:c"


def test_a_p256_anchor_is_taken(home: Path, tmp_path: Path) -> None:
    anchor = PinnedAnchor.from_public_key("org:b", MIDDLE_KEY.public_key()).digest
    hop = sign_hop(
        MIDDLE_KEY,
        from_org="org:b",
        to_org="org:c",
        subject_public_key=LEAF_KEY.public_key(),
        anchor_digest=anchor,
    )
    run = _run(home / "capsules" / RUN, [hop.model_dump(exclude_none=True)])
    pins = [{"org": "org:b", "public_key": _pem(MIDDLE_KEY)}]

    assert _assert_as_the_command(home, tmp_path, run, {"anchors": pins})["path_walk_ok"] is True


@pytest.mark.parametrize(
    ("params", "options"),
    [
        ({"anchors": [{"org": "org:a", "public_key": _pem(LEAF_KEY)}]}, []),
        ({"revoked": ["org:b"]}, ["--revoked", "org:b"]),
        (
            {"revoked": [key_digest(LEAF_KEY.public_key())]},
            ["--revoked", key_digest(LEAF_KEY.public_key())],
        ),
    ],
    ids=["another-key", "revoked-org", "revoked-key"],
)
def test_a_failed_walk_is_an_answer_not_an_error(
    home: Path,
    tmp_path: Path,
    params: dict[str, Any],
    options: list[str],
) -> None:
    run = _run(home / "capsules" / RUN, _hops())

    result = _assert_as_the_command(home, tmp_path, run, params, *options)

    assert result["path_walk_ok"] is False


@pytest.mark.parametrize(
    ("params", "options", "passes"),
    [
        ({"max_depth": 1}, ["--max-depth", "1"], True),
        ({"strict_depth": True}, ["--strict-depth"], False),
    ],
)
def test_the_depth_policy_is_the_commands(
    home: Path, tmp_path: Path, params: dict[str, Any], options: list[str], passes: bool
) -> None:
    run = _run(home / "capsules" / RUN, _hops(max_path_length=0))

    result = _assert_as_the_command(home, tmp_path, run, params, *options)

    assert result["path_walk_ok"] is passes
    assert result["delegation_depth_exceeded"] is True


@pytest.mark.parametrize(
    ("path", "reason"), [(None, "no_trust_path"), ("not a list", "malformed_path")]
)
def test_a_run_without_a_usable_path_fails_closed(
    home: Path, tmp_path: Path, path: Any, reason: str
) -> None:
    run = _run(home / "capsules" / RUN, path)

    result = _assert_as_the_command(home, tmp_path, run, {})

    assert (result["path_walk_ok"], result["reason"]) == (False, reason)


def test_a_caller_below_admin_gets_the_verdict_and_no_whole_path(
    home: Path, tmp_path: Path
) -> None:
    _run(home / "capsules" / RUN, _hops())
    params = {"run_id": RUN, "anchors": [ROOT_PIN]}
    whole = _client(home).post(ROUTE, json=params).json()["result"]

    response = _client(home, "read").post(ROUTE, json=params)

    assert response.status_code == 200, response.text
    assert str(tmp_path) not in response.text
    shown = response.json()["result"]
    assert shown.pop("capsule") != whole.pop("capsule")
    assert shown == whole, "a digest or an org id of a sound path is not withheld"


def _private_pem() -> str:
    return ROOT_KEY.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()).decode()


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"anchors": []},
        {"anchors": [ROOT_PIN] * 33},
        {"anchors": ["org:a=/etc/hostname"]},
        {"anchors": [{"org": "org:a", "public_key": "/etc/hostname"}]},
        {"anchors": [{"org": "org:a", "public_key": _private_pem()}]},
        {"anchors": [{"org": "org:a", "public_key": _pem(ROOT_KEY) + _private_pem()}]},
        {
            "anchors": [
                {
                    "org": "org:a",
                    "public_key": _pem(rsa.generate_private_key(65537, 2048)),
                }
            ]
        },
        {"anchors": [{"org": "two words", "public_key": _pem(ROOT_KEY)}]},
        {"anchors": [{**ROOT_PIN, "path": "key.pem"}]},
        {"anchors": [ROOT_PIN], "max_depth": -1},
        {"anchors": [ROOT_PIN], "revoked": ["x"] * 257},
        {"anchors": [ROOT_PIN], "revoked": ["x" * 257]},
        {"anchors": [ROOT_PIN], "capsule_dir": "x"},
    ],
    ids=[
        "no-anchor", "empty", "too-many", "key-file-spec", "key-file", "private-key",
        "public-and-private", "rsa", "org-with-space", "unknown-anchor-field",
        "negative-depth", "too-many-revoked", "long-revoked", "unknown-parameter",
    ],
)  # fmt: skip
def test_a_refused_parameter_is_422_and_returns_no_private_key(
    home: Path, params: dict[str, Any]
) -> None:
    _run(home / "capsules" / RUN, _hops())

    response = _client(home).post(ROUTE, json={"run_id": RUN, **params})

    assert response.status_code == 422, response.text
    assert _private_pem().splitlines()[1] not in response.text


# ".." is refused as a path before the run is looked for, as for every run parameter.
@pytest.mark.parametrize(("run_id", "status"), [("a/b", 400), ("..", 422), ("no-such-run", 404)])
def test_a_run_is_named_by_one_id(
    home: Path, tmp_path: Path, run_id: str, status: int
) -> None:
    response = _client(home, "read").post(ROUTE, json={"run_id": run_id, "anchors": [ROOT_PIN]})

    assert response.status_code == status, response.text
    assert str(tmp_path) not in response.text


@pytest.mark.parametrize("linked", ["directory", "manifest"])
def test_a_link_out_of_the_capsule_directory_is_not_followed(
    home: Path, tmp_path: Path, linked: str
) -> None:
    outside = _run(tmp_path / "outside", _hops(), note=SECRET)
    run = home / "capsules" / RUN
    if linked == "directory":
        run.symlink_to(outside, target_is_directory=True)
    else:
        run.mkdir()
        (run / "capsule.yaml").symlink_to(outside / "capsule.yaml")

    response = _client(home, "read").post(ROUTE, json={"run_id": RUN, "anchors": [ROOT_PIN]})

    assert response.status_code == 403, response.text
    assert SECRET not in response.text
    assert str(tmp_path) not in response.text
