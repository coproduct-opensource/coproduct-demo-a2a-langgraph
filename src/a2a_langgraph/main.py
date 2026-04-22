"""Reference LangGraph integration — runnable entrypoint.

Run against the live deployment::

    uv run a2a-langgraph-demo

Or point at a local / staging server::

    uv run a2a-langgraph-demo --target http://localhost:8080

Output format is stable so the oracle can grep for tokens:

    VERIFIED_MANIFEST: hydrate_log_rev=<int> cohort_witness_hash=<hex>
    GRAPH_OK: summary=<short string>

Exit codes:
    0  — graph ran end-to-end and the manifest verified
    1  — Agent Card fetch failed, signature failed, or graph raised
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import sys
from typing import Any, Optional, TypedDict

import httpx
from langgraph.graph import END, START, StateGraph

from coproduct_a2a import EXTENSION_URI, Client, InvalidSignature
from coproduct_a2a.langgraph import ProvableCoordinationNode

# ─── state shape ─────────────────────────────────────────────────


class GraphState(TypedDict, total=False):
    """Keys the graph reads / writes.

    The names match what ProvableCoordinationNode expects (``message``)
    and produces (``a2a_task``, ``provenance_manifest``), plus the
    fields the downstream ``summarize`` node populates. Using a
    TypedDict keeps IDE autocomplete + type-checker happy; the
    LangGraph runtime treats it as an ordinary dict.
    """

    # Input — picked up by the ``plan`` node.
    user_ask: str

    # Populated by ``plan`` — what ProvableCoordinationNode forwards.
    message: str

    # Populated by ProvableCoordinationNode.
    a2a_task: Optional[dict]
    provenance_manifest: Optional[dict]

    # Populated by ``summarize``.
    hydrate_log_rev: Optional[int]
    cohort_witness_hash: Optional[str]
    summary: str


# ─── nodes ───────────────────────────────────────────────────────


def plan(state: GraphState) -> dict:
    """Upstream node — turns a user ask into the message text the
    coordination node will send. In a real agent this is where an
    LLM call lives; here we deterministically format it so the oracle
    can assert on stable output."""
    ask = state.get("user_ask", "default ask from a2a-langgraph demo")
    return {"message": f"[a2a-langgraph demo] {ask}"}


def summarize(state: GraphState) -> dict:
    """Downstream node — consumes the verified manifest and produces
    a deterministic summary. This is the 'feeds cohort witnesses
    into the next tool call' bullet from the requirement spec: the
    summary incorporates fields from the *verified* manifest, so a
    forged manifest would either fail signature verification earlier
    (upstream `Client.send_message` raises) or produce a different
    hash."""
    manifest = state.get("provenance_manifest")
    if manifest is None:
        # Server didn't attach a manifest — fail closed. Downstream
        # code in production should decide whether missing-manifest
        # is fatal (it is for provable-coordination) vs. opt-in.
        raise RuntimeError(
            "provenance_manifest missing; the server may be running "
            "without a signing keypair or the extension wasn't "
            "declared. This demo requires signed coordination."
        )

    hydrate_log_rev = manifest.get("hydrate_log_rev")
    if not isinstance(hydrate_log_rev, int):
        raise RuntimeError(
            f"manifest.hydrate_log_rev must be an int; got {hydrate_log_rev!r}"
        )

    # Canonicalize cohort witnesses into a stable digest — lets
    # downstream nodes / tests pin a single short token instead of
    # a full witness list. JCS-style sort keys ensures the hash is
    # reproducible regardless of dict iteration order.
    witnesses = manifest.get("cohort_witnesses") or []
    blob = json.dumps(witnesses, sort_keys=True, separators=(",", ":"))
    witness_hash = hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]

    summary = (
        f"verified by {len(witnesses)} cohort witness(es); "
        f"revision {hydrate_log_rev}"
    )

    return {
        "hydrate_log_rev": hydrate_log_rev,
        "cohort_witness_hash": witness_hash,
        "summary": summary,
    }


# ─── graph factory ───────────────────────────────────────────────


def build_graph(client: Client):
    """Three-node state graph: plan → coordinate → summarize.

    Exposed as a factory so tests / oracles can inject a mock client.
    The ProvableCoordinationNode raises InvalidSignature inside
    send_message when the manifest doesn't verify; we let that
    propagate — a silent fallback would defeat the point.
    """
    graph = StateGraph(GraphState)
    graph.add_node("plan", plan)
    graph.add_node("coordinate", ProvableCoordinationNode(client))
    graph.add_node("summarize", summarize)
    graph.add_edge(START, "plan")
    graph.add_edge("plan", "coordinate")
    graph.add_edge("coordinate", "summarize")
    graph.add_edge("summarize", END)
    return graph.compile()


# ─── Agent Card discovery ────────────────────────────────────────

DEFAULT_TARGET = "https://coproduct.fly.dev"


def fetch_server_pubkey(target_base_url: str, timeout: float) -> bytes:
    """Fetch the Agent Card and extract the server's ed25519 pubkey
    from the provable-coordination extension config. Raises
    RuntimeError with a clear message on any failure — callers
    should let it propagate; there is no fallback to trust-on-first-use."""
    url = target_base_url.rstrip("/") + "/.well-known/agent.json"
    resp = httpx.get(url, timeout=timeout)
    resp.raise_for_status()
    card = resp.json()

    extensions = card.get("extensions") or []
    ext = next((e for e in extensions if e.get("uri") == EXTENSION_URI), None)
    if ext is None:
        raise RuntimeError(
            f"Agent Card at {url} does not declare the provable-coordination "
            f"extension ({EXTENSION_URI}); this server cannot be used with "
            "this demo."
        )
    pubkey_str: Any = (ext.get("config") or {}).get("provenance_signer_pubkey")
    if not isinstance(pubkey_str, str) or not pubkey_str.startswith("ed25519:"):
        raise RuntimeError(
            "extension config must carry provenance_signer_pubkey as "
            f"'ed25519:<b64url>'; got {pubkey_str!r}"
        )
    raw = pubkey_str[len("ed25519:") :]
    pad = "=" * (-len(raw) % 4)
    pubkey = base64.urlsafe_b64decode(raw + pad)
    if len(pubkey) != 32:
        raise RuntimeError(
            f"ed25519 pubkey must be 32 bytes; got {len(pubkey)} bytes"
        )
    return pubkey


# ─── main ────────────────────────────────────────────────────────


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="a2a-langgraph-demo",
        description=(
            "Run a reference LangGraph integration against a Coproduct "
            "A2A server. Discovers the server's public key via the "
            "Agent Card, calls message/send through the SDK, verifies "
            "the ProvableCoordinationManifest, and feeds the cohort "
            "witnesses into a downstream graph node."
        ),
    )
    parser.add_argument(
        "--target",
        default=DEFAULT_TARGET,
        help=f"Base URL of the A2A server (default: {DEFAULT_TARGET})",
    )
    parser.add_argument(
        "--ask",
        default="hello from the LangGraph reference demo",
        help="The user_ask passed into the graph (default demo string)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=30.0,
        help="HTTP timeout in seconds (default: 30.0)",
    )
    args = parser.parse_args(argv)

    try:
        pubkey = fetch_server_pubkey(args.target, args.timeout)
    except Exception as exc:
        print(f"FAIL: Agent Card discovery — {exc}", file=sys.stderr)
        return 1

    endpoint = args.target.rstrip("/") + "/a2a"
    client = Client(
        endpoint=endpoint,
        server_public_key=pubkey,
        verify_on_receive=True,
        timeout=args.timeout,
    )

    graph = build_graph(client)

    try:
        result = graph.invoke({"user_ask": args.ask})
    except InvalidSignature as exc:
        print(f"FAIL: manifest signature rejected — {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"FAIL: graph raised — {exc}", file=sys.stderr)
        return 1
    finally:
        client.close()

    hydrate_log_rev = result.get("hydrate_log_rev")
    witness_hash = result.get("cohort_witness_hash")
    summary = result.get("summary", "")

    print(
        f"VERIFIED_MANIFEST: hydrate_log_rev={hydrate_log_rev} "
        f"cohort_witness_hash={witness_hash}"
    )
    print(f"GRAPH_OK: summary={summary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
