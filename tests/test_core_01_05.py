"""Regression tests for CORE-01 (request_review validation/atomicity) and CORE-05 (--response - atomic publish)."""
from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "bethesda_translate.py"

EET4_TEMPLATE = """<?xml version="1.0" encoding="utf-8"?>
<DocumentElement>
  <ESP>
    <EDID>TestUniqueNote01</EDID>
    <ID>00012345</ID>
    <GRUP>BOOK</GRUP>
    <CHAMP>DESC</CHAMP>
    <ORIGINAL>Unique laboratory parchment describing azure resonance crystals from northern vault 742.</ORIGINAL>
    <TRADUIT></TRADUIT>
    <STATUS>0</STATUS>
    <INDEX>0</INDEX>
  </ESP>
</DocumentElement>
"""


def _run_cli(*args: str, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CLI), "--game", "skyrim", *args],
        input=input_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def _query_state(work_dir: Path, task_id: str) -> dict[str, object]:
    db_path = work_dir / "state" / "project.sqlite"
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        task_row = conn.execute(
            "SELECT task_id, status, response_sha256, worker_id, dispatch_id, lease_until FROM tasks WHERE task_id = ?",
            (task_id,),
        ).fetchone()
        records = [dict(r) for r in conn.execute("SELECT idx, status, last_error FROM records ORDER BY idx").fetchall()]
        book_parts = [dict(r) for r in conn.execute("SELECT * FROM book_parts ORDER BY idx, part_idx").fetchall()]
        return {
            "task": dict(task_row) if task_row else None,
            "records": records,
            "book_parts": book_parts,
        }
    finally:
        conn.close()


def _review_journal_files(work_dir: Path) -> list[Path]:
    return sorted(work_dir.rglob("*review*.jsonl"))


class Core01And05Tests(unittest.TestCase):
    def _prepare_with_task(self, tmp_path: Path) -> tuple[Path, dict[str, object]]:
        xml_path = tmp_path / "mod.xml"
        work_dir = tmp_path / "work"
        xml_path.write_text(EET4_TEMPLATE, encoding="utf-8")

        start = _run_cli("start", str(xml_path), "--work", str(work_dir))
        self.assertEqual(start.returncode, 0, f"start failed:\nSTDOUT:\n{start.stdout}\nSTDERR:\n{start.stderr}")

        nt = _run_cli("next-task", "--work", str(work_dir))
        self.assertEqual(nt.returncode, 0, f"next-task failed:\nSTDOUT:\n{nt.stdout}\nSTDERR:\n{nt.stderr}")
        nt_payload = json.loads(nt.stdout)
        self.assertIn("task_file", nt_payload, f"unexpected next-task payload:\nSTDOUT:\n{nt.stdout}\nSTDERR:\n{nt.stderr}")
        task_file = Path(nt_payload["task_file"])
        task_obj = json.loads(task_file.read_text(encoding="utf-8"))
        return work_dir, task_obj

    def test_request_review_rejects_mismatches_and_expired_lease_without_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            work_dir, task_obj = self._prepare_with_task(tmp_path)
            task_id = str(task_obj["task_id"])
            dispatch_id = str(task_obj["dispatch_id"])
            project_id = str(task_obj["project_id"])
            source_sha = str(task_obj.get("source_xml_sha256", ""))

            before_state = _query_state(work_dir, task_id)
            self.assertEqual(before_state["task"]["status"], "open")
            self.assertEqual(_review_journal_files(work_dir), [])

            bad_cases: list[tuple[str, dict[str, object], list[str]]] = [
                (
                    "wrong_task_id",
                    {
                        "task_id": "wrong-task-id",
                        "dispatch_id": dispatch_id,
                        "project_id": project_id,
                        "request_review": True,
                        "reason": "test_mismatch",
                    },
                    [],
                ),
                (
                    "wrong_dispatch_id",
                    {
                        "task_id": task_id,
                        "dispatch_id": "wrong-dispatch-id",
                        "project_id": project_id,
                        "request_review": True,
                        "reason": "test_mismatch",
                    },
                    [],
                ),
                (
                    "wrong_project_id",
                    {
                        "task_id": task_id,
                        "dispatch_id": dispatch_id,
                        "project_id": "wrong-project-id",
                        "request_review": True,
                        "reason": "test_mismatch",
                    },
                    [],
                ),
                (
                    "missing_dispatch_id",
                    {
                        "task_id": task_id,
                        "project_id": project_id,
                        "request_review": True,
                        "reason": "test_mismatch",
                    },
                    [],
                ),
                (
                    "wrong_source_sha",
                    {
                        "task_id": task_id,
                        "dispatch_id": dispatch_id,
                        "project_id": project_id,
                        "source_xml_sha256": "0" * 64,
                        "request_review": True,
                        "reason": "test_mismatch",
                    },
                    [],
                ),
                (
                    "wrong_worker",
                    {
                        "task_id": task_id,
                        "dispatch_id": dispatch_id,
                        "project_id": project_id,
                        "request_review": True,
                        "reason": "test_mismatch",
                    },
                    ["--worker", "other-worker"],
                ),
            ]
            if source_sha:
                bad_cases[4][1]["source_xml_sha256"] = ("0" if source_sha[0] != "0" else "1") + source_sha[1:]

            for label, payload, extra_args in bad_cases:
                with self.subTest(case=label):
                    res = _run_cli(
                        "submit-task",
                        "--work",
                        str(work_dir),
                        "--task-id",
                        task_id,
                        "--response",
                        "-",
                        *extra_args,
                        input_text=json.dumps(payload, ensure_ascii=False),
                    )
                    self.assertNotEqual(res.returncode, 0, f"{label}: expected failure, got 0\n{res.stdout}")
                    self.assertEqual(_query_state(work_dir, task_id), before_state, f"{label}: mutated SQLite state")
                    self.assertEqual(_review_journal_files(work_dir), [], f"{label}: wrote review journal")

            # Expired lease must also reject without mutating task status, records, book_parts, or journal.
            db_path = work_dir / "state" / "project.sqlite"
            expired_ts = time.time() - 3600.0
            conn = sqlite3.connect(str(db_path))
            try:
                conn.execute("UPDATE tasks SET lease_until = ? WHERE task_id = ?", (expired_ts, task_id))
                conn.commit()
            finally:
                conn.close()
            expired_before = _query_state(work_dir, task_id)
            valid_rev_payload = {
                "task_id": task_id,
                "dispatch_id": dispatch_id,
                "project_id": project_id,
                "request_review": True,
                "reason": "expired_check",
            }
            exp_res = _run_cli(
                "submit-task",
                "--work",
                str(work_dir),
                "--task-id",
                task_id,
                "--response",
                "-",
                input_text=json.dumps(valid_rev_payload, ensure_ascii=False),
            )
            self.assertNotEqual(exp_res.returncode, 0, f"expired lease: expected failure, got 0\n{exp_res.stdout}")
            self.assertEqual(_query_state(work_dir, task_id), expired_before)
            self.assertEqual(_review_journal_files(work_dir), [])

    def test_stdin_broken_json_does_not_overwrite_accepted_answer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            work_dir, task_obj = self._prepare_with_task(tmp_path)
            task_id = str(task_obj["task_id"])
            dispatch_id = str(task_obj["dispatch_id"])
            project_id = str(task_obj["project_id"])
            targets = dict(task_obj["targets"])
            translations = {k: "Железный клинок Альфы" for k in targets}

            valid_payload = json.dumps(
                {
                    "task_id": task_id,
                    "dispatch_id": dispatch_id,
                    "project_id": project_id,
                    "translations": translations,
                },
                ensure_ascii=False,
            )
            ok_res = _run_cli(
                "submit-task",
                "--work",
                str(work_dir),
                "--task-id",
                task_id,
                "--response",
                "-",
                input_text=valid_payload,
            )
            self.assertEqual(ok_res.returncode, 0, f"valid submit failed:\nSTDOUT:\n{ok_res.stdout}\nSTDERR:\n{ok_res.stderr}")

            answer_path = work_dir / "state" / "answers" / f"{task_id}.json"
            self.assertTrue(answer_path.is_file(), f"expected canonical answer file at {answer_path}")
            accepted_bytes = answer_path.read_bytes()
            self.assertEqual(accepted_bytes.decode("utf-8"), valid_payload)

            bad_res = _run_cli(
                "submit-task",
                "--work",
                str(work_dir),
                "--task-id",
                task_id,
                "--response",
                "-",
                input_text="{broken",
            )
            self.assertNotEqual(bad_res.returncode, 0, f"broken stdin should fail:\n{bad_res.stdout}")
            self.assertEqual(answer_path.read_bytes(), accepted_bytes, "accepted answer file was overwritten")
            tmp_leftovers = list((work_dir / "state" / "answers").glob("*.tmp"))
            self.assertEqual(tmp_leftovers, [], f"unexpected leftover temp files: {tmp_leftovers}")


if __name__ == "__main__":
    unittest.main()
