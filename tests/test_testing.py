"""Importing `reparo_playwright_bridge.testing` without the `[fake]` extra."""

import subprocess
import sys


def test_importing_the_testing_module_without_fake_reparo_names_the_extra() -> None:
    hide_fake_reparo_then_import = (
        "import sys\n"
        "sys.modules['fake_reparo'] = None\n"
        "try:\n"
        "    import reparo_playwright_bridge.testing\n"
        "except ImportError as exc:\n"
        "    print(exc)\n"
        "else:\n"
        "    print('imported')\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", hide_fake_reparo_then_import],
        capture_output=True,
        text=True,
        check=True,
    )

    assert "[fake]" in done.stdout
