"""Starlette stub for the synpareia directory's anchored reputation read.

Mirrors the ROUTE PRODUCTION SERVES — `GET /api/v2/reputation/{subject_did}`
— and its behaviours: 401 when the request carries no signature header, and a
collapsed ``{subject, magnitude, confidence}`` answer when it does. An unknown
subject is a **200 with confidence 0.0**, exactly like the real route: the
anchored read deliberately cannot be used to test whether a DID exists, so
there is no 404-for-unknown here to imagine a `not_found` out of.

History, because this file is the exhibit for a root cause: the previous stub
implemented `GET /api/v1/agents/{id}/reputation` — the route the provider
*imagined* — which no deployment ever served (#168/#243, RC1 "the oracle
derived from the subject"). This one is written from the service's routing
table (`src/synpareia_service/api/reputation.py`), and
`tests/contract/test_mcp_service_routes.py` checks the provider's constructed
paths against the real app so the two cannot silently diverge again.

Auth is checked by PRESENCE of the `signature` header, not validity — RFC 9421
verification is the service's own contract, pinned by the service's tests.
This stub pins the provider's request shape and response parsing.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

if TYPE_CHECKING:
    from starlette.requests import Request

#: Canonical test DIDs (the real route only answers about `did:synpareia:` +
#: 64 hex — anything else never reaches it, so name-shaped fixture keys like
#: "alice" would be dead entries).
ALICE_DID = "did:synpareia:" + "a" * 64
BOB_DID = "did:synpareia:" + "b" * 64
NEWCOMER_DID = "did:synpareia:" + "c" * 64

DEFAULT_FIXTURES: dict[str, dict[str, Any]] = {
    ALICE_DID: {"magnitude": 0.78, "confidence": 4.2},
    BOB_DID: {"magnitude": 0.31, "confidence": 1.1},
    # A subject the network has nothing on — indistinguishable from an
    # unknown DID by design.
    NEWCOMER_DID: {"magnitude": 0.0, "confidence": 0.0},
}


def make_synpareia_network_app(
    fixtures: dict[str, dict[str, Any]] | None = None,
    *,
    fail_mode: str | None = None,
) -> Starlette:
    data = fixtures if fixtures is not None else DEFAULT_FIXTURES

    async def get_reputation(request: Request) -> JSONResponse:
        if fail_mode == "500":
            return JSONResponse({"error": "server_error"}, status_code=500)
        if "signature" not in request.headers:
            # Shape copied from the live route (probed 2026-08-26).
            return JSONResponse(
                {
                    "detail": {
                        "detail": (
                            "this read is anchored on you, so it must be signed — send "
                            "RFC 9421 signature headers whose keyid is your DID"
                        ),
                        "code": "signature_missing",
                    }
                },
                status_code=401,
            )
        subject = request.path_params["subject_did"]
        entry = data.get(subject, {"magnitude": 0.0, "confidence": 0.0})
        return JSONResponse({"subject": subject, **entry})

    return Starlette(
        routes=[
            Route(
                "/api/v2/reputation/{subject_did}",
                get_reputation,
                methods=["GET"],
            ),
        ]
    )
