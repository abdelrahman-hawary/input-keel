import datetime
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from release import current, finalize


class ReleaseTests(unittest.TestCase):
    def test_monthly_sequence_and_cumulative_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            self.assertEqual(current(repo).build, 0)

            def git(*args):
                subprocess.run(["git", "-C", tmp, *args], check=True, capture_output=True)

            git("init", "-q")
            git("config", "user.name", "Test")
            git("config", "user.email", "test@example.invalid")
            for month, sequence, build in [(11, 1, 1), (11, 2, 2), (12, 1, 3)]:
                git("commit", "--allow-empty", "-qm", "release fixture")
                today = datetime.date(2026, month, 28)
                release = finalize(repo, today)
                self.assertEqual(release.version, f"2026.{month}.{sequence}")
                self.assertEqual(release.build, build)
                self.assertEqual(current(repo), release)
                with self.assertRaisesRegex(ValueError, "already released"):
                    finalize(repo, today)
            (repo / "untracked").touch()
            with self.assertRaisesRegex(ValueError, "clean"):
                finalize(repo, today)

    def test_source_bundle_retains_release_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = root / "RELEASE.json"
            manifest.write_text('{"version":"2026.11.1","build":1}', encoding="utf-8")
            self.assertEqual(current(root).label, "Input Keel 2026.11.1 · Build 1")
            manifest.write_text('{"version":"2026.00.1","build":1}', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Invalid RELEASE.json"):
                current(root)
