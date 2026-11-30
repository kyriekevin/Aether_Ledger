from __future__ import annotations

import plistlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from check_install import installation_issues  # noqa: E402
from install_launchd import LABEL  # noqa: E402


class CheckInstallTests(unittest.TestCase):
    def make_home(self, root: Path) -> Path:
        config = root / ".config" / "token-activity"
        config.mkdir(parents=True)
        (config / "node_name").write_text("work\n")
        writer = root / ".cache" / "aether-ledger" / "writer" / "scripts"
        writer.mkdir(parents=True)
        (writer / "sync_usage.py").write_text("# fixture\n")
        plist = {
            "Label": LABEL,
            "ProgramArguments": [str(writer / "sync_usage.py")],
            "EnvironmentVariables": {
                "HOME": str(root),
            },
        }
        destination = root / "Library" / "LaunchAgents" / f"{LABEL}.plist"
        destination.parent.mkdir(parents=True)
        with destination.open("wb") as stream:
            plistlib.dump(plist, stream)
        return root

    @patch("check_install.shutil.which", return_value="/bin/example")
    def test_accepts_a_reproducible_install(self, _which) -> None:
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(installation_issues(self.make_home(Path(directory))), [])

    @patch("check_install.shutil.which", return_value="/bin/example")
    def test_reports_retired_multica_environment(self, _which) -> None:
        with tempfile.TemporaryDirectory() as directory:
            home = self.make_home(Path(directory))
            path = home / "Library/LaunchAgents" / f"{LABEL}.plist"
            config = plistlib.loads(path.read_bytes())
            config["EnvironmentVariables"]["MULTICA_PROFILE"] = "retired"
            path.write_bytes(plistlib.dumps(config))
            self.assertIn(
                "retired Multica environment is installed; run make install",
                installation_issues(home),
            )

    @patch("check_install.shutil.which", return_value="/bin/example")
    def test_reports_retired_schedule_flags(self, _which) -> None:
        with tempfile.TemporaryDirectory() as directory:
            home = self.make_home(Path(directory))
            path = home / "Library/LaunchAgents" / f"{LABEL}.plist"
            config = plistlib.loads(path.read_bytes())
            config["ProgramArguments"].append("--include-statistics")
            path.write_bytes(plistlib.dumps(config))
            self.assertIn("retired collection flags are installed; run make install", installation_issues(home))


if __name__ == "__main__":
    unittest.main()
