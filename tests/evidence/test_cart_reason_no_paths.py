"""An unresolved cart item's reason never carries a file path.

The reason goes into the curation record of a signed, exported bundle and back
to the dashboard. An ``OSError`` from reading a capsule names the server's
absolute path in its message, which used to be copied in whole.
"""

from __future__ import annotations

from novafabric.evidence.cart import CartItem, CartItemKind, EvidenceCart

SECRET_PATH = "/srv/nova/tenant-a/capsules/01RUN"


def _resolve_with(exc: Exception) -> str | None:
    cart = EvidenceCart(owner="alice")
    cart.add(
        CartItem(kind=CartItemKind.RUN, ref="01RUN", added_by="alice", added_at="t0")
    )

    def digest_for(item: CartItem) -> str:
        raise exc

    resolved = cart.resolve(resolved_at="t1", resolved_by="alice", digest_for=digest_for)
    (item,) = resolved.unresolved
    return item.unresolved_reason


def test_an_os_error_with_a_filename_keeps_only_type_and_reason() -> None:
    reason = _resolve_with(PermissionError(13, "Permission denied", SECRET_PATH))
    assert reason == "PermissionError: Permission denied"


def test_a_two_path_os_error_names_neither_path() -> None:
    # (errno, strerror, filename, winerror, filename2): filename2 is the 5th.
    exc = OSError(18, "Invalid cross-device link", SECRET_PATH, None, "/other/x")
    assert exc.filename2 == "/other/x"
    assert _resolve_with(exc) == "OSError: Invalid cross-device link"


def test_an_os_error_without_a_filename_keeps_its_message() -> None:
    assert _resolve_with(OSError("disk gone")) == "OSError: disk gone"


def test_other_errors_keep_their_message() -> None:
    assert _resolve_with(LookupError("run not found")) == "LookupError: run not found"


def test_the_manifest_carries_no_path() -> None:
    cart = EvidenceCart(owner="alice")
    cart.add(
        CartItem(kind=CartItemKind.RUN, ref="01RUN", added_by="alice", added_at="t0")
    )

    def digest_for(item: CartItem) -> str:
        raise FileNotFoundError(2, "No such file or directory", SECRET_PATH)

    manifest = cart.resolve(
        resolved_at="t1", resolved_by="alice", digest_for=digest_for
    ).as_dict()
    assert SECRET_PATH not in repr(manifest)
