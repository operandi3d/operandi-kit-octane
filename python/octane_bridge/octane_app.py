# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Leonard Billeke
"""Starting Octane Standalone with the bridge service (qkLiveBridge's
octane_app.py, for Operandi).

Octane runs a Lua script given on its command line (--script) when it
starts, so the kit launches it with its own octane/OperandiLiveBridge_start.lua,
which loads the service beside it: with Octane's window, or without one
(--no-gui), where the start script keeps Octane running until the kit
asks it to quit (the file "quit" in the bridge folder). The picture
reaches Operandi through the bridge folder either way.

An Octane that already runs without the service can't be reached from
outside; there the service is started from Octane's Script menu.
"""
import glob
import os
import subprocess
import sys

KIT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))


def start_script():
    path = os.path.join(KIT_ROOT, "octane", "OperandiLiveBridge_start.lua")
    return path if os.path.isfile(path) else None


def _mac_exe(app):
    return os.path.join(app, "Contents", "MacOS", "octane")


def find_app(configured=""):
    """The Octane program: `configured` (an .app or the program itself),
    else the newest Octane in the usual places (Prime builds first)."""
    if configured:
        configured = os.path.expanduser(configured)
        if os.path.isdir(configured) and os.path.isfile(_mac_exe(configured)):
            return configured
        if os.path.isfile(configured):
            return configured
        return None
    if sys.platform == "darwin":
        apps = glob.glob("/Applications/Octane*.app") + glob.glob("/Applications/*/Octane*.app")
        apps = [a for a in apps if os.path.isfile(_mac_exe(a))]
    elif sys.platform.startswith("win"):
        roots = [os.environ.get("ProgramFiles", r"C:\Program Files")]
        apps = []
        for r in roots:
            apps += glob.glob(os.path.join(r, "OTOY", "*", "octane.exe"))
            apps += glob.glob(os.path.join(r, "OTOY", "*", "*", "octane.exe"))
    else:
        apps = glob.glob(os.path.expanduser("~/OctaneRender*/octane")) + glob.glob("/opt/*ctane*/octane")
    if not apps:
        return None
    apps.sort(key=lambda a: ("Prime" in a, os.path.getmtime(a)), reverse=True)
    return apps[0]


BATCH_SCRIPT = "OperandiBatch.lua"


def _is_octane(line):
    import re
    return re.search(r"(\.app/Contents/MacOS/octane|/octane)( |$)", line) is not None


def running():
    """Whether an Octane Standalone process runs (macOS and Linux), not
    counting the batch Octane (OperandiBatch.lua)."""
    if sys.platform.startswith("win"):
        try:
            out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq octane.exe"], capture_output=True,
                                 text=True, timeout=3).stdout
            return "octane.exe" in out.lower()
        except Exception:
            return False
    try:
        out = subprocess.run(["ps", "-axo", "command"], capture_output=True, text=True, timeout=3).stdout
    except Exception:
        return False
    return any(_is_octane(line) and BATCH_SCRIPT not in line for line in out.splitlines())


def launch_batch(batch_dir, configured=""):
    """Starts a second Octane without a window that renders the batch
    (octane/OperandiBatch.lua). Returns a line for the user."""
    app = find_app(configured)
    script = os.path.join(KIT_ROOT, "octane", BATCH_SCRIPT)
    if not app:
        return "Octane not found; give its program in the panel's Octane Program"
    if not os.path.isfile(script):
        return "octane/%s is missing from the kit" % BATCH_SCRIPT
    os.makedirs(batch_dir, exist_ok=True)
    try:
        os.remove(os.path.join(batch_dir, "quit"))
    except OSError:
        pass
    exe = _mac_exe(app) if app.endswith(".app") else app
    log = open(os.path.join(batch_dir, "octane.log"), "ab")
    kwargs = {"stdout": log, "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL}
    if not sys.platform.startswith("win"):
        kwargs["start_new_session"] = True
    subprocess.Popen([exe, "--no-gui", "--script", script, "-a", "headless"], **kwargs)
    return "Starting the batch Octane (no window) ..."


def command(app, script, headless):
    """The command line that starts Octane with the service. The service
    file goes along as a script argument: a script started with --script
    can't tell its own folder, and the start script would otherwise fall
    back to ~/OperandiLiveBridge."""
    service = ["-a", os.path.join(os.path.dirname(script), "OperandiLiveBridge_service.lua")]
    if app.endswith(".app"):
        if headless:
            return [_mac_exe(app), "--no-gui", "--script", script, "-a", "headless"] + service
        return ["open", "-a", app, "--args", "--script", script] + service
    if headless:
        return [app, "--no-gui", "--script", script, "-a", "headless"] + service
    return [app, "--script", script] + service


def launch(exchange, headless=False, configured=""):
    """Starts Octane with the service. Returns a line for the user."""
    if exchange.service_alive():
        return "Octane is connected already"
    if running():
        return "Octane runs without the bridge: start it from Octane's Script menu (OperandiLiveBridge_start)"
    app = find_app(configured)
    script = start_script()
    if not app:
        return "Octane not found; give its program in the panel's Octane Program"
    if not script:
        return "octane/OperandiLiveBridge_start.lua is missing from the kit"
    try:
        os.remove(os.path.join(exchange.root, "quit"))
    except OSError:
        pass
    log = open(os.path.join(exchange.root, "octane.log"), "ab")
    kwargs = {"stdout": log, "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL}
    if not sys.platform.startswith("win"):
        kwargs["start_new_session"] = True
    subprocess.Popen(command(app, script, headless), **kwargs)
    return "Starting Octane%s ..." % (" without a window" if headless else "")


def quit_headless(exchange):
    """Asks an Octane started without a window to quit (the service looks
    for the file once a second)."""
    with open(os.path.join(exchange.root, "quit"), "wb") as f:
        f.write(b"1")
    return "Asked Octane to quit"
