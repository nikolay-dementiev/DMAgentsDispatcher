"""Only the process starter starts a process; the one stand-alone script is reviewed by name."""

import unittest
from pathlib import Path

from tests.support.process_start_check import (
    ALLOWED_OUTSIDE,
    STARTER_MODULE,
    check_process_starts,
)

SRC = Path(__file__).resolve().parents[2] / "src"
OTHER = "agents_dispatcher/adapters/system/other.py"


class ProcessStartRuleTests(unittest.TestCase):
    """The rule itself, on synthetic modules."""

    def violations(self, text: str, path: str = OTHER) -> list[str]:
        """Return the details found in one module."""
        return [v.detail for v in check_process_starts({path: text})]

    def test_every_known_way_to_start_a_process_is_found(self) -> None:
        """Calls, aliases, from-imports, dynamic imports and the asyncio forms."""
        cases = {
            "import": "import subprocess\n",
            "alias": "import subprocess as sp\n",
            "from import": "from subprocess import Popen\n",
            "submodule": "import multiprocessing.pool\n",
            "pty": "import pty\n",
            "os.system": "import os\nos.system('x')\n",
            "os.popen": "import os\nos.popen('x')\n",
            "os.fork": "import os\nos.fork()\n",
            "os.execv": "import os\nos.execv('x', [])\n",
            "os.spawnv": "import os\nos.spawnv(0, 'x', [])\n",
            "os.posix_spawn": "import os\nos.posix_spawn('x', [], {})\n",
            "from os import": "from os import system\n",
            "asyncio exec": "import asyncio\nasyncio.create_subprocess_exec('x')\n",
            "asyncio from": "from asyncio import create_subprocess_shell\n",
            "asyncio module": "import asyncio.subprocess\n",
            "dynamic": "__import__('subprocess')\n",
            "importlib": "import importlib\nimportlib.import_module('subprocess')\n",
            "computed": "import importlib\nimportlib.import_module(name)\n",
        }
        for name, text in cases.items():
            with self.subTest(name):
                self.assertTrue(self.violations(text), msg=f"{name} is found")

    def test_harmless_code_is_not_flagged(self) -> None:
        """Other uses of `os` and ordinary imports pass."""
        text = "import os\nimport json\nos.getpid()\nos.path.join('a', 'b')\n"
        self.assertEqual(self.violations(text), [], msg="nothing to report")

    def test_the_starter_module_is_the_only_free_door_and_the_shim_is_listed_with_a_reason(
        self,
    ) -> None:
        """The same text is fine in the starter and found anywhere else."""
        text = "import subprocess\n"
        self.assertEqual(self.violations(text, STARTER_MODULE), [], msg="the starter")
        self.assertTrue(self.violations(text), msg="elsewhere")
        self.assertEqual(
            sorted(ALLOWED_OUTSIDE),
            ["agents_dispatcher/adapters/system/launcher_shim.py"],
            msg="one reviewed exception, no other name",
        )
        self.assertTrue(all(ALLOWED_OUTSIDE.values()), msg="each exception has its reason")


class RealTreeProcessStartTests(unittest.TestCase):
    """The shipped code starts processes only through the starter."""

    def test_the_tree_starts_no_process_outside_the_starter(self) -> None:
        """Every module of the package, read from disk."""
        sources = {
            path.relative_to(SRC).as_posix(): path.read_text(encoding="utf-8")
            for path in sorted((SRC / "agents_dispatcher").rglob("*.py"))
        }
        self.assertIn(STARTER_MODULE, sources, msg="the starter exists, so the scan reads it")
        found = check_process_starts(sources)
        report = "\n".join(f"{v.module}:{v.line} {v.detail}" for v in found)
        self.assertEqual(found, [], msg=report)


if __name__ == "__main__":
    unittest.main()
