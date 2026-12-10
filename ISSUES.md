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
- V2-012 open - Radar skill: tell when new devices are around (carry over v1 nyx_hrd fixes).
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
