"""The tier-3 lookup must not state a fact it did not learn.

WHY THIS FILE EXISTS SEPARATELY FROM `tests/stubs/test_providers_with_stubs.py`
------------------------------------------------------------------------------
#168: the provider requested `GET /api/v1/agents/{id}/reputation` — a route no
deployment served — and reported every 404 as a high-confidence `not_found`
about the counterparty. The stub suite could never catch it, because the stub
*implemented* the imagined route: the oracle derived from the subject.

The re-point (#243) moved the provider onto the route production actually
serves — `GET /api/v2/reputation/{subject_did}`, RFC 9421-signed, anchored on
the asker — and the honesty rules carry over with one semantic upgrade: the
anchored read has **no `not_found` at all**. `confidence: 0.0` means "nothing
visible to YOU backs this subject", which deliberately says nothing about
whether the subject exists. These tests pin every branch where the provider
could still manufacture a claim it never learned:

  * a 404 (route absent — pre-2026-08-19 build or old self-hosted directory)
    is a deployment fact, never a counterparty fact;
  * a missing signing identity means nothing was asked, and must say so;
  * a non-DID identifier is out of the route's scope, and must say so;
  * an answered `confidence: 0.0` must not be dressed as global absence.

The stub here is a plain HTTP server so the full client stack (including the
SDK's RFC 9421 signing and response validation) runs against a real socket.
"""

from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
import synpareia

from synpareia_trust_mcp.providers import query_synpareia_network

_ASKER = synpareia.from_private_key(b"\x02" * 32)
_SUBJECT = "did:synpareia:" + "d" * 64


def _ask(url: str, identifier: str = _SUBJECT, *, with_identity: bool = True):
    kwargs = (
        {"asker_did": _ASKER.id, "asker_private_key": _ASKER.private_key} if with_identity else {}
    )
    return asyncio.run(query_synpareia_network(identifier, url, **kwargs))


class _Directory(BaseHTTPRequestHandler):
    """A directory whose reputation route is present or absent per test."""

    protocol_version = "HTTP/1.1"
    body: bytes | None = None  # None => 404, i.e. a directory without the route

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        payload = type(self).body
        if payload is None:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args: object) -> None:
        """Silence the stub's access log."""


@pytest.fixture
def directory():
    server = HTTPServer(("127.0.0.1", 0), _Directory)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def url(directory):
    return f"http://127.0.0.1:{directory.server_port}"


def test_absent_route_is_reported_as_unavailable_not_as_a_finding(url):
    """The original defect: a 404 became a high-confidence claim about the counterparty."""
    _Directory.body = None  # route absent — an old directory build
    signals = _ask(url)

    assert len(signals) == 1
    signal = signals[0]
    assert signal.value == "unavailable", (
        "a 404 means no reputation route is deployed on this directory; anything "
        "else asserts a fact about the counterparty this call never established"
    )
    assert signal.confidence == "low"
    assert "NOT a statement" in signal.detail


def test_missing_identity_is_reported_as_unavailable(url):
    """No signing identity => no request was possible => no fact was learned."""
    _Directory.body = json.dumps(
        {"subject": _SUBJECT, "magnitude": 0.9, "confidence": 9.0}
    ).encode()
    signals = _ask(url, with_identity=False)

    assert len(signals) == 1
    assert signals[0].value == "unavailable"
    assert signals[0].confidence == "low"
    assert "NOT a statement" in signals[0].detail


def test_non_did_identifier_is_out_of_scope_not_a_finding(url):
    """The route answers about synpareia DIDs only; a handle is not a bad record."""
    _Directory.body = None
    signals = _ask(url, identifier="alice-the-handle")

    assert len(signals) == 1
    assert signals[0].value == "not_applicable"
    assert "no information about the counterparty" in signals[0].detail.lower()


def test_self_query_is_refused_as_its_own_state(url):
    """Asking about yourself is a different question, not a weaker one."""
    _Directory.body = None
    signals = _ask(url, identifier=_ASKER.id)

    assert len(signals) == 1
    assert signals[0].value == "self_reputation"


def test_zero_confidence_is_not_dressed_as_absence(url):
    """`confidence: 0.0` is "nothing visible to YOU" — never "does not exist"."""
    _Directory.body = json.dumps(
        {"subject": _SUBJECT, "magnitude": 0.0, "confidence": 0.0}
    ).encode()
    signals = _ask(url)

    assert len(signals) == 1
    signal = signals[0]
    assert signal.signal_type == "anchored_reputation"
    assert signal.value == {"magnitude": 0.0, "confidence": 0.0}
    #: The old vocabulary is the regression: the anchored read cannot assert
    #: global absence, so `not_found` must not exist on any branch.
    assert signal.value != "not_found"
    assert "not_found" not in signal.detail
    assert "does not say whether the subject exists" in signal.detail


def test_a_real_answer_still_parses(url):
    """Positive control: the honest paths must not have eaten the working one."""
    _Directory.body = json.dumps(
        {"subject": _SUBJECT, "magnitude": 0.62, "confidence": 3.4}
    ).encode()
    signals = _ask(url)

    assert len(signals) == 1
    signal = signals[0]
    assert signal.signal_type == "anchored_reputation"
    assert signal.confidence == "high"
    assert signal.value["magnitude"] == pytest.approx(0.62)
    assert signal.value["confidence"] == pytest.approx(3.4)


def test_the_request_was_actually_signed(url):
    """The anchored read must go out with RFC 9421 signature headers.

    Registration-is-not-evidence rule: without this, every test above would
    pass identically if the provider silently dropped the signing and made a
    bare GET — and the live service would then 401 on every call.
    """
    seen: dict[str, str] = {}

    class _Recorder(_Directory):
        def do_GET(self) -> None:  # noqa: N802
            seen.update({k.lower(): v for k, v in self.headers.items()})
            type(self).body = json.dumps(
                {"subject": _SUBJECT, "magnitude": 0.0, "confidence": 0.0}
            ).encode()
            super().do_GET()

    server = HTTPServer(("127.0.0.1", 0), _Recorder)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        _ask(f"http://127.0.0.1:{server.server_port}")
    finally:
        server.shutdown()
        server.server_close()

    assert "signature" in seen, "the anchored read went out unsigned"
    assert "signature-input" in seen
    assert _ASKER.id in seen.get("signature-input", "") or _ASKER.id in seen.get("signature", ""), (
        "the signature does not carry the asker's DID as keyid"
    )


def test_a_non_dict_200_body_degrades_to_an_error_signal(url):
    """A broken or hostile directory answering 200 with a JSON array must not raise.

    The SDK's `_ensure_dict` raises TypeError (not ValueError) for a non-object
    body; the review on the re-point PR caught that arm uncaught, which would
    have broken `attested_reputation`'s never-raises contract. This pins it.
    """
    _Directory.body = json.dumps(["not", "an", "object"]).encode()
    signals = _ask(url)

    assert len(signals) == 1
    assert signals[0].signal_type == "error"
    assert signals[0].value == "invalid_response"
    assert signals[0].confidence == "low"
