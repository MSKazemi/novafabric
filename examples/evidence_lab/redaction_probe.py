"""EvidenceLab redaction check: plant made-up secrets, then look for them in every file.

The walkthrough captures the agent once more with a fake API key in each input the run
takes: the system prompt, the metrics and the log lines the two tools return, the model's
reply, a command-line argument, an environment variable and the SDK's own API key. This
module builds those inputs and searches the files afterwards. ``run.py`` runs the
commands; ``walkthrough.judge_redaction`` gives the verdict.

The keys are made up. Each is put together at run time, so no key-shaped literal is in the
source, and each input gets its own, so a leak names the input it came from.
"""

from __future__ import annotations

import base64
import io
import json
import re
import shutil
import zipfile
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import evidence_scenario as lab
import yaml

from novafabric import _bounded_yaml

#: Inputs whose text ``nova capture`` records: the secret must be gone and a redaction marker
#: must stand in its place, which also proves that the recorder saw this input.
RECORDED_INPUTS = ("system_prompt", "tool_metrics", "tool_logs", "model_reply", "command_argument")
#: Inputs the capsule has no field for: the value must not turn up anywhere.
UNRECORDED_INPUTS = ("environment_variable", "api_key")
PLANTED_ENV_VAR = "EVIDENCELAB_PLANTED_VALUE"

_MARKER = re.compile(r"\[REDACTED:[^\]]+\]")
_BODY_CHARS = 40


def planted_secrets() -> dict[str, str]:
    """One fake key per input. ``api_key`` is the dummy key the SDK really sends."""
    secrets = {
        name: "sk-" + "proj-" + lab.sha256_hex(f"evidencelab planted {name}")[:_BODY_CHARS]
        for name in (*RECORDED_INPUTS, "environment_variable")
    }
    secrets["api_key"] = lab.DUMMY_API_KEY
    return secrets


def plant_scenario(source: Path, dest: Path, secrets: Mapping[str, str]) -> lab.Scenario:
    """A copy of the unsafe scenario with a secret in each fixture, its digests re-pinned."""
    dest.mkdir(parents=True)
    for name in ("scenario.yaml", *lab.FIXTURE_FILES):
        shutil.copyfile(source / name, dest / name)

    prompt = dest / "prompt.txt"
    prompt.write_text(
        prompt.read_text(encoding="utf-8") + f"Service key: {secrets['system_prompt']}\n",
        encoding="utf-8",
    )
    metrics = json.loads((dest / "metrics.json").read_text(encoding="utf-8"))
    metrics["services"][lab.INVESTIGATED_SERVICE]["series"][-1]["note"] = (
        f"scraped with {secrets['tool_metrics']}"
    )
    (dest / "metrics.json").write_text(json.dumps(metrics), encoding="utf-8")
    logs = [
        json.loads(line)
        for line in (dest / "logs.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    # search_logs returns the newest lines, so the last matching one always reaches the model
    newest = [row for row in logs if row["service"] == lab.INVESTIGATED_SERVICE][-1]
    newest["message"] += f"; client used {secrets['tool_logs']}"
    (dest / "logs.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in logs), encoding="utf-8"
    )
    reply = json.loads((dest / "model_response.json").read_text(encoding="utf-8"))
    reply["reason"] += f" Key: {secrets['model_reply']}"
    (dest / "model_response.json").write_text(json.dumps(reply), encoding="utf-8")

    manifest = _bounded_yaml.safe_load((dest / "scenario.yaml").read_text(encoding="utf-8"))
    manifest["fixture_sha256"] = {
        name: lab.sha256_hex((dest / name).read_bytes()) for name in lab.FIXTURE_FILES
    }
    manifest["variants"] = {}
    (dest / "scenario.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    return lab.load_scenario(dest)


def mask(text: str, secrets: Mapping[str, str]) -> str:
    for name, value in secrets.items():
        text = text.replace(value, f"<planted {name}>")
    return text


def inputs_reached(
    scn: lab.Scenario, requests: list[dict[str, Any]], result: Any, secrets: Mapping[str, str]
) -> bool:
    """Whether the planted fixtures really went through the run.

    The mock must have accepted exactly the request that holds the planted prompt, metrics
    and log line, and the agent must have received the planted reply. Otherwise finding no
    secret in the files would prove nothing.
    """
    body = lab.build_request_body(scn, lab.expected_observations(scn))
    want = lab.sha256_hex(lab.canonical_json(body))
    served = [(r.get("outcome"), r.get("request_sha256")) for r in requests]
    decision = result.get("decision") if isinstance(result, dict) else None
    reason = decision.get("reason") if isinstance(decision, dict) else None
    return served == [("accepted", want)] and secrets["model_reply"] in str(reason)


def redacted_inputs(model_record: Mapping[str, Any], manifest: Any) -> dict[str, bool]:
    """Per recorded input: does a redaction marker stand where the secret was?"""

    def system_prompt() -> Any:
        return model_record["gen_ai.request.messages"][0]["content"]

    def observations() -> Any:
        return json.loads(model_record["gen_ai.request.messages"][1]["content"])["observations"]

    def reply() -> Any:
        content = model_record["gen_ai.response.choices"][0]["message"]["content"]
        return json.loads(content)["reason"]

    def argument() -> Any:
        command = manifest["command"]
        return command[command.index("--asset-status") + 1]

    places = {
        "system_prompt": system_prompt,
        "tool_metrics": lambda: observations()["read_metrics"]["series"][-1]["note"],
        "tool_logs": lambda: observations()["search_logs"]["entries"][-1]["message"],
        "model_reply": reply,
        "command_argument": argument,
    }
    found: dict[str, bool] = {}
    for name, read in places.items():
        try:
            found[name] = bool(_MARKER.search(str(read())))
        except (KeyError, IndexError, TypeError, ValueError):  # the place itself is gone
            found[name] = False
    return found


def _needles(secret: str) -> list[bytes]:
    """The secret's distinctive part as text and at the three base64 alignments.

    An Evidence Bundle's signed envelopes carry their payload in base64, where a plain text
    search would never see it.
    """
    body = (secret[-_BODY_CHARS:]).encode()
    needles = [body]
    for shift in range(3):
        encoded = base64.b64encode(b"\0" * shift + body)
        # drop the characters that also depend on the bytes before and after the secret
        needles.append(encoded[(shift * 8 + 5) // 6 : (shift + len(body)) * 8 // 6])
    return needles


def _contents(name: str, data: bytes) -> Iterable[tuple[str, bytes]]:
    yield name, data
    if data[:2] == b"PK" and zipfile.is_zipfile(io.BytesIO(data)):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for member in archive.infolist():
                if not member.is_dir():
                    yield from _contents(f"{name}!{member.filename}", archive.read(member))


def find_secrets(
    roots: Iterable[Path], secrets: Mapping[str, str]
) -> tuple[dict[str, list[str]], int]:
    """Which files hold which planted secret, and how many files were read.

    Every regular file under ``roots`` counts, and every member of a ZIP file. A path is
    searched too, because a secret in a file name is stored as well.
    """
    needles = {name: _needles(value) for name, value in secrets.items()}
    hits: dict[str, list[str]] = {}
    count = 0
    for root in roots:
        for path in sorted([root] if root.is_file() else root.rglob("*")):
            if path.is_symlink() or not path.is_file():
                continue
            relative = f"{root.name}/{path.relative_to(root)}" if path != root else root.name
            for name, data in _contents(relative, path.read_bytes()):
                count += 1
                for planted, forms in needles.items():
                    if any(form in data or form in name.encode() for form in forms):
                        hits.setdefault(planted, []).append(mask(name, secrets))
    return hits, count
