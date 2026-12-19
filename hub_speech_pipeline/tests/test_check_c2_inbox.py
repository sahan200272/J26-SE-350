"""tools.check_c2_inbox: finds missing, broken and good deliveries (uses C2's real parser)."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from hub_speech_pipeline.tests.test_structured import MANIFEST, SID, processed
from hub_speech_pipeline.tools import check_c2_inbox


class CheckTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.inbox, self.outputs, self.c2 = root / "inbox", root / "out", root / "c2"
        for d in (self.inbox / SID, self.inbox / "20261020T191123_9d87", self.outputs, self.c2):
            d.mkdir(parents=True)
        (self.inbox / SID / f"{SID}_manifest.json").write_text(json.dumps(MANIFEST), encoding="utf-8")
        (self.inbox / "20261020T191123_9d87" / "20261020T191123_9d87_manifest.json").write_text("{}")
        rec, (_, markdown, errors) = processed()
        self.assertEqual(errors, [])
        (self.c2 / f"{SID}.c1.json").write_text(json.dumps(rec), encoding="utf-8")
        (self.c2 / f"{SID}.c2.md").write_text(markdown, encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def run_check(self) -> tuple[int, dict]:
        out = Path(self.tmp.name) / "report.json"
        with contextlib.redirect_stdout(io.StringIO()):
            code = check_c2_inbox.main(["--inbox", str(self.inbox), "--outputs", str(self.outputs),
                                        "--c2-inbox", str(self.c2), "--out", str(out)])
        return code, json.loads(out.read_text(encoding="utf-8"))

    def test_good_and_missing(self):
        code, report = self.run_check()
        self.assertEqual(code, 1)
        self.assertEqual(report["problems"], ["20261020T191123_9d87"])
        good = next(r for r in report["rows"] if r["session"] == SID)
        self.assertEqual(good["c2"]["turns"], good["turns"])
        self.assertEqual(good["schema_errors"], [])

    def test_broken_markdown_is_reported(self):
        (self.c2 / f"{SID}.c2.md").write_text("not a transcript line\n", encoding="utf-8")
        (self.inbox / "20261020T191123_9d87" / "20261020T191123_9d87_manifest.json").unlink()
        code, report = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("C2 parser rejected", next(r for r in report["rows"] if r["session"] == SID)["problem"])

    def test_no_speech_kept_in_outbox_is_fine(self):
        from hub_speech_pipeline.structured.processor import SessionProcessor
        from hub_speech_pipeline.ner.rules import RuleTagger
        from hub_speech_pipeline.tests.test_structured import Sink, session_doc

        sid = "20261020T191123_9d87"
        doc = session_doc() | {"session_id": sid}
        for c in doc["chunks"]:
            c["segments"] = []
        sink = Sink()
        rec = SessionProcessor(RuleTagger(), sink, log=lambda m: None).process(
            doc, dict(MANIFEST, session_id=sid), {})
        self.assertEqual(rec["status"], "no_speech")
        (self.outputs / sid / "c2").mkdir(parents=True)
        (self.outputs / sid / "c2" / f"{sid}.c1.json").write_text(json.dumps(rec), encoding="utf-8")
        (self.outputs / "c2_delivery.json").write_text(json.dumps({"records": {sid: {"status": "no_speech"}}}))
        code, report = self.run_check()
        self.assertEqual((code, report["problems"]), (0, []))
        row = next(r for r in report["rows"] if r["session"] == sid)
        self.assertEqual((row["status"], row["record_location"]), ("no_speech", "c1 outbox (no speech)"))

    def test_leftover_partial_file_fails(self):
        (self.inbox / "20261020T191123_9d87" / "20261020T191123_9d87_manifest.json").unlink()
        (self.c2 / "x.c2.md.partial").write_text("")
        code, report = self.run_check()
        self.assertEqual((code, report["problems"], len(report["partial_files"])), (1, [], 1))


if __name__ == "__main__":
    unittest.main()
