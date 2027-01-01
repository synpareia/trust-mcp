"""The fuzz suite's "every tool" claim, derived instead of asserted.

`test_fuzz_tool_inputs.py` opens with "Fuzzing suite for every trust-toolkit
tool" and then hand-imports a list — a quantifier over a set sitting beside a
sample (CLAUDE.md §3). Measured on 2026-08-20, 21 of 39 registered tools were
not exercised by any fuzz test, and nothing could fail because of it: a new
tool parsing attacker-controlled input could land unfuzzed while the suite
stayed green.

This test derives both sides — the registered tool set from the live server,
the exercised set from the fuzz file's AST — and pins the difference as an
explicit, dated known-gap list. It fails in BOTH directions: a new tool that
is neither fuzzed nor deliberately added here, and a pinned tool that gains
fuzz coverage without being removed here (so the gap list cannot rot into
overstating the gap).

Being on this list is a recorded debt, not an exemption. Tools that parse
counterparty-controlled bytes should never be added to it.
"""

from __future__ import annotations

import ast
from pathlib import Path

# Measured 2026-08-20 (B1 slice 2). Grouped by why they are less urgent than
# the envelope-parsing tools the same commit fuzzed — not by being safe.
KNOWN_UNFUZZED: frozenset[str] = frozenset(
    {
        # Local-store CRUD over caller-owned data; inputs are not
        # counterparty-controlled at this layer.
        "add_evaluation",
        "find_evaluations",
        "forget_counterparty",
        "recall_counterparty",
        "remember_counterparty",
        # Network/provider fan-out; failure shape is dominated by provider
        # stubs rather than input parsing.
        "attested_reputation",
        "check_media_signals",
        "network_reputation",
        "get_profile",
        "record_interaction",
        "set_reputation_consent",
        # Directory profile lifecycle.
        "delete_profile",
        "delete_profile_history",
        "disable_persistence",
        "enable_persistence",
        "publish_profile",
        "update_profile_policy",
        # Tier-4 envelope pair — decode_signed DOES parse counterparty
        # bytes and is the highest-priority promotion off this list.
        "decode_signed",
        "encode_signed",
        # Witness blind-conclusion pair.
        "witness_get_blind",
        "witness_submit_blind",
    }
)

_FUZZ_FILE = Path(__file__).parent / "test_fuzz_tool_inputs.py"


def _registered_tools() -> set[str]:
    from synpareia_trust_mcp.server import mcp

    return set(mcp._tool_manager._tools)


def _fuzz_exercised(registered: set[str]) -> set[str]:
    """Tool names actually CALLED somewhere in the fuzz file's AST.

    Imports alone do not count — an imported-but-never-called tool is
    exactly the vacuous coverage this file exists to refuse.
    """
    tree = ast.parse(_FUZZ_FILE.read_text())
    called: set[str] = set()
    for node in ast.walk(tree):
        # Bare-name calls only. The fuzz file imports every tool directly,
        # so `tool(...)` is the one calling shape that counts; accepting
        # attribute calls would let `some_mock.get_profile()` satisfy the
        # check with no real fuzzing behind it.
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in registered
        ):
            called.add(node.func.id)
    return called


def test_every_registered_tool_is_fuzzed_or_a_pinned_known_gap() -> None:
    registered = _registered_tools()
    exercised = _fuzz_exercised(registered)

    unaccounted = registered - exercised - KNOWN_UNFUZZED
    assert not unaccounted, (
        f"tools neither fuzzed nor pinned as a known gap: {sorted(unaccounted)}. "
        "Add fuzz coverage in test_fuzz_tool_inputs.py — or, if genuinely "
        "deferrable, pin them in KNOWN_UNFUZZED with a dated reason. A tool "
        "that parses counterparty-controlled bytes gets coverage, not a pin."
    )

    stale_pins = KNOWN_UNFUZZED & exercised
    assert not stale_pins, (
        f"pinned as unfuzzed but now exercised: {sorted(stale_pins)}. "
        "Remove them from KNOWN_UNFUZZED so the gap list stays true."
    )

    ghost_pins = KNOWN_UNFUZZED - registered
    assert not ghost_pins, (
        f"pinned tools that are not registered at all: {sorted(ghost_pins)}. "
        "Stale entry or typo — a pin must name a real tool."
    )
