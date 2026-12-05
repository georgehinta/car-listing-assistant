"""The car app's page scripts share one global scope. A top-level name declared in two of them stops the later
script from running at all (the Muse package card vanished that way, 2026-11-21 to 2026-11-30)."""

import re
import unittest
from collections import defaultdict
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "agents" / "automotive_sales" / "app" / "static"
DECLARATION = re.compile(r"^(?:async\s+)?(?:function\*?|const|let|var|class)\s+([A-Za-z_$][\w$]*)", re.M)


class PageScriptsTest(unittest.TestCase):
    def test_no_top_level_name_is_declared_in_two_page_scripts(self):
        page = (STATIC / "index.html").read_text(encoding="utf-8")
        scripts = re.findall(r'<script src="/static/([\w.-]+\.js)"', page)
        self.assertIn("handoff.js", scripts)
        owners = defaultdict(list)
        for name in scripts:
            for declared in set(DECLARATION.findall((STATIC / name).read_text(encoding="utf-8"))):
                owners[declared].append(name)
        clashes = {name: files for name, files in owners.items() if len(files) > 1}
        self.assertEqual(clashes, {}, "rename one of them: the browser skips the whole later script")


if __name__ == "__main__":
    unittest.main()
