# MCP wrapper

- `cad-witness-mcp` (`src/cad_witness/mcp_server.py`) is a thin stdio
  adapter over `engine.verify_step` and the CLI report helpers. Keep
  verdict logic in the engine/report modules; do not shell out to the
  CLI.
- The optional extra is pinned to `mcp>=2.4.1,<2.5` (2.4.1 tested).
  `mcp` imports lazily in `create_server()` so a missing extra prints the
  install hint to stderr and exits 2 without a traceback; the core wheel
  stays free of the dependency.
- mcp 2.4.1 pre-parses JSON-looking strings for non-`str` tool
  arguments. `verify_step` reads raw
  `ctx.request_context.params["arguments"]` so a `spec_json` string gets
  a structured `INPUT_ERROR` instead of SDK coercion; `worker_timeout_s`
  is bounded to `(0, 86400]` seconds.
- Concurrent tool calls are serialized by a module-level
  `threading.Lock`. Each call still launches fresh isolated worker
  subprocesses and never shares `BatchWorkers`.
- MCP tests use the real client over stdio; one raw line-by-line
  subprocess test asserts stdout carries only valid JSON-RPC, sequential
  calls work in one process, and stdin close exits cleanly with no worker
  processes left.
