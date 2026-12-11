"""``_rfc3161.verify_tsa_chain``: no anchor means not trusted, and no network by default.

The legacy surface accepted a self-signed or CA-signed TSA certificate as
``chain_ok=True`` when no trust anchor was supplied, fell back to the system CA
store, took the first embedded certificate as the signer, and probed OCSP/CRL
URLs from the certificate (any scheme) on every call. It now delegates to
``verify_tsa_trust_chain`` and only probes, https only, when asked.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from novafabric.trust import _rfc3161
from novafabric.trust._rfc3161 import verify_tsa_chain

from ._tsa_pki import TokenSpec, TsaNode, make_tsa_cert, make_tsr
from ._x509_pki import Node, make_cert


@pytest.fixture(scope="module")
def ca() -> Node:
    return make_cert("tsa-test-root", issuer=None, ca=True)


@pytest.fixture(scope="module")
def tsa(ca: Node) -> TsaNode:
    return make_tsa_cert(ca)


@pytest.fixture()
def no_network():  # type: ignore[no-untyped-def]
    # Blocked at the socket layer too, so a regression to urllib.request.urlopen,
    # httpx or any other client is caught, not only a call through the opener.
    def _refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("network must not be used")

    with (
        patch.object(_rfc3161._NO_REDIRECT_OPENER, "open") as opener,
        patch("socket.socket.connect", _refuse),
        patch("socket.create_connection", _refuse),
        patch("socket.getaddrinfo", _refuse),
    ):
        opener.side_effect = AssertionError("network must not be used")
        yield opener


def test_good_token_with_its_anchor_is_trusted_without_network(
    ca: Node, tsa: TsaNode, no_network: MagicMock
) -> None:
    result = verify_tsa_chain(make_tsr(tsa), ca.cert_pem.decode())
    assert result.chain_ok is True, result.errors
    assert result.revocation_status == "unknown"
    assert result.ocsp_checked is False
    no_network.assert_not_called()


@pytest.mark.parametrize("anchor", [None, "", "   \n"])
def test_no_trust_anchor_is_never_chain_ok(
    tsa: TsaNode, no_network: MagicMock, anchor: str | None
) -> None:
    result = verify_tsa_chain(make_tsr(tsa), anchor)
    assert result.chain_ok is False
    assert any("no TSA trust anchor" in e for e in result.errors)
    no_network.assert_not_called()


def test_self_signed_style_token_without_anchor_is_not_trusted(no_network: MagicMock) -> None:
    lone_root = make_cert("lone-root", issuer=None, ca=True)
    lone_tsa = make_tsa_cert(lone_root, cn="self-made-tsa")
    assert verify_tsa_chain(make_tsr(lone_tsa)).chain_ok is False


def test_wrong_anchor_is_not_trusted(tsa: TsaNode, no_network: MagicMock) -> None:
    other = make_cert("some-other-root", issuer=None, ca=True)
    result = verify_tsa_chain(make_tsr(tsa), other.cert_pem.decode())
    assert result.chain_ok is False
    assert result.errors  # the reason from verify_tsa_trust_chain


def test_trusted_root_embedded_first_does_not_vouch_for_a_rogue_signer(
    ca: Node, no_network: MagicMock
) -> None:
    rogue_root = make_cert("rogue-root", issuer=None, ca=True)
    rogue_tsa = make_tsa_cert(rogue_root, cn="novaseal-test-tsa")
    token = make_tsr(rogue_tsa, TokenSpec(embed_certs=(ca.cert, rogue_tsa.cert)))
    result = verify_tsa_chain(token, ca.cert_pem.decode())
    assert result.chain_ok is False


def test_signer_found_by_sid_even_when_root_is_embedded_first(
    ca: Node, tsa: TsaNode, no_network: MagicMock
) -> None:
    token = make_tsr(tsa, TokenSpec(embed_certs=(ca.cert, tsa.cert)))
    assert verify_tsa_chain(token, ca.cert_pem.decode()).chain_ok is True


def test_unparseable_token_is_not_trusted_and_never_raises(no_network: MagicMock) -> None:
    for bad in (b"", b"\xff\xfe", b"\x30\x00"):
        result = verify_tsa_chain(bad, "x")
        assert result.chain_ok is False
        assert any("Could not extract" in e for e in result.errors)


def test_online_probe_skips_non_https_urls(ca: Node) -> None:
    tsa = make_tsa_cert(ca, crl_urls=("http://crl.invalid/x.crl", "file:///etc/hostname"))
    with patch.object(_rfc3161._NO_REDIRECT_OPENER, "open") as opener:
        result = verify_tsa_chain(
            make_tsr(tsa), ca.cert_pem.decode(), online_revocation_probe=True
        )
    opener.assert_not_called()
    assert result.revocation_status == "unknown"


def test_online_probe_contacts_https_only_when_opted_in(ca: Node) -> None:
    tsa = make_tsa_cert(ca, crl_urls=("https://crl.invalid/x.crl",))
    with patch.object(_rfc3161._NO_REDIRECT_OPENER, "open") as opener:
        opener.return_value.__enter__.return_value.getcode.return_value = 200
        verify_tsa_chain(make_tsr(tsa), ca.cert_pem.decode())  # default: no probe
        opener.assert_not_called()
        result = verify_tsa_chain(
            make_tsr(tsa), ca.cert_pem.decode(), online_revocation_probe=True
        )
    assert opener.call_count == 1
    request = opener.call_args.args[0]
    assert request.full_url == "https://crl.invalid/x.crl"
    assert result.revocation_status == "unknown"  # reachability is not a status


@pytest.mark.parametrize(
    "url", ["http://ocsp.invalid/", "file:///etc/hostname", "ftp://ocsp.invalid/", "HTTPS://x/"]
)
def test_online_probe_never_contacts_a_non_https_ocsp_url(ca: Node, url: str) -> None:
    """The test PKI cannot embed an AIA extension, so the certificate's OCSP URL is patched."""
    tsa = make_tsa_cert(ca)
    with (
        patch.object(_rfc3161, "_get_ocsp_url", return_value=url),
        patch.object(_rfc3161._NO_REDIRECT_OPENER, "open") as opener,
    ):
        result = verify_tsa_chain(
            make_tsr(tsa), ca.cert_pem.decode(), online_revocation_probe=True
        )
    opener.assert_not_called()
    assert any("OCSP responder URL is not https" in e for e in result.errors)
    assert result.revocation_status == "unknown"


def test_online_probe_contacts_an_https_ocsp_url_through_the_redirect_refusing_opener(
    ca: Node,
) -> None:
    tsa = make_tsa_cert(ca)
    with (
        patch.object(_rfc3161, "_get_ocsp_url", return_value="https://ocsp.invalid/"),
        patch.object(_rfc3161._NO_REDIRECT_OPENER, "open") as opener,
    ):
        opener.return_value.__enter__.return_value.getcode.return_value = 200
        result = verify_tsa_chain(
            make_tsr(tsa), ca.cert_pem.decode(), online_revocation_probe=True
        )
    assert opener.call_count == 1
    assert opener.call_args.args[0].full_url == "https://ocsp.invalid/"
    assert result.revocation_status == "unknown"
    assert result.ocsp_checked is False


def test_redirects_are_not_followed() -> None:
    handler = _rfc3161._RefuseRedirect()
    assert handler.redirect_request(None, None, 302, "Found", {}, "http://x/") is None
