"""Tests for WM-05 bounded LRU cache, freshness invalidation, and project isolation."""
from __future__ import annotations

import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from translator.cache import BoundedLruCache, CacheKey, file_stat_sig
from translator.worker import WorkerServer


def _call(srv: WorkerServer, out: io.StringIO, req_id: str, method: str, params: dict) -> dict:
    before = out.tell()
    srv.handle_line(json.dumps({"request_id": req_id, "method": method, "params": params}))
    out.seek(before)
    msg = json.loads(out.read().strip())
    out.seek(0, io.SEEK_END)
    return msg


class Wm05CacheTests(unittest.TestCase):
    def test_bounded_lru_evicts_oldest_and_tracks_stats(self) -> None:
        c = BoundedLruCache(max_entries=3)
        c.set("a", 1)
        c.set("b", 2)
        c.set("c", 3)
        self.assertEqual(c.get("a"), 1)  # touch 'a' so 'b' becomes oldest
        c.set("d", 4)
        self.assertIsNone(c.get("b"))
        self.assertEqual(c.get("a"), 1)
        st = c.stats()
        self.assertEqual(st["entries"], 3)
        self.assertEqual(st["evictions"], 1)
        self.assertEqual(st["hits"], 2)
        self.assertEqual(st["misses"], 1)

    def test_external_glossary_change_invalidates_worker_progress_cache(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            wd = root / "work"
            (wd / "state").mkdir(parents=True)
            xml = root / "m.xml"
            xml.write_bytes(b"<DocumentElement/>")
            (wd / "manifest.json").write_text(
                json.dumps(
                    {
                        "game": "skyrim",
                        "project_id": "p1",
                        "source_xml_sha256": hashlib.sha256(xml.read_bytes()).hexdigest(),
                    }
                ),
                encoding="utf-8",
            )
            gloss = wd / "state" / "glossary_decisions.json"
            gloss.write_text("{}", encoding="utf-8")

            out = io.StringIO()
            srv = WorkerServer(stdin=io.StringIO(), stdout=out, stderr=io.StringIO())
            _call(srv, out, "o1", "project.open", {"work_dir": str(wd), "xml_path": str(xml)})

            _call(srv, out, "p1", "progress", {})
            _call(srv, out, "p2", "progress", {})
            h1 = _call(srv, out, "h1", "health", {})["result"]["cache"]
            self.assertEqual(h1["hits"], 1)
            self.assertEqual(h1["misses"], 1)

            # Simulate external CLI glossary update (changes file size -> new signature)
            gloss.write_text('{"term": "Цитадель"}', encoding="utf-8")
            _call(srv, out, "p3", "progress", {})
            h2 = _call(srv, out, "h2", "health", {})["result"]["cache"]
            self.assertEqual(h2["misses"], 2)

            # Closing clears cache completely (no cross-project leakage)
            _call(srv, out, "c1", "project.close", {})
            h3 = _call(srv, out, "h3", "health", {})["result"]["cache"]
            self.assertEqual(h3["entries"], 0)

    def test_invalidate_project_isolated(self) -> None:
        c = BoundedLruCache(max_entries=10)
        ka = CacheKey("skyrim", "A", "sha1", "glossary", "x", file_stat_sig("nope"))
        kb = CacheKey("fallout4", "B", "sha2", "glossary", "x", file_stat_sig("nope"))
        c.set(ka, "va")
        c.set(kb, "vb")
        self.assertEqual(c.invalidate_project("A"), 1)
        self.assertIsNone(c.get(ka))
        self.assertEqual(c.get(kb), "vb")


if __name__ == "__main__":
    unittest.main()
