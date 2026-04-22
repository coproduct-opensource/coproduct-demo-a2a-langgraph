# a2a-langgraph — reference integration

A LangGraph-based external agent that calls
[coproduct.fly.dev](https://coproduct.fly.dev) through the
A2A v1.0 protocol and verifies every response using the
`coproduct.provable-coordination.v1` extension.

## What it shows

1. **Discovery.** Fetch the Agent Card at
   `/.well-known/agent.json` and extract the server's ed25519
   public key from the extension config. No out-of-band secrets.
2. **Call.** Invoke `message/send` via the `coproduct-a2a` Python
   SDK. The SDK auto-verifies the signed
   `ProvableCoordinationManifest` on every success response.
3. **Branch.** A downstream LangGraph node consumes the verified
   manifest — specifically `hydrate_log_rev` and
   `cohort_witnesses` — and produces a deterministic summary.
   Anything that arrives at the summarize node has passed
   signature verification.

The point: making `hydrate_log_rev` part of graph state means a
downstream LLM call can cite it ("proceeding based on revision
<n> with <k> cohort witnesses"), so the verification isn't a
decorative suffix — it's load-bearing on what the agent does
next.

## Run it

```bash
# From the repo root
cd demos/a2a-langgraph

# Installs the demo plus coproduct-a2a (local path) and langgraph.
uv sync

# Against the live Fly deployment (default)
uv run a2a-langgraph-demo

# Or against staging / a local server
uv run a2a-langgraph-demo --target http://localhost:8080
```

Expected output (values change with every run because
`hydrate_log_rev` increments on each write):

```
VERIFIED_MANIFEST: hydrate_log_rev=1234 cohort_witness_hash=a1b2c3d4e5f6a7b8
GRAPH_OK: summary=verified by 0 cohort witness(es); revision 1234
```

Exit code `0` means (a) the Agent Card declared the extension,
(b) the signature on the returned manifest verified against the
advertised pubkey, and (c) the downstream graph node consumed
the manifest without raising.

## The 15-minute path for your own agent

1. **Add the SDK.** `uv add coproduct-a2a` (or pip install
   `coproduct-a2a` once we publish to PyPI).
2. **Discover.** Copy `fetch_server_pubkey` from
   `src/a2a_langgraph/main.py`. Ten lines; no external
   dependency beyond `httpx`.
3. **Build a client.** `Client(endpoint=..., server_public_key=pk,
   verify_on_receive=True)`. The default verification behavior is
   what you want — it raises `InvalidSignature` before the
   response reaches your code if the server sent a bad manifest.
4. **Wrap the node.** `ProvableCoordinationNode(client)` from
   `coproduct_a2a.langgraph` is a drop-in LangGraph node. State
   keys it expects: `message`. State keys it writes: `a2a_task`,
   `provenance_manifest`.
5. **Consume downstream.** Branch your graph on
   `state["provenance_manifest"]["hydrate_log_rev"]` or
   `cohort_witnesses` — or just fail closed if the field is
   `None` (see `summarize` in `main.py`).

That's the whole integration. The demo adds ~60 lines of
application logic on top of the SDK.

## Why the graph shape matters

This isn't "call one endpoint, verify signature, done." The
LangGraph runtime lets you compose the coordination node with
upstream planning + downstream decision nodes while keeping the
verification step non-bypassable: every edge that exits the
`coordinate` node has a manifest attached, and the signature
was checked before the edge fired. A forged manifest can never
reach `summarize`.

## Files

```
src/a2a_langgraph/
├── __init__.py
└── main.py      # graph definition + CLI + discovery
```

That's all. Eighty-five lines of application code on top of the
SDK + LangGraph. The graph is `plan → coordinate → summarize`,
with `coordinate = ProvableCoordinationNode(Client(...))`.

## Troubleshooting

- **`FAIL: Agent Card discovery — ...`** — the server URL is
  wrong or the server is down. Try
  `curl https://coproduct.fly.dev/.well-known/agent.json`
  first.
- **`FAIL: manifest signature rejected`** — the server's public
  key on the Agent Card doesn't match the key it signed with.
  This is the correct behavior if the server was tampered with;
  report it to the server operator.
- **`FAIL: graph raised — provenance_manifest missing`** — the
  server responded without a manifest (e.g. it's running without
  a signing keypair). For this demo, that's fatal. In your own
  agent you can decide whether missing-manifest is acceptable.

## License

MIT.
