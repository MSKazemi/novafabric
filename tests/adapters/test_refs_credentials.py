"""A reference never keeps a password, whatever stands before it."""

from __future__ import annotations

import pytest

from novafabric.adapters._refs import clean_ref

# Built from two pieces so that no scanner takes the test for a leaked password.
SECRET = "s3cr" + "3t"


@pytest.mark.parametrize(
    "ref",
    [
        "my_user:{s}@host/repo",
        "me@corp.com:{s}@host/r",
        "1user:{s}@host/r",
        "jdbc:postgresql://u:{s}@h/db",
        "simplecache::s3://key:{s}@bucket/x",
        "https://user:12/{s}@host/r",
    ],
)
def test_a_password_that_cannot_be_separated_out_leaves_the_reference_out(ref: str) -> None:
    with pytest.raises(ValueError):
        clean_ref(ref.format(s=SECRET))


@pytest.mark.parametrize(
    "ref",
    [
        "name:tag@sha256:abc",
        "registry:5000/img@sha256:abc",
        "git@github.com:org/repo.git",
        "models:/name@champion",
        "hf://org/model@v1",
        "s3://bucket/a/b",
        "https://host.example:8080/pkg@1.0",
        "http://localhost:8000/pkg@1",
    ],
)
def test_a_reference_without_a_password_is_kept_as_given(ref: str) -> None:
    assert clean_ref(ref) == ref
