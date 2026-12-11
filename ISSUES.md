# NyxOS v2 issues

One list, kept in the repo. Every fix updates it in the same commit.
Status: open, parked, fixed. Started 2026-12-09.

## Bugs and known limits
- V2-001 open - Ledger chain is not signed: someone with file access could rewrite and re-hash it. Plan: sign the chain head with the chip key.
- V2-002 open - 5-second chip window also opens on a normal unlock; a script waiting at that moment could sign. Closed by Neural Gravity (Phase 2).
- V2-003 parked - Guard model advice paused: Qwen advised running the risky command. Fix design is fix.sh (rules write the command, model gives one filtered sentence).
- V2-004 open - Streamed tokens/sec reads low on short answers (display only).
- V2-005 open - python-cryptography 51.0.1 came from pkg, but its cffi 2.1.1 was built by pip for Python 3.14; a Python upgrade can break it (v1 ISSUE-035). Holds fail closed if it does: pkg install --reinstall python-cryptography.
- V2-006 open - Approved guard commands still land in bash history in plain text (bash itself writes it). Held commands do not.

## Phase 1 kernel, not built yet
- V2-007 fixed 2026-12-09 - Approval queue: pending, hold, approved, not approved, ran; chip-signed, fingerprint-gated, encrypted holds.
- V2-008 open - Capability box (BOXYN).
- V2-009 open - Startup check: every event type has a reader.
- V2-010 open - notify(severity, text) as a kernel primitive.
- V2-011 open - Decision: keep the ledger as JSONL, or move it to SQLite as the blueprint says.
- V2-012 open - Radar: stage 1 done 2026-12-10 (Wi-Fi, places, moving-with-you, sealed findings, v1 input contract). Stage 2: Bluetooth via the contract + address-change linking. Stage 3: camera makers, room sweep, locate.
- V2-013 open - Approval notification buttons (approve from the shade) not built; held items post a plain notification.

## Parked features
- V2-014 parked - wsp --lang flag for mixed-language speech (--mixed was rolled back).
- V2-015 parked - Wake word for wsp.
- V2-016 parked - Boot animation.
- V2-017 parked - Guard animation timing tweaks.

## Found while testing the approval queue (2026-12-10)
- V2-018 open - Guard "hits" ignores -n: git clean -fn is reported as if it would delete files.
- V2-019 open - Guard risk text for git clean says it deletes ignored files (recordings, models); only git clean -x does.
- V2-020 fixed 2026-12-10 - termux-fingerprint fails instantly on about every other call on the Fold 8; nyx_approve retries those, and only a real match passes.

## Found while building Radar stage 1 (2026-12-10)
- V2-021 open - termux-wifi-scaninfo may return Android's cached results; Android also limits how often apps can scan, so watch runs at most every 30 s.
- V2-022 open - Radar's place test needs a location fix; scans without one still find new networks but cannot show moving-with-you.
- V2-023 open - Vault key lives in memory while radar watch runs; a process dump of Termux during that time could read it.

## Memory (2026-12-10)
- V2-024 fixed 2026-12-10 - nyx_memory: one sealed memory for every job; provenance trust (OWASP ASI06), chip-signed facts from you, Merkle root in the ledger, FTS5 keyword search.
- V2-025 open - Meaning (vector) search: small embedding model on the GPU, vectors in the same SQLite file. v1 used 9,317-dim TF-IDF; FTS5 now does that job.
- V2-026 open - Wire memory context into nyx ask / chat (memory is ready; the model does not read it yet).
- V2-027 parked - Hyperbolic embeddings (HypRAG, HyperbolicRAG): promising for hierarchies, needs trained models; revisit later.
- V2-028 parked - v1 hypercube routing: only useful if Nyx spans several devices (phone + Mac Mini).
- V2-029 open - Radar labels Wi-Fi Direct devices (SSID "DIRECT-…", printers/TVs) as phone hotspots; they use locally administered addresses too. Fix with stage 3 maker lookup.
- V2-030 open - Termux:API pops an error report each time the chip refuses before a fingerprint lands (harmless; retried automatically). Quiet it.
