"""Tests for the B1 slice-2 co-sign tools: propose, review, cosign.

The security-property tests are the point of this file: H1 (a forged
signature on the wire is refused, not co-signed over) and H2 (content
that cannot be displayed is refused, which is also the H4 mitigation —
a stripped FULL proposal and a genuine HASH_ONLY get the same refusal).
"""

from __future__ import annotations

import base64
import json
import re

import synpareia
from synpareia import BlockType
from synpareia.proposal import sign_proposal, start_proposal, verify_proposal
from synpareia.proposal_transport import (
    PROPOSAL_V1_PREFIX,
    decode_proposal,
    encode_proposal,
)

from synpareia_trust_mcp.tools.cosign import (
    cosign_proposal,
    finalize_proposal,
    propose_commitment,
    review_proposal,
)


def _my_did(app) -> str:
    return app.profile_manager.profile.id


def _proposal_to(app, *, content: str = "we commit to X", metadata: dict | None = None) -> str:
    """A valid single-cosigner proposal from a fresh outside proposer, addressed
    to the app profile — the ordinary inbound case."""
    proposer = synpareia.generate()
    proposal = start_proposal(
        proposer,
        BlockType.COMMITMENT,
        content,
        required_signers=frozenset({proposer.id, _my_did(app)}),
        metadata=metadata,
    )
    return encode_proposal(proposal, public_keys={proposer.id: proposer.public_key})


def _tamper(encoded: str, mutate) -> str:
    """Decode the raw envelope JSON, apply `mutate(payload_dict)`, re-encode."""
    raw = base64.urlsafe_b64decode(encoded.removeprefix(PROPOSAL_V1_PREFIX))
    data = json.loads(raw)
    mutate(data)
    out = json.dumps(data, separators=(",", ":"), sort_keys=True).encode()
    return PROPOSAL_V1_PREFIX + base64.urlsafe_b64encode(out).decode()


class TestProposeCommitment:
    def test_returns_a_decodable_envelope_signed_by_me(self, app_ctx, bob) -> None:
        ctx, app = app_ctx
        result = propose_commitment(
            content="no injection into shared context",
            cosigner_dids=[bob.id],
            ctx=ctx,
        )
        assert result["ok"] is True
        decoded = decode_proposal(result["encoded"])
        assert decoded.proposal.proposer_did == _my_did(app)
        assert verify_proposal(decoded.proposal, decoded.public_keys)
        assert result["awaiting"] == [bob.id]

    def test_content_travels_in_full(self, app_ctx, bob) -> None:
        ctx, _ = app_ctx
        result = propose_commitment(content="exact terms", cosigner_dids=[bob.id], ctx=ctx)
        decoded = decode_proposal(result["encoded"])
        assert decoded.proposal.block.content == b"exact terms"

    def test_rejects_empty_content(self, app_ctx, bob) -> None:
        ctx, _ = app_ctx
        assert "error" in propose_commitment(content="", cosigner_dids=[bob.id], ctx=ctx)

    def test_rejects_oversized_content(self, app_ctx, bob) -> None:
        ctx, _ = app_ctx
        result = propose_commitment(content="a" * (65 * 1024), cosigner_dids=[bob.id], ctx=ctx)
        assert "error" in result

    def test_rejects_malformed_dids(self, app_ctx) -> None:
        ctx, _ = app_ctx
        for bad in (["not-a-did"], ["did:synpareia:short"], [42], []):
            result = propose_commitment(content="x", cosigner_dids=bad, ctx=ctx)  # type: ignore[arg-type]
            assert "error" in result, f"accepted {bad!r}"

    def test_rejects_self_as_only_cosigner(self, app_ctx) -> None:
        ctx, app = app_ctx
        result = propose_commitment(content="x", cosigner_dids=[_my_did(app)], ctx=ctx)
        assert "error" in result

    def test_rejects_too_many_cosigners(self, app_ctx) -> None:
        ctx, _ = app_ctx
        dids = [f"did:synpareia:{i:064x}" for i in range(17)]
        assert "error" in propose_commitment(content="x", cosigner_dids=dids, ctx=ctx)


class TestReviewProposal:
    def test_displays_what_a_signature_would_bind(self, app_ctx) -> None:
        ctx, app = app_ctx
        encoded = _proposal_to(app, content="the exact undertaking")
        result = review_proposal(encoded=encoded, ctx=ctx)
        assert result["safe_to_cosign"] is True
        assert result["content"] == "the exact undertaking"
        assert result["reasons"] == []
        assert _my_did(app) in result["required_signers"]
        assert "content_note" in result

    def test_not_an_envelope_is_a_structured_error(self, app_ctx) -> None:
        ctx, _ = app_ctx
        result = review_proposal(encoded="hello from slack", ctx=ctx)
        assert "error" in result

    def test_already_signed_review_is_unsafe_with_a_reason_not_an_empty_list(self, app_ctx) -> None:
        """D2 dojo finding F1 (2026-08-20): reviewing an envelope you have
        already signed — the ordinary proposer-checks-the-returned-envelope
        case — used to yield safe_to_cosign: false with reasons: [], violating
        this tool's own contract that false always comes with the reasons."""
        ctx, app = app_ctx
        signed = cosign_proposal(encoded=_proposal_to(app), ctx=ctx)
        review = review_proposal(encoded=signed["encoded"], ctx=ctx)
        assert review["safe_to_cosign"] is False
        assert review["already_signed_by_you"] is True
        assert review["reasons"], "safe_to_cosign is false but reasons is empty"
        assert any("already signed" in r for r in review["reasons"])
        # ...and the next step is named, so a literal reader does not stall
        # on a proposal that is one call from done (F1's suggested remedy).
        assert "finalize_proposal" in review["hint"]

    def test_already_signed_alone_still_gets_the_friendly_cosign_error(self, app_ctx) -> None:
        """The F1 fix must not disturb cosign_proposal's deliberate split:
        benign already-signed keeps its own error, distinct from the
        'refusing to co-sign' shape reserved for safety failures (#523 r1)."""
        ctx, app = app_ctx
        signed = cosign_proposal(encoded=_proposal_to(app), ctx=ctx)
        second = cosign_proposal(encoded=signed["encoded"], ctx=ctx)
        assert second["error"] != "refusing to co-sign"
        assert "already signed" in second["error"]

    def test_a_proposal_not_addressed_to_me_is_not_safe(self, app_ctx, alice, bob) -> None:
        ctx, _ = app_ctx
        proposal = start_proposal(
            alice,
            BlockType.COMMITMENT,
            "between alice and bob only",
            required_signers=frozenset({alice.id, bob.id}),
        )
        encoded = encode_proposal(proposal, public_keys={alice.id: alice.public_key})
        result = review_proposal(encoded=encoded, ctx=ctx)
        assert result["safe_to_cosign"] is False
        assert any("not in required_signers" in r for r in result["reasons"])


class TestCosignHappyPath:
    def test_cosign_yields_an_assemblable_signature_set(self, app_ctx) -> None:
        ctx, app = app_ctx
        encoded = _proposal_to(app)
        result = cosign_proposal(encoded=encoded, ctx=ctx)
        assert result["ok"] is True
        assert result["awaiting"] == []
        decoded = decode_proposal(result["encoded"])
        assert _my_did(app) in decoded.proposal.signatures
        assert verify_proposal(decoded.proposal, decoded.public_keys)

    def test_cosign_echoes_the_bound_content(self, app_ctx) -> None:
        ctx, app = app_ctx
        encoded = _proposal_to(app, content="terms I agreed to")
        result = cosign_proposal(encoded=encoded, ctx=ctx)
        assert result["signed_content"] == "terms I agreed to"

    def test_double_cosign_is_refused(self, app_ctx) -> None:
        ctx, _ = app_ctx
        first = cosign_proposal(encoded=_proposal_to(app_ctx[1]), ctx=ctx)
        second = cosign_proposal(encoded=first["encoded"], ctx=ctx)
        assert "error" in second
        assert "already signed" in second["error"]


class TestH1VerifyBeforeSign:
    """A cosigner must never bind a genuine signature to a forged one."""

    def test_forged_proposer_signature_is_refused(self, app_ctx) -> None:
        ctx, app = app_ctx
        encoded = _proposal_to(app)
        forged = _tamper(
            encoded,
            lambda d: d["signatures"].update(
                {next(iter(d["signatures"])): base64.b64encode(b"\x00" * 64).decode()}
            ),
        )
        review = review_proposal(encoded=forged, ctx=ctx)
        cosign = cosign_proposal(encoded=forged, ctx=ctx)
        assert review["safe_to_cosign"] is False
        assert "error" in cosign
        assert any("H1" in r for r in cosign["reasons"])

    def test_review_and_cosign_agree(self, app_ctx) -> None:
        """The verdict review reports is the verdict cosign enforces —
        one implementation, pinned from the outside."""
        ctx, app = app_ctx
        good = _proposal_to(app)
        forged = _tamper(
            good,
            lambda d: d["signatures"].update(
                {next(iter(d["signatures"])): base64.b64encode(b"\x11" * 64).decode()}
            ),
        )
        for encoded in (good, forged):
            review = review_proposal(encoded=encoded, ctx=ctx)
            cosign = cosign_proposal(encoded=encoded, ctx=ctx)
            assert review["safe_to_cosign"] == ("error" not in cosign)

    def test_unsigned_proposer_is_refused(self, app_ctx, alice) -> None:
        ctx, app = app_ctx
        proposal = start_proposal(
            alice,
            BlockType.COMMITMENT,
            "x",
            required_signers=frozenset({alice.id, _my_did(app)}),
        )
        # Strip the proposer's signature from the wire image.
        encoded = encode_proposal(proposal, public_keys={alice.id: alice.public_key})
        stripped = _tamper(encoded, lambda d: d["signatures"].clear())
        result = cosign_proposal(encoded=stripped, ctx=ctx)
        assert "error" in result


class TestH2RefuseWhatYouCannotDisplay:
    """Hash-only, stripped, binary, and oversized content all refuse the
    same way. The stripped case is the H4 mitigation: presence is not
    signed, so a stripped FULL arrives exactly like a genuine HASH_ONLY."""

    def test_hash_only_proposal_is_refused(self, app_ctx, alice) -> None:
        from synpareia.types import ContentMode

        ctx, app = app_ctx
        proposal = start_proposal(
            alice,
            BlockType.COMMITMENT,
            "secret terms",
            required_signers=frozenset({alice.id, _my_did(app)}),
            content_mode=ContentMode.HASH_ONLY,
        )
        encoded = encode_proposal(proposal, public_keys={alice.id: alice.public_key})
        result = cosign_proposal(encoded=encoded, ctx=ctx)
        assert "error" in result
        assert any("cannot read" in r for r in result["reasons"])

    def test_stripped_full_proposal_is_refused_identically(self, app_ctx) -> None:
        ctx, app = app_ctx
        encoded = _proposal_to(app, content="visible terms")
        stripped = _tamper(encoded, lambda d: d["block"].update({"content_b64": None}))
        result = cosign_proposal(encoded=stripped, ctx=ctx)
        assert "error" in result
        assert any("cannot read" in r for r in result["reasons"])

    def test_non_utf8_content_is_refused(self, app_ctx, alice) -> None:
        ctx, app = app_ctx
        proposal = start_proposal(
            alice,
            BlockType.COMMITMENT,
            b"\xff\xfe binary blob",
            required_signers=frozenset({alice.id, _my_did(app)}),
        )
        encoded = encode_proposal(proposal, public_keys={alice.id: alice.public_key})
        result = cosign_proposal(encoded=encoded, ctx=ctx)
        assert "error" in result

    def test_substituted_content_is_refused_at_decode_layer(self, app_ctx) -> None:
        """Show-A-sign-B: the SDK codec already refuses a content swap;
        pin that the tool surfaces it as an error rather than bypassing
        the decode path."""
        ctx, app = app_ctx
        encoded = _proposal_to(app, content="original terms")
        swapped = _tamper(
            encoded,
            lambda d: d["block"].update(
                {"content_b64": base64.b64encode(b"attacker terms").decode()}
            ),
        )
        result = cosign_proposal(encoded=swapped, ctx=ctx)
        assert "error" in result
        assert "signed_content" not in result


class TestFullRoundTrip:
    def test_two_party_commitment_assembles(self, app_ctx, alice) -> None:
        """The whole B1 story in one test: alice proposes over the wire,
        the app profile reviews and co-signs, alice assembles a block."""
        from synpareia.proposal import assemble_block

        ctx, app = app_ctx
        me = app.profile_manager.profile
        proposal = start_proposal(
            alice,
            BlockType.COMMITMENT,
            "bilateral commitment",
            required_signers=frozenset({alice.id, me.id}),
        )
        wire_out = encode_proposal(proposal, public_keys={alice.id: alice.public_key})

        review = review_proposal(encoded=wire_out, ctx=ctx)
        assert review["safe_to_cosign"] is True
        cosigned = cosign_proposal(encoded=wire_out, ctx=ctx)
        assert cosigned["ok"] is True

        back = decode_proposal(cosigned["encoded"])
        block = assemble_block(back.proposal, public_keys=back.public_keys)
        assert block.signature is not None
        assert dict(block.co_signatures)[me.id]


class TestReviewRound2:
    def test_tampered_after_you_signed_reports_tampering_not_already_signed(self, app_ctx) -> None:
        """Review finding (#523 r1): safety reasons outrank the already-signed
        short-circuit. A proposal tampered with AFTER this profile signed must
        refuse as tampering — 'you already signed' alone would read as more
        reassuring than warranted."""
        ctx, app = app_ctx
        signed = cosign_proposal(encoded=_proposal_to(app_ctx[1]), ctx=ctx)
        tampered = _tamper(
            signed["encoded"],
            lambda d: d["signatures"].update(
                {next(iter(d["signatures"])): base64.b64encode(b"\x22" * 64).decode()}
            ),
        )
        result = cosign_proposal(encoded=tampered, ctx=ctx)
        assert "error" in result
        assert result["error"] == "refusing to co-sign"
        assert any("H1" in r for r in result["reasons"])
        assert result["already_signed_by_you"] is True


class TestFinalizeProposal:
    def _fully_signed(self, app_ctx, alice, *, content: str = "bilateral terms") -> str:
        ctx, app = app_ctx
        proposal = start_proposal(
            alice,
            BlockType.COMMITMENT,
            content,
            required_signers=frozenset({alice.id, _my_did(app)}),
        )
        wire = encode_proposal(proposal, public_keys={alice.id: alice.public_key})
        return cosign_proposal(encoded=wire, ctx=ctx)["encoded"]

    def test_fully_signed_proposal_assembles(self, app_ctx, alice) -> None:
        ctx, app = app_ctx
        encoded = self._fully_signed(app_ctx, alice)
        result = finalize_proposal(encoded=encoded, ctx=ctx)
        assert result["ok"] is True
        assert sorted(result["signers"]) == sorted([alice.id, _my_did(app)])
        assert result["content"] == "bilateral terms"
        assert result["encoded"] == encoded

    def test_missing_signature_names_who_is_awaited(self, app_ctx, alice) -> None:
        ctx, app = app_ctx
        proposal = start_proposal(
            alice,
            BlockType.COMMITMENT,
            "x",
            required_signers=frozenset({alice.id, _my_did(app)}),
        )
        wire = encode_proposal(proposal, public_keys={alice.id: alice.public_key})
        result = finalize_proposal(encoded=wire, ctx=ctx)
        assert "error" in result
        assert result["awaiting"] == [_my_did(app)]

    def test_forged_signature_refuses_assembly(self, app_ctx, alice) -> None:
        ctx, _ = app_ctx
        encoded = self._fully_signed(app_ctx, alice)
        forged = _tamper(
            encoded,
            lambda d: d["signatures"].update(
                {next(iter(d["signatures"])): base64.b64encode(b"\x33" * 64).decode()}
            ),
        )
        result = finalize_proposal(encoded=forged, ctx=ctx)
        assert "error" in result
        assert "ok" not in result

    def test_witness_followup_absent_without_witness_client(self, app_ctx, alice) -> None:
        ctx, app = app_ctx
        assert app.witness_client is None
        encoded = self._fully_signed(app_ctx, alice)
        result = finalize_proposal(encoded=encoded, ctx=ctx, witness=True)
        assert result["ok"] is True
        assert result["witness_followup"]["tool"] is None

    def test_not_an_envelope_is_a_structured_error(self, app_ctx) -> None:
        ctx, _ = app_ctx
        assert "error" in finalize_proposal(encoded="plain text", ctx=ctx)

    def test_stripped_after_full_signing_refuses_assembly(self, app_ctx, alice) -> None:
        """Review finding (#525 r1): finalize was a new call site reopening
        the H4 seam — an envelope stripped AFTER every signature was
        collected would assemble into a permanently unreadable block. H2
        applies at finalize exactly as at cosign."""
        ctx, _ = app_ctx
        encoded = self._fully_signed(app_ctx, alice)
        stripped = _tamper(encoded, lambda d: d["block"].update({"content_b64": None}))
        result = finalize_proposal(encoded=stripped, ctx=ctx)
        assert "error" in result
        assert "ok" not in result
        assert any("cannot read" in r for r in result["reasons"])

    def test_witness_followup_present_with_witness_client(self, app_ctx, alice) -> None:
        ctx, app = app_ctx
        encoded = self._fully_signed(app_ctx, alice, content="witnessed terms")
        app.witness_client = object()  # only presence is checked
        result = finalize_proposal(encoded=encoded, ctx=ctx, witness=True)
        assert result["witness_followup"]["tool"] == "witness_seal_timestamp"
        assert result["witness_followup"]["params"]["block_hash_hex"] == result["block_hash_hex"]


class TestExpiry:
    """H3 (operator ruling 2026-08-20): optional caller-supplied expires_at,
    enforced at the tool layer — review reports, cosign and finalize refuse."""

    PAST = "2020-01-01T00:00:00Z"
    FUTURE = "2099-01-01T00:00:00Z"

    # -- creation ----------------------------------------------------------

    def test_propose_with_future_expiry_carries_it_in_signed_metadata(self, app_ctx, bob) -> None:
        ctx, _ = app_ctx
        result = propose_commitment(
            content="time-bounded terms", cosigner_dids=[bob.id], ctx=ctx, expires_at=self.FUTURE
        )
        assert result["ok"] is True
        assert result["expires_at"] == self.FUTURE
        decoded = decode_proposal(result["encoded"])
        assert decoded.proposal.block.metadata["expires_at"] == self.FUTURE

    # Regex-shaped but not real calendar instants — these pass the shape gate
    # and must be caught by the calendar gate, as a refusal, never a crash
    # (#527 review must-fix: an unhandled ValueError here was reachable from a
    # counterparty-supplied envelope).
    CALENDAR_INVALID = (
        "2026-13-01T00:00:00Z",  # month 13
        "2026-02-30T00:00:00Z",  # Feb 30th
        "2026-01-01T25:00:00Z",  # hour 25
        "2026-01-01T00:61:00Z",  # minute 61
    )

    def test_propose_rejects_malformed_expires_at(self, app_ctx, bob) -> None:
        ctx, _ = app_ctx
        shape_invalid = (
            "tomorrow",
            "2026-09-01",
            "2026-09-01T00:00:00+02:00",
            "2026-09-01T00:00:00",
        )
        for bad in shape_invalid + self.CALENDAR_INVALID:
            result = propose_commitment(
                content="x", cosigner_dids=[bob.id], ctx=ctx, expires_at=bad
            )
            assert "error" in result, f"accepted {bad!r}"

    def test_propose_rejects_expiry_already_in_the_past(self, app_ctx, bob) -> None:
        ctx, _ = app_ctx
        result = propose_commitment(
            content="x", cosigner_dids=[bob.id], ctx=ctx, expires_at=self.PAST
        )
        assert "error" in result

    # D2 dojo finding F2 (2026-08-20): a time-comparison refusal that does
    # not say what "now" was strands the caller — the refused live entity
    # did not connect its own shell clock to the verifier's, and recovered
    # only by minting a throwaway commitment as a clock oracle. Both
    # refusals must name the instant they compared against.

    def test_past_expiry_refusal_names_the_signer_clock(self, app_ctx, bob) -> None:
        ctx, _ = app_ctx
        result = propose_commitment(
            content="x", cosigner_dids=[bob.id], ctx=ctx, expires_at=self.PAST
        )
        assert "now, by this signer's clock:" in result["error"]
        assert re.search(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", result["error"])

    def test_expired_refusal_names_the_verifier_clock(self, app_ctx) -> None:
        ctx, app = app_ctx
        encoded = _proposal_to(app, metadata={"expires_at": self.PAST})
        review = review_proposal(encoded=encoded, ctx=ctx)
        expired = [r for r in review["reasons"] if "expired" in r]
        assert expired
        assert "now, by this verifier's local clock:" in expired[0]
        assert re.search(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", expired[0])

    # -- the three enforcement sites ---------------------------------------

    def test_unexpired_proposal_reviews_and_cosigns_normally(self, app_ctx) -> None:
        ctx, app = app_ctx
        encoded = _proposal_to(app, metadata={"expires_at": self.FUTURE})
        review = review_proposal(encoded=encoded, ctx=ctx)
        assert review["safe_to_cosign"] is True
        assert review["expires_at"] == self.FUTURE
        assert cosign_proposal(encoded=encoded, ctx=ctx)["ok"] is True

    def test_expired_proposal_review_reports_and_cosign_refuses(self, app_ctx) -> None:
        ctx, app = app_ctx
        encoded = _proposal_to(app, metadata={"expires_at": self.PAST})
        review = review_proposal(encoded=encoded, ctx=ctx)
        assert review["safe_to_cosign"] is False
        assert any("expired" in r for r in review["reasons"])
        result = cosign_proposal(encoded=encoded, ctx=ctx)
        assert "error" in result
        assert "ok" not in result

    def test_proposal_that_expires_before_finalize_refuses_assembly(self, app_ctx, alice) -> None:
        """The third call site, named by the ruling: a proposal that expired
        between the last cosign and finalize must not assemble — enforcing
        expiry at review and cosign only would reopen the same seam H2's
        finalize enforcement closed (#525)."""
        ctx, app = app_ctx
        proposal = start_proposal(
            alice,
            BlockType.COMMITMENT,
            "terms that lapsed",
            required_signers=frozenset({alice.id, _my_did(app)}),
            metadata={"expires_at": self.PAST},
        )
        # Sign via the SDK directly — the tool would refuse, and the point is
        # a fully-signed envelope arriving at finalize after its instant.
        signed = sign_proposal(proposal, app.profile_manager.profile)
        wire = encode_proposal(
            signed,
            public_keys={
                alice.id: alice.public_key,
                _my_did(app): app.profile_manager.profile.public_key,
            },
        )
        result = finalize_proposal(encoded=wire, ctx=ctx)
        assert "error" in result
        assert "ok" not in result
        assert any("expired" in r for r in result["reasons"])

    # -- malformed is refusal, never immortality ----------------------------

    def test_malformed_expiry_refuses_rather_than_meaning_no_expiry(self, app_ctx) -> None:
        """Corrupting one field must not disable the protection — and a
        shape-valid-but-calendar-invalid value from a counterparty envelope
        must be a REFUSAL, never an unhandled exception (#527 review)."""
        ctx, app = app_ctx
        for bad in ("garbage", "2026-09-01", 42, None, *self.CALENDAR_INVALID):
            encoded = _proposal_to(app, metadata={"expires_at": bad})
            review = review_proposal(encoded=encoded, ctx=ctx)
            assert review["safe_to_cosign"] is False, f"treated {bad!r} as well-formed"
            result = cosign_proposal(encoded=encoded, ctx=ctx)
            assert "error" in result, f"cosigned over malformed expiry {bad!r}"
            finalize = finalize_proposal(encoded=encoded, ctx=ctx)
            assert "ok" not in finalize, f"finalized over malformed expiry {bad!r}"

    def test_absent_expiry_means_never_expires_not_a_default_ttl(self, app_ctx) -> None:
        ctx, app = app_ctx
        encoded = _proposal_to(app, metadata={"note": "no expires_at key here"})
        review = review_proposal(encoded=encoded, ctx=ctx)
        assert review["safe_to_cosign"] is True
        assert review["expires_at"] is None

    # -- what the signatures cover ------------------------------------------

    def test_tampering_expires_at_after_signing_is_refused(self, app_ctx) -> None:
        """metadata sits under metadata_hash inside the signing envelope, so
        extending a deadline in transit breaks verification — that coverage is
        the ruling's premise for expiry not being a format change."""
        ctx, app = app_ctx
        encoded = _proposal_to(app, metadata={"expires_at": self.PAST})
        extended = _tamper(
            encoded, lambda d: d["block"]["metadata"].update({"expires_at": self.FUTURE})
        )
        result = cosign_proposal(encoded=extended, ctx=ctx)
        assert "error" in result
        assert "ok" not in result

    # -- the stated limitation, pinned --------------------------------------

    def test_expiry_compares_against_the_verifier_local_clock(self, app_ctx, monkeypatch) -> None:
        """WITNESS TEST for the limitation, not a defect: expiry narrows a
        replay window and is NOT a security guarantee, because the only time
        source is the verifier's own clock. A verifier whose clock reads
        earlier than the instant will co-sign an expired proposal.

        If enforcement ever moves to a trusted time source (witness-anchored
        time), this test FAILS — and the limitation text in the module
        docstring and the refusal message must be rewritten with it.
        """
        from datetime import UTC, datetime

        from synpareia_trust_mcp.tools import cosign as cosign_module

        ctx, app = app_ctx
        encoded = _proposal_to(app, metadata={"expires_at": self.PAST})
        monkeypatch.setattr(cosign_module, "_utcnow", lambda: datetime(2019, 1, 1, tzinfo=UTC))
        result = cosign_proposal(encoded=encoded, ctx=ctx)
        assert result["ok"] is True, (
            "an expired proposal was refused despite a verifier clock before "
            "the instant — enforcement no longer uses the local clock alone, "
            "so the stated limitation is stale and must be rewritten"
        )


class TestContentBoundary:
    """Carried from #523 round 2: the cap refuses at exactly cap+1 and
    accepts at exactly cap, on both the outbound and inbound side."""

    def test_propose_accepts_exactly_the_cap(self, app_ctx, bob) -> None:
        ctx, _ = app_ctx
        result = propose_commitment(content="a" * (64 * 1024), cosigner_dids=[bob.id], ctx=ctx)
        assert result.get("ok") is True

    def test_propose_refuses_one_byte_over(self, app_ctx, bob) -> None:
        ctx, _ = app_ctx
        result = propose_commitment(content="a" * (64 * 1024 + 1), cosigner_dids=[bob.id], ctx=ctx)
        assert "error" in result

    def test_cosign_accepts_inbound_content_at_exactly_the_cap(self, app_ctx) -> None:
        ctx, app = app_ctx
        encoded = _proposal_to(app, content="b" * (64 * 1024))
        assert cosign_proposal(encoded=encoded, ctx=ctx)["ok"] is True

    def test_cosign_refuses_inbound_content_one_byte_over(self, app_ctx) -> None:
        ctx, app = app_ctx
        encoded = _proposal_to(app, content="b" * (64 * 1024 + 1))
        result = cosign_proposal(encoded=encoded, ctx=ctx)
        assert "error" in result
        assert any("display cap" in r for r in result["reasons"])
