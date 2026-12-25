"""scripts/home_search.sh, with stand-ins for launchctl and uv. Nothing on this computer is started or stopped."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / "scripts" / "home_search.sh"
# Like macOS: after `bootout` the old helper stays loaded for a moment, and `bootstrap` fails until it is gone.
LAUNCHCTL = """#!/usr/bin/env bash
cd "$STATE"
case "$1" in
  bootout) [ -f loaded ] || exit 3; touch stopping ;;
  print) [ -f loaded ] || exit 113
    if [ -f stopping ]; then
      echo x >> polls
      if [ "$(wc -l < polls)" -ge "$STOPS_AFTER" ]; then rm loaded stopping; fi
    fi ;;
  bootstrap) [ ! -f loaded ] || { echo "Bootstrap failed: 5: Input/output error" >&2; exit 5; }
    touch loaded started ;;
esac
"""


@pytest.fixture
def install(tmp_path):
    for d in ("bin", "state", "home", "app/scripts"):
        (tmp_path / d).mkdir(parents=True)
    shutil.copy(SCRIPT, tmp_path / "app/scripts")
    (tmp_path / "app/.env").write_text("FLIGHTLENS_URL=x\nHOME_ACCESS_CLIENT_ID=x\nHOME_ACCESS_CLIENT_SECRET=x\n")
    for name, text in {"launchctl": LAUNCHCTL, "uv": "#!/bin/sh\n", "sleep": "#!/bin/sh\n"}.items():
        (tmp_path / "bin" / name).write_text(text)
        (tmp_path / "bin" / name).chmod(0o755)

    def run(running: bool, stops_after: int = 3):
        if running:
            (tmp_path / "state/loaded").touch()
        env = {"PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}", "HOME": str(tmp_path / "home"),
               "STATE": str(tmp_path / "state"), "STOPS_AFTER": str(stops_after)}
        script = tmp_path / "app/scripts/home_search.sh"
        done = subprocess.run(["bash", script, "install"], env=env, capture_output=True, text=True, timeout=30)
        return done, (tmp_path / "state/started").exists()
    return run


def test_a_first_install_starts_the_helper(install):
    done, started = install(running=False)
    assert done.returncode == 0 and started


def test_installing_again_waits_for_the_old_helper_to_stop(install):
    done, started = install(running=True)
    assert done.returncode == 0 and started, done.stderr


def test_an_old_helper_that_never_stops_is_reported(install):
    done, started = install(running=True, stops_after=10_000)
    assert done.returncode == 1 and not started and "didn't stop" in done.stderr
