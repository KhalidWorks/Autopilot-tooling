"""Transition admission reads a PR's changed files without combining gh --slurp and --jq."""
# LIBRARY_ADMISSION: child execution | Python@3.12 subprocess | subprocess.run with argv and timeout |
#   Python 3.12 Library Reference, subprocess, checked 2026-12-10 |
#   sup/tests/test_library_admission_transition_files.py
# LIBRARY_ADMISSION: fixture isolation | Python@3.12 tempfile | TemporaryDirectory |
#   Python 3.12 Library Reference, tempfile, checked 2026-12-10 |
#   sup/tests/test_library_admission_transition_files.py
from pathlib import Path
import json
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
LIBRARY = ROOT / "sup/prep/library-admission.sh"

# The stub refuses --slurp with --jq exactly as gh 2.102.0 does.
SCRIPT = r'''
W={work}
R=owner/repo
adopt=7
. {library}
la_get() {{
  return 44
}}
gh() {{
  case " $* " in
    *--slurp*--jq*|*--jq*--slurp*)
      echo "the \`--slurp\` option is not supported with \`--jq\` or \`--template\`" >&2
      return 1
      ;;
    *"pulls/7/files"*)
      cat {pages}
      return 0
      ;;
    *)
      return 1
      ;;
  esac
}}
la_transition_pr 7 adoption
printf '%s' "$?"
'''


class TransitionFiles(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.work = self.root / "work"
        self.work.mkdir()
        (self.root / ".autopilot").mkdir()
        self.pages = self.root / "pages.json"

    def run_transition(self, pages):
        self.pages.write_text(pages)
        script = SCRIPT.format(work=self.work, library=LIBRARY, pages=self.pages)
        return subprocess.run(["bash", "-c", script], cwd=self.root,
                              text=True, capture_output=True, timeout=20)

    def packet(self):
        path = self.root / ".autopilot/task-packet.md"
        return path.read_text() if path.exists() else ""

    def test_all_pages_become_expected_files(self):
        pages = [[{"filename": "a.py"}, {"filename": "b.py"}], [{"filename": "c/d.sh"}]]
        result = self.run_transition(json.dumps(pages))
        self.assertNotIn("not supported", result.stderr)
        first = self.packet().splitlines()[0]
        self.assertEqual(first, 'EXPECTED_FILES: ' + json.dumps(["a.py", "b.py", "c/d.sh"]))
        # The stubbed gh pr view refuses, so preparation stops after the packet.
        self.assertEqual(result.stdout, "1")

    def test_malformed_pages_write_no_expected_files(self):
        for pages in ('{"filename": "a.py"}', '[{"filename": "a.py"}]', '[[]]',
                      '[[{"filename": ""}]]', '[[{"filename": 5}]]', '[["a.py"]]', 'not json'):
            with self.subTest(pages=pages):
                packet = self.root / ".autopilot/task-packet.md"
                if packet.exists():
                    packet.unlink()
                result = self.run_transition(pages)
                self.assertEqual(result.stdout, "1")
                self.assertNotIn("EXPECTED_FILES", self.packet())
                # Preparation stops at the packet; it never reaches gh pr view.
                self.assertFalse((self.root / ".autopilot/pr-body-current.md").exists())


if __name__ == "__main__":
    unittest.main()
