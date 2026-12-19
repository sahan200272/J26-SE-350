"""Delivery of C1 records to Component 2 with a local outbox and retries (proposal FR10, FR11).

Component 2 reads transcripts from files (``python -m agentic_core.segmentation <file.md>``
and ``scripts/demo_pipeline.py``); it has no network endpoint. Delivery is therefore a
**file hand-off into a folder C2 reads** (the C2 inbox), on the same machine or a LAN share,
never a cloud service:

1. Every record is first written to the **outbox** (``<outputs>/<session>/c2/``) and kept
   there: the local copy FR11 asks for.
2. A record that fails the contract checks is **rejected**: kept in the outbox with its
   errors, never delivered. A valid record of a recording with **no speech** (``status:
   no_speech``) has no Markdown (C2's parser needs at least one turn); it is kept in the outbox
   with ledger status ``no_speech`` and not delivered.
3. Delivery copies ``<id>.c1.json`` and then ``<id>.c2.md`` into the C2 inbox, each written
   to a temporary name and renamed (C2 never sees a half-written file; the Markdown, which C2
   opens, arrives last), reads both back and compares SHA-256, then runs the optional
   ``verify`` hook (the integration tests pass C2's own parser here).
4. A failed attempt (inbox missing or unwritable, verification failed) is logged in the
   ledger with its error and retried with exponential back-off (``base_delay_s`` doubling up
   to ``max_delay_s``) until it succeeds or is cancelled. The ledger
   (``<outputs>/c2_delivery.json``) survives restarts.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import time
from pathlib import Path
from typing import Callable

LEDGER_SCHEMA = "c1-c2-delivery-ledger/1.0"
PENDING, DELIVERED, REJECTED, CANCELLED = "pending", "delivered", "rejected", "cancelled"
NO_SPEECH = "no_speech"  # valid record, nothing for C2 to parse: kept in the outbox only


def _now_iso(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts).astimezone().isoformat(timespec="milliseconds")


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("." + path.name + ".partial")
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


class Delivery:
    def __init__(self, outputs: Path, c2_inbox: Path | None, verify: Callable[[Path, Path], None] | None = None,
                 base_delay_s: float = 5.0, max_delay_s: float = 600.0, clock: Callable[[], float] = time.time,
                 log: Callable[[str], None] = print):
        self.outputs = Path(outputs)
        self.c2_inbox = Path(c2_inbox) if c2_inbox else None
        self.verify, self.base, self.cap, self.clock, self.log = verify, base_delay_s, max_delay_s, clock, log
        self.ledger_path = self.outputs / "c2_delivery.json"
        if self.ledger_path.is_file():
            self.ledger = json.loads(self.ledger_path.read_text(encoding="utf-8"))
        else:
            self.ledger = {"schema_version": LEDGER_SCHEMA, "records": {}}

    def _save(self) -> None:
        _write_atomic(self.ledger_path, (json.dumps(self.ledger, indent=2) + "\n").encode("utf-8"))

    def outbox(self, rid: str) -> Path:
        return self.outputs / rid / "c2"

    # --- enqueue -------------------------------------------------------------------------

    def submit(self, record: dict, markdown: str | None, errors: list[str]) -> dict:
        """Writes the record (and Markdown) to the outbox, then tries to deliver it once."""
        rid = record["recording_id"]
        box = self.outbox(rid)
        json_bytes = (json.dumps(record, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        _write_atomic(box / f"{rid}.c1.json", json_bytes)
        files = [f"{rid}.c1.json"]
        if markdown is not None:
            _write_atomic(box / f"{rid}.c2.md", markdown.encode("utf-8"))
            files.append(f"{rid}.c2.md")
        now = self.clock()
        entry = {"files": files, "attempts": 0, "errors": [], "submitted_at": _now_iso(now),
                 "next_attempt_ts": now, "sha256": {f: _sha(box / f) for f in files}}
        if errors:
            entry |= {"status": REJECTED, "contract_errors": errors}
            self.log(f"[c2] {rid}: record rejected by the contract checks ({len(errors)} errors), kept in the outbox")
        elif markdown is None:
            entry["status"] = NO_SPEECH
            self.log(f"[c2] {rid}: no speech recognised, record kept in the outbox only")
        else:
            entry["status"] = PENDING
        self.ledger["records"][rid] = entry
        self._save()
        if entry["status"] == PENDING:
            self._attempt(rid)
        return self.ledger["records"][rid]

    # --- attempts ------------------------------------------------------------------------

    def _attempt(self, rid: str) -> bool:
        entry = self.ledger["records"][rid]
        now = self.clock()
        entry["attempts"] += 1
        entry["last_attempt_at"] = _now_iso(now)
        try:
            if self.c2_inbox is None:
                raise RuntimeError("no C2 inbox configured")
            if not self.c2_inbox.is_dir():
                raise FileNotFoundError(f"C2 inbox {self.c2_inbox} not reachable")
            box = self.outbox(rid)
            for name in entry["files"]:  # JSON first, Markdown (what C2 opens) last
                if _sha(box / name) != entry["sha256"][name]:
                    raise RuntimeError(f"outbox copy of {name} changed since submission")
                _write_atomic(self.c2_inbox / name, (box / name).read_bytes())
                if _sha(self.c2_inbox / name) != entry["sha256"][name]:
                    raise RuntimeError(f"{name}: read-back SHA-256 differs")
            if self.verify is not None:
                md = self.c2_inbox / f"{rid}.c2.md"
                self.verify(md, self.c2_inbox / f"{rid}.c1.json")
        except Exception as e:  # noqa: BLE001 - every failure is recorded and retried
            delay = min(self.cap, self.base * 2 ** (entry["attempts"] - 1))
            entry["errors"].append({"at": _now_iso(now), "error": f"{type(e).__name__}: {e}"})
            entry["errors"] = entry["errors"][-20:]
            entry["next_attempt_ts"] = now + delay
            entry["next_attempt_at"] = _now_iso(now + delay)
            self._save()
            self.log(f"[c2] {rid}: delivery attempt {entry['attempts']} failed ({e}); retry in {delay:.0f} s")
            return False
        entry["status"] = DELIVERED
        entry["delivered_at"] = _now_iso(self.clock())
        entry["delivered_to"] = str(self.c2_inbox)
        entry.pop("next_attempt_ts", None)
        entry.pop("next_attempt_at", None)
        self._save()
        self.log(f"[c2] {rid}: delivered to {self.c2_inbox} (attempt {entry['attempts']})")
        return True

    def retry_due(self) -> int:
        """Retries every pending record whose back-off has expired; returns deliveries made."""
        now = self.clock()
        done = 0
        for rid, entry in list(self.ledger["records"].items()):
            if entry["status"] == PENDING and entry.get("next_attempt_ts", 0) <= now:
                done += self._attempt(rid)
        return done

    def cancel(self, rid: str, reason: str) -> None:
        entry = self.ledger["records"][rid]
        if entry["status"] == PENDING:
            entry |= {"status": CANCELLED, "cancelled_at": _now_iso(self.clock()), "cancel_reason": reason}
            self._save()

    def pending(self) -> list[str]:
        return sorted(r for r, e in self.ledger["records"].items() if e["status"] == PENDING)

    def status(self, rid: str) -> dict | None:
        return self.ledger["records"].get(rid)
