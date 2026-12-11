"""The Kubernetes runner's ``secret_env`` option (experimental; follows ADR-0270).

``extra_env`` writes literal ``value:`` entries into the Job object. ``secret_env``
writes ``valueFrom.secretKeyRef`` entries instead, so the value never enters the
manifest. These tests pin: the accepted forms, that every malformed item fails setup
before ``kubectl`` is called (nothing is silently skipped), that an error never
echoes a value, that a literal of the same name never ships beside the reference,
and that a Job without the option is unchanged.

``subprocess.run`` is patched throughout: no kubectl binary or cluster is needed.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.runners import KubernetesRunner, RunnerJobSpec, _kubernetes
from novafabric.runners._kubernetes import _build_job_manifest
from novafabric.runners._options import RunnerOptionError
from novafabric.runners._secret_env import SecretKeyRef, parse_secret_env

#: Shaped like a credential, used where an operator pastes a value by mistake.
PASTED_VALUE = "sk-live-pasted-by-mistake"


def _spec(tmp_path: Path, **runner_options: object) -> RunnerJobSpec:
    capsule_dir = tmp_path / "capsule"
    capsule_dir.mkdir(parents=True, exist_ok=True)
    return RunnerJobSpec(
        run_id="01TESTK8SSECRETENV00000000",
        command=["python", "agent.py"],
        capsule_dir=capsule_dir,
        env={
            "NOVAFABRIC_CAPSULE_DIR": str(capsule_dir),
            "NOVAFABRIC_SPAN_ID": "0" * 16,
            "NOVAFABRIC_LOG_LEVEL": "literal-must-not-ship",
            "PATH": "/usr/bin",
        },
        runner_options={"image": "img", "namespace": "ns", **runner_options},
    )


def _applied_env(tmp_path: Path, **runner_options: object) -> list[dict[str, Any]]:
    """The container env of the Job the runner tries to apply (apply then fails)."""
    apply_fail = subprocess.CompletedProcess([], 1, b"", b"stop here\n")
    with patch("subprocess.run", return_value=apply_fail) as run:
        KubernetesRunner().run(_spec(tmp_path, **runner_options))
    applied = json.loads(run.call_args.kwargs["input"].decode())
    env: list[dict[str, Any]] = applied["spec"]["template"]["spec"]["containers"][0]["env"]
    return env


def _entries(env: list[dict[str, Any]], name: str) -> list[dict[str, Any]]:
    return [e for e in env if e["name"] == name]


# --------------------------------------------------------------------------- parse


class TestParseAcceptedForms:
    def test_cli_pairs(self) -> None:
        refs = parse_secret_env("API_KEY=llm-creds:api-key,HF_TOKEN=hf:token")
        assert refs == {
            "API_KEY": SecretKeyRef(secret="llm-creds", key="api-key"),
            "HF_TOKEN": SecretKeyRef(secret="hf", key="token"),
        }
        assert list(refs) == ["API_KEY", "HF_TOKEN"]  # order kept

    def test_json_object(self) -> None:
        refs = parse_secret_env('{"API_KEY": "llm-creds:api-key"}')
        assert refs == {"API_KEY": SecretKeyRef(secret="llm-creds", key="api-key")}

    def test_mapping_from_a_config_file(self) -> None:
        refs = parse_secret_env({"API_KEY": "llm-creds:api-key"})
        assert refs == {"API_KEY": SecretKeyRef(secret="llm-creds", key="api-key")}

    @pytest.mark.parametrize("absent", [None, "", " ", ",", {}])
    def test_absent_or_empty_means_none(self, absent: object) -> None:
        assert parse_secret_env(absent) == {}

    def test_whitespace_and_a_trailing_comma_are_tolerated(self) -> None:
        refs = parse_secret_env(" API_KEY = llm-creds:api-key , ")
        assert refs == {"API_KEY": SecretKeyRef(secret="llm-creds", key="api-key")}

    def test_dotted_secret_name_and_key(self) -> None:
        refs = parse_secret_env("TLS_CERT=web.tls-1:tls.crt")
        assert refs["TLS_CERT"] == SecretKeyRef(secret="web.tls-1", key="tls.crt")

    def test_names_of_253_characters_are_accepted(self) -> None:
        secret, key = "s" * 253, "k" * 253
        assert parse_secret_env(f"A={secret}:{key}")["A"] == SecretKeyRef(secret, key)

    def test_env_entry_shape(self) -> None:
        entry = SecretKeyRef(secret="llm-creds", key="api-key").env_entry("API_KEY")
        assert entry == {
            "name": "API_KEY",
            "valueFrom": {"secretKeyRef": {"name": "llm-creds", "key": "api-key"}},
        }
        assert "value" not in entry


class TestParseRefusals:
    @pytest.mark.parametrize(
        "raw",
        [
            "API_KEY",                        # no '='
            "API_KEY=llm-creds",              # no ':'
            "API_KEY=:api-key",               # empty Secret name
            "API_KEY=llm-creds:",             # empty key
            "API_KEY=Llm_Creds:api-key",      # not a DNS-1123 name
            "API_KEY=-creds:api-key",         # starts with '-'
            "API_KEY=creds-:api-key",         # ends with '-'
            "API_KEY=llm-creds:api/key",      # '/' is not allowed in a key
            "API_KEY=llm-creds:a:b",          # a second ':' lands in the key
            "1API=llm-creds:api-key",         # not a shell identifier
            "API-KEY=llm-creds:api-key",      # not a shell identifier
            "=llm-creds:api-key",             # empty name
            "API_KEY=a:b,API_KEY=c:d",        # repeated name
            f"A={'s' * 254}:k",               # Secret name too long
            f"A=s:{'k' * 254}",               # key too long
            '{"API_KEY": 1}',                 # JSON value not a string
            '{"API_KEY": "a:b", "API_KEY": "c:d"}',  # JSON repeated name
            '{"API_KEY": "a:b"',              # malformed JSON
            '{"": "a:b"}',                    # JSON empty name
        ],
    )
    def test_malformed_input_is_refused_not_skipped(self, raw: str) -> None:
        with pytest.raises(RunnerOptionError):
            parse_secret_env(raw)

    @pytest.mark.parametrize("raw", [["API_KEY=a:b"], 7, ("A", "a:b")])
    def test_a_value_that_is_neither_string_nor_mapping_is_refused(self, raw: object) -> None:
        with pytest.raises(RunnerOptionError, match="must be NAME=SECRET:KEY pairs or a mapping"):
            parse_secret_env(raw)

    def test_a_non_string_mapping_value_is_refused(self) -> None:
        with pytest.raises(RunnerOptionError, match="must be a string"):
            parse_secret_env({"API_KEY": {"name": "a", "key": "b"}})

    def test_a_reserved_name_is_refused(self) -> None:
        with pytest.raises(RunnerOptionError, match="sets it itself"):
            parse_secret_env(
                "NOVAFABRIC_CAPSULE_DIR=a:b", reserved=("NOVAFABRIC_CAPSULE_DIR",)
            )

    @pytest.mark.parametrize(
        "raw",
        [
            f"API_KEY={PASTED_VALUE}",
            PASTED_VALUE,
            {"API_KEY": PASTED_VALUE},
            f'{{"API_KEY": "{PASTED_VALUE}"}}',
        ],
    )
    def test_an_error_never_echoes_the_value(self, raw: object) -> None:
        with pytest.raises(RunnerOptionError) as caught:
            parse_secret_env(raw)
        assert PASTED_VALUE not in str(caught.value)


# --------------------------------------------------------------------------- builder


class TestManifestBuilder:
    _BASE: dict[str, Any] = {
        "job_name": "x", "namespace": "ns", "image": "i", "command": ["echo"],
        "env": {"K": "V"}, "in_pod_capsule_dir": "/c",
        "service_account": None, "node_selector": None, "resources": None,
    }

    def test_without_secret_env_the_manifest_is_unchanged(self) -> None:
        assert _build_job_manifest(**self._BASE) == _build_job_manifest(
            **self._BASE, secret_env=None
        ) == _build_job_manifest(**self._BASE, secret_env={})

    def test_references_follow_the_literal_entries(self) -> None:
        manifest = _build_job_manifest(
            **self._BASE,
            secret_env={"API_KEY": SecretKeyRef(secret="llm-creds", key="api-key")},
        )
        env = manifest["spec"]["template"]["spec"]["containers"][0]["env"]
        assert env == [
            {"name": "K", "value": "V"},
            {"name": "API_KEY",
             "valueFrom": {"secretKeyRef": {"name": "llm-creds", "key": "api-key"}}},
        ]


# --------------------------------------------------------------------------- runner


class TestRunnerAppliesReferences:
    def test_the_job_carries_a_reference_and_no_value(self, tmp_path: Path) -> None:
        env = _applied_env(tmp_path, secret_env="API_KEY=llm-creds:api-key")
        [entry] = _entries(env, "API_KEY")
        assert entry == {
            "name": "API_KEY",
            "valueFrom": {"secretKeyRef": {"name": "llm-creds", "key": "api-key"}},
        }

    def test_the_json_form_reaches_the_job(self, tmp_path: Path) -> None:
        env = _applied_env(tmp_path, secret_env='{"API_KEY": "llm-creds:api-key"}')
        [entry] = _entries(env, "API_KEY")
        assert entry["valueFrom"]["secretKeyRef"] == {"name": "llm-creds", "key": "api-key"}

    def test_a_forwarded_literal_of_the_same_name_never_ships(self, tmp_path: Path) -> None:
        env = _applied_env(tmp_path, secret_env="NOVAFABRIC_LOG_LEVEL=nf:log-level")
        [entry] = _entries(env, "NOVAFABRIC_LOG_LEVEL")
        assert "value" not in entry
        assert "literal-must-not-ship" not in json.dumps(env)

    def test_extra_env_still_works_beside_it(self, tmp_path: Path) -> None:
        env = _applied_env(
            tmp_path,
            extra_env="LOG_LEVEL=debug",
            secret_env="API_KEY=llm-creds:api-key",
        )
        assert _entries(env, "LOG_LEVEL") == [{"name": "LOG_LEVEL", "value": "debug"}]
        assert "valueFrom" in _entries(env, "API_KEY")[0]

    def test_without_the_option_no_reference_appears(self, tmp_path: Path) -> None:
        env = _applied_env(tmp_path)
        assert all("valueFrom" not in e and "value" in e for e in env)


class TestRunnerFailsSetup:
    def _run(self, tmp_path: Path, **runner_options: object) -> tuple[Any, Any]:
        with patch("subprocess.run") as run:
            result = KubernetesRunner().run(_spec(tmp_path, **runner_options))
        return result, run

    def test_a_malformed_item_fails_before_kubectl(self, tmp_path: Path) -> None:
        result, run = self._run(tmp_path, secret_env=f"API_KEY={PASTED_VALUE}")
        assert result.runner_status == "failed_setup"
        assert result.exit_code == 127
        assert "secret_env" in (result.runner_error or "")
        assert PASTED_VALUE not in (result.runner_error or "")
        run.assert_not_called()

    def test_a_name_in_both_options_fails_before_kubectl(self, tmp_path: Path) -> None:
        result, run = self._run(
            tmp_path,
            extra_env="API_KEY=literal",
            secret_env="API_KEY=llm-creds:api-key",
        )
        assert result.runner_status == "failed_setup"
        assert result.exit_code == 127
        assert "both" in (result.runner_error or "")
        assert "API_KEY" in (result.runner_error or "")
        run.assert_not_called()

    def test_the_capsule_dir_cannot_come_from_a_secret(self, tmp_path: Path) -> None:
        result, run = self._run(tmp_path, secret_env="NOVAFABRIC_CAPSULE_DIR=a:b")
        assert result.runner_status == "failed_setup"
        assert "NOVAFABRIC_CAPSULE_DIR" in (result.runner_error or "")
        run.assert_not_called()


# --------------------------------------------------------------------------- CLI


class TestCliSmoke:
    @staticmethod
    def _argv(tmp_path: Path, secret_env: str) -> list[str]:
        return [
            "capture", "--output-dir", str(tmp_path / "runs"),
            "--runner", "kubernetes",
            "--runner-option", "image=img",
            "--runner-option", "namespace=ns",
            "--runner-option", f"secret_env={secret_env}",
            sys.executable, "-c", "print('ok')",
        ]

    def test_a_reference_reaches_the_applied_job(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        applied: list[dict[str, Any]] = []

        def fake_run(argv: list[str], *_a: object, **kwargs: Any) -> Any:
            if argv[1:3] == ["apply", "-f"]:
                applied.append(json.loads(kwargs["input"].decode()))
            return subprocess.CompletedProcess(argv, 1, b"", b"stop here\n")

        # Only the runner module's view of subprocess is replaced.
        monkeypatch.setattr(_kubernetes, "subprocess", SimpleNamespace(
            run=fake_run,
            TimeoutExpired=subprocess.TimeoutExpired,
            CompletedProcess=subprocess.CompletedProcess,
        ))
        result = CliRunner().invoke(app, self._argv(tmp_path, "API_KEY=llm-creds:api-key"))
        assert result.exit_code == 125, result.output  # kubectl apply "failed"
        [job] = applied
        env = job["spec"]["template"]["spec"]["containers"][0]["env"]
        assert _entries(env, "API_KEY") == [{
            "name": "API_KEY",
            "valueFrom": {"secretKeyRef": {"name": "llm-creds", "key": "api-key"}},
        }]

    def test_a_malformed_option_is_a_setup_failure(self, tmp_path: Path) -> None:
        result = CliRunner().invoke(app, self._argv(tmp_path, "API_KEY=no-colon-here"))
        assert result.exit_code == 127, result.output
        assert "Workload never started" in result.output
        assert "secret_env" in result.output
