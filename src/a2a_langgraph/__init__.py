"""Reference LangGraph integration for Coproduct A2A.

This demo shows how an external agent author wires their LangGraph
state machine to a Coproduct A2A server such that:

1. The server's public key is discovered via the A2A Agent Card
   (`/.well-known/agent.json`), NOT out-of-band.
2. Every `message/send` response is verified — if the manifest
   signature fails, `Client` raises `InvalidSignature` before the
   response reaches downstream graph nodes.
3. Downstream nodes see the manifest as a first-class part of state
   and can branch on its contents (e.g. the cohort witnesses,
   hydrate_log_rev) the same way they branch on any LLM output.

Contract: the graph produces a deterministic summary string
containing the verified ``hydrate_log_rev`` and a stable hash of
the cohort witnesses. The oracle greps for those tokens.
"""

__version__ = "0.1.0"
