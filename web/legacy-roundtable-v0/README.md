# Roundtable · full frontend

Roundtable supersedes Spaces as the conversation view. This package includes the production reader, demo, source artwork, deployment, tests and fixtures. The backend financial engine is separate.

**Jev**  
Rule-based code. No AI.

## What to open

| Path | Use |
| --- | --- |
| dist/index.html | Production entry point served on the same origin as the run API |
| dist/adapter.js | Production transport, sequence cursor and retry handling |
| web/ | Editable source. protocol.js enforces the event contract |
| tests/replay.ndjson | A complete fictional run from run_started to run_finished |
| tests/ui.cjs, tests/engine.cjs, tests/http.cjs | UI, offline checks and replay-handler tests |
| docs/roundtable-events.md | Wire contract and scene mapping |
| Roundtable.html | Standalone fictional demo only |

## Review the production build

Use Node 20 or later from this folder. No package installation is needed.

```sh
node build.cjs
node tests/engine.cjs
node tests/ui.cjs
node tests/http.cjs
```

The HTTP test uses the real production adapter and fixture handler in-process. On a machine with loopback access, run `node tests/http.cjs --socket` to exercise HTTP over a local port.

Run `node tests/replay-server.cjs` and open [the local fixture](http://127.0.0.1:8765). Enter **ASTER**, select a horizon and leave the question blank. Start the run. After the verdict, the fixture pauses for one question. Select Remy and ask “What about margins?” The fixture emits a handoff to Theo, then final usage. This service supports only fictional ASTER. Stop it with Ctrl+C. The file replay ends directly with run_finished. The fixture server inserts a pause and follow-up before that ending to test commands.

## Production

Serve only **dist/**. Its allowlist includes index.html, two WebP sheets, desk.css, desk.js, protocol.js, panel.js and adapter.js. The demo, original PNGs, tests and local verifier are excluded. Do not deploy the fixture server.

The server owns the facts, rounding, units, periods, verification, routing, run caps and confidence. The UI checks the consistency of the stored verdict with its stored claim codes. It never rechecks financial values in production. Only the server can enforce the integrity of the event log.

Stop interrupts the local reader. Resume log requests unseen events. Neither action modifies the server run. New session discards local playback state. A protocol failure, run_failed or run_finished closes playback until New session.

## Offline demo

Open Roundtable.html directly. Choose **Brief the team** for one three-claim report, **Recheck with Jev** for a correction, or **Check a finding with Jev** to compare a draft with the fictional filing. The user form always tags its results user_supplied and cannot modify evidence, proofs or confidence. The demo keeps its case open for further local checks. It makes no model calls.

## Legacy Spaces files

The original Spaces sources were absent from the Roundtable archive. This package includes supersession notices. For an external kit, preview the legacy annotation script with `node scripts/mark-spaces.cjs KIT_ROOT`. The optional `--apply` flag adds the notice to matched legacy files.
