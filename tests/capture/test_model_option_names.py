"""Which options that end in ``token`` hold a secret, and which name a tokenizer's marker.

The names are from the sources of transformers, vLLM, llama.cpp, tokenizers and
Megatron-LM (options, configuration keys and tokenizer attributes). Every value here is
synthetic.
"""
from __future__ import annotations

import time
from pathlib import Path

import pytest
import yaml

from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.capture.secrets import mask_secret_flag_values

MARK = "[REDACTED:secret-flag-value]"
VALUE = "synthetic" + "-NOT-REAL"

MARKERS = [
    # transformers: run_translation.py, tokenizer and processor configuration
    "forced_bos_token", "add_bos_token", "add_eos_token", "use_mask_token", "use_cls_token",
    "image_start_token", "image_end_token", "audio_bos_token", "audio_eos_token",
    "vision_start_token", "vision_end_token", "video_start_token", "entity_pad_token",
    "entity_mask_token", "end_of_utterance_token", "start_image_token", "codec_pad_token",
    # vLLM
    "use-sep-token", "thinking_start_token", "thinking_end_token", "image_pad_token",
    "num_experts_per_token", "add_default_bos_token", "skip_decoder_start_token",
    # llama.cpp
    "add_sep_token", "decoder_start_token", "codec_eos_token", "audio_bos_eos_token",
    "end_of_turn_token",
    # tokenizers: the markers alone
    "unk_token", "sep_token", "cls_token", "pad_token", "mask_token", "bos_token", "eos_token",
    # Megatron-LM
    "fim-pad-token", "image-end-token",
    # The same with a section name, as configuration tools write an option.
    "tokenizer.eos-token", "override-eos-token", "ADD_BOS_TOKEN",
]
SECRETS = [
    # transformers, vLLM, llama.cpp
    "token", "hub_token", "push_to_hub_token", "hf-token", "hf_token", "github_token",
    "auth_token", "use_auth_token", "oidc-token", "access-token", "api-key", "api_key",
    # A marker's word in the name of something else.
    "end-user-token", "front-end-token", "back-end_token", "launch-pad-token", "max-bot-token",
    "arista-eos-token", "start-session-token", "videos-token", "end-of-user-token", "add-token",
    "image-token", "use-token", "custom-token", "stop.hook.token", "text-max-auth-token",
    # Only a token is a marker.
    "eos-api-key", "add-bos-password", "image-start-secret", "max-access-key",
]


@pytest.mark.parametrize("name", MARKERS)
def test_a_marker_or_count_option_stays_readable(name: str) -> None:
    for value in ("en_XX", "True", "<s>", "5"):
        argv = ["tool", f"--{name}", value, f"--{name}={value}", f'{{"{name}": "{value}"}}']
        assert mask_secret_flag_values(argv) == argv
    shell = ["sh", "-c", f"tool --{name} en_XX"]
    assert mask_secret_flag_values(shell) == shell


@pytest.mark.parametrize("name", SECRETS)
def test_a_secret_option_is_masked(name: str) -> None:
    argv = ["tool", f"--{name}", VALUE, f"--{name}={VALUE}", f'{{"{name}": "{VALUE}"}}']
    assert mask_secret_flag_values(argv) == [
        "tool", f"--{name}", MARK, f"--{name}={MARK}", f'{{"{name}": "{MARK}"}}']
    assert mask_secret_flag_values(["sh", "-c", f"tool --{name} {VALUE}"]) == [
        "sh", "-c", f"tool --{name} {MARK}"]


def test_a_captured_run_records_the_option(tmp_path: Path) -> None:
    command = ["/bin/echo", "--forced_bos_token", "en_XX", "--hf-token", VALUE]
    capsule = CaptureOrchestrator(base_dir=tmp_path / "runs").run(command=command).capsule_dir
    recorded = yaml.safe_load((capsule / "capsule.yaml").read_text(encoding="utf-8"))["command"]
    assert recorded == ["/bin/echo", "--forced_bos_token", "en_XX", "--hf-token", MARK]


@pytest.mark.parametrize("part", ["max-", "add-", "end-of-", "image_start_"])
def test_a_long_name_takes_no_long_time(part: str) -> None:
    began = time.process_time()
    mask_secret_flag_values(["tool", "--" + part * (100_000 // len(part)) + "x-token", "v"])
    assert time.process_time() - began < 5
