"""Guards for the by-hand check of the role's nginx site (deploy/ansible/ci/proxy_check.py).

The check needs Docker, so it does not run here. These tests keep its own parts honest: the
image stays pinned, it renders the role's real template and defaults, and its upload bodies
have the exact size it reports.
"""

from __future__ import annotations

import importlib.util
import re
import zipfile
from pathlib import Path
from types import ModuleType

from novafabric.server.config import IngestConfig, ServerConfig

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "deploy" / "ansible" / "ci" / "proxy_check.py"


def _script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("nova_proxy_check", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_nginx_image_is_pinned_by_tag_and_digest() -> None:
    assert re.fullmatch(r"nginx:[0-9][\w.-]*@sha256:[0-9a-f]{64}", _script().NGINX_IMAGE)


def test_it_renders_the_role_s_own_site() -> None:
    site = _script().render_site(novafabric_proxy_server_name="a.example", novafabric_port=7001)
    assert "server_name a.example;" in site
    assert "proxy_pass http://127.0.0.1:7001;" in site
    assert "client_max_body_size 257m;" in site  # from the role's defaults


def test_it_tests_the_server_s_real_upload_limit() -> None:
    assert _script().UPLOAD_LIMIT == IngestConfig().max_upload_bytes


def test_its_server_config_is_accepted() -> None:
    config = ServerConfig(**_script().server_config(7001))
    assert config.host == "127.0.0.1" and config.rate_limits.enabled


def test_an_upload_body_has_the_exact_size_and_holds_a_capsule(tmp_path: Path) -> None:
    script, body = _script(), tmp_path / "body.bin"
    script.capsule_body("run-a", 3_000_001, body)
    assert body.stat().st_size == 3_000_001
    assert list(tmp_path.iterdir()) == [body]
    start = body.read_bytes().index(b"PK")
    archive = tmp_path / "capsule.zip"
    archive.write_bytes(body.read_bytes()[start : -len(f"\r\n--{script.BOUNDARY}--\r\n")])
    with zipfile.ZipFile(archive) as z:
        assert z.testzip() is None
        assert "run_id: run-a" in z.read("capsule.yaml").decode()
