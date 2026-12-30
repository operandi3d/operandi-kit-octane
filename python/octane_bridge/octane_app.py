# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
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
import time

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


# The Octane Program chosen in the panel, kept in the bridge folder: the
# panel field starts empty in every session (a Windows user, 2026-12-17).
PROGRAM_FILE = "octane_program.txt"


def saved_program(root):
    """The Octane Program kept from an earlier session, or ""."""
    try:
        with open(os.path.join(root, PROGRAM_FILE), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def save_program(root, path):
    """Keeps the panel's Octane Program for later sessions ("" forgets it).
    Must never break the caller."""
    try:
        if path:
            os.makedirs(root, exist_ok=True)
            with open(os.path.join(root, PROGRAM_FILE), "w", encoding="utf-8") as f:
                f.write(path)
        else:
            os.remove(os.path.join(root, PROGRAM_FILE))
    except OSError:
        pass


BATCH_SCRIPT = "OperandiBatch.lua"


def _is_octane(line):
    """Whether a process's command line starts with Octane's program: not
    a grep or an editor that only names its path among its arguments."""
    import re
    m = re.match(r"(/.*?)(\.app/Contents/MacOS/octane|/octane)( |$)", line)
    return m is not None and " -" not in m.group(1) and " /" not in m.group(1)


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
        out = subprocess.run(["ps", "-axo", "stat=,command="], capture_output=True, text=True,
                             timeout=3).stdout
    except Exception:
        return False
    return any(_alive_octane(line) for line in out.splitlines())


def _alive_octane(line):
    """A `ps -axo stat=,command=` line of a running Octane Standalone: not
    the batch Octane, not one exiting or a zombie (Z, or E on macOS: an
    Octane just quit counted as running, and Launch then said it ran
    without the bridge)."""
    stat, _, command = line.strip().partition(" ")
    if stat[:1] in ("Z", "E"):
        return False
    return _is_octane(command.strip()) and BATCH_SCRIPT not in command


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


# A file in the bridge folder once Octane has answered there: until then
# Octane starts with its window, where a new user signs in to OTOY and
# activates the licence (a headless Octane can't show that and just waits).
CONNECTED_MARK = "connected_once"
# How long a started Octane may take to answer before the kit says why it
# might not: a first start loads its kernels for a while.
CONNECT_WAIT = 120.0
LOG_NAME = "octane.log"
LOG_TAIL_LINES = 3
LOG_TAIL_CHARS = 300

NOT_CONNECTED = ("Octane started but hasn't answered after %d s. Is it signed in to your OTOY "
                 "account with an active licence? Open Octane with its Window shows its sign-in.")


def connected_before(exchange):
    return os.path.exists(os.path.join(exchange.root, CONNECTED_MARK))


def mark_connected(exchange):
    """Remembers that Octane answered once; must never break the caller."""
    try:
        with open(os.path.join(exchange.root, CONNECTED_MARK), "w") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S"))
    except OSError:
        pass


def log_size(exchange):
    try:
        return os.path.getsize(os.path.join(exchange.root, LOG_NAME))
    except OSError:
        return 0


def log_tail(exchange, since=0):
    """The last lines Octane wrote to octane.log after `since` bytes."""
    try:
        with open(os.path.join(exchange.root, LOG_NAME), "rb") as f:
            f.seek(since)
            text = f.read().decode("utf-8", "replace")
    except OSError:
        return ""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return " / ".join(lines[-LOG_TAIL_LINES:])[-LOG_TAIL_CHARS:]


def wait_for_service(exchange, since=0, wait=CONNECT_WAIT, poll=1.0,
                     clock=time.time, sleep=time.sleep):
    """Waits for a started Octane's service. Returns None once it answers
    (and marks the bridge folder), else the line that says why not."""
    end = clock() + wait
    while clock() < end:
        if exchange.service_alive():
            mark_connected(exchange)
            return None
        sleep(poll)
    if exchange.service_alive():
        mark_connected(exchange)
        return None
    text = NOT_CONNECTED % wait
    tail = log_tail(exchange, since)
    return text + (" Octane said: " + tail if tail else "")


def _heartbeat(exchange):
    try:
        return os.path.getmtime(os.path.join(exchange.out, "heartbeat"))
    except OSError:
        return None


# Seconds an Octane that was just quit may take to be gone.
QUIT_GRACE = 2.0


def open_file(path, configured=""):
    """Opens an ORBX in an Octane of its own, beside the one of the live
    link. Returns a line for the user."""
    app = find_app(configured)
    if not app:
        return "Octane not found; give its program in the panel's Octane Program"
    if not os.path.isfile(path):
        return "%s isn't there" % path
    exe = _mac_exe(app) if app.endswith(".app") else app
    kwargs = {"stdout": subprocess.DEVNULL, "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL}
    if not sys.platform.startswith("win"):
        kwargs["start_new_session"] = True
    subprocess.Popen([exe, path], **kwargs)
    return "Opening %s. Save it there: the live link then loads it again, and Read Inputs shows new inputs" \
        % os.path.basename(path)


def launch(exchange, headless=False, configured=""):
    """Starts Octane with the service. Returns a line for the user. Until
    Octane has answered once it starts with its window, for the sign-in."""
    alive = running()
    if exchange.service_alive():
        # the heartbeat of an Octane that was just quit is still young
        # while it closes (about 0.7 s): ask again until it is gone or
        # beats again (once a second while it runs)
        beat = _heartbeat(exchange)
        end = time.time() + QUIT_GRACE
        while alive and time.time() < end and not sys.platform.startswith("win"):
            time.sleep(0.2)
            if _heartbeat(exchange) != beat:
                break
            alive = running()
        if alive or sys.platform.startswith("win"):
            return "Octane is connected already"
    if alive:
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
    first = headless and not connected_before(exchange)
    if first:
        headless = False
    log = open(os.path.join(exchange.root, LOG_NAME), "ab")
    kwargs = {"stdout": log, "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL}
    if not sys.platform.startswith("win"):
        kwargs["start_new_session"] = True
    subprocess.Popen(command(app, script, headless), **kwargs)
    if first:
        return ("Starting Octane with its window this first time: sign in there if it asks; "
                "later starts have no window ...")
    return "Starting Octane%s ..." % (" without a window" if headless else "")


# Operandi's beat for an Octane without a window (OperandiLiveBridge_start.lua):
# the time in seconds, written every HOST_EVERY seconds while the kit is
# loaded; a headless Octane quits once it is a minute old.
HOST_FILE = "host"
HOST_EVERY = 10


def beat_host(root):
    """Writes the host beat into the bridge folder."""
    import time
    os.makedirs(root, exist_ok=True)
    tmp = os.path.join(root, HOST_FILE + ".tmp")
    with open(tmp, "w") as f:
        f.write(str(int(time.time())))
    os.replace(tmp, os.path.join(root, HOST_FILE))


def quit_headless(exchange):
    """Asks an Octane started without a window to quit (the service looks
    for the file once a second)."""
    with open(os.path.join(exchange.root, "quit"), "wb") as f:
        f.write(b"1")
    return "Asked Octane to quit"
