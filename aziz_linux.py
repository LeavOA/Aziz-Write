"""XFCE/X11 desktop integration. The shortcut command only needs stdlib."""
import fcntl
import logging
import os
from pathlib import Path
import shlex
import socket
import subprocess
import sys
import threading
import time

CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "aziz-write"
STATE = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "aziz-write"
SOCKET = Path(os.environ.get("XDG_RUNTIME_DIR") or STATE) / "aziz-write-ptt.sock"
SHORTCUT = "/commands/custom/<Super>q"
APP = Path(__file__).with_name("aziz_write.py").resolve()
COMMAND = shlex.join([sys.executable, str(Path(__file__).resolve()), "push-to-talk"])
_lock = None
_delivery_lock = threading.Lock()
GHOSTTY_CLASSES = {"ghostty", "com.mitchellh.ghostty"}


def already_running():
    global _lock
    STATE.mkdir(parents=True, exist_ok=True)
    _lock = (STATE / "instance.lock").open("a")
    try:
        fcntl.flock(_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        _lock.close()
        return True
    return False


def configure_shortcut():
    """Install the app's shortcut without removing or overwriting other bindings."""
    command = ["xfconf-query", "-c", "xfce4-keyboard-shortcuts", "-p", SHORTCUT]
    old = subprocess.run(command, capture_output=True, text=True)
    if old.returncode == 0:
        if old.stdout.strip() != COMMAND:
            raise RuntimeError("Super+Q is already assigned. Remove that binding in XFCE Keyboard → Application Shortcuts first.")
    else:
        subprocess.run(command + ["-n", "-t", "string", "-s", COMMAND], check=True)


def autostart_path():
    return CONFIG.parent / "autostart" / "aziz-write.desktop"


def set_start_at_login(enabled):
    path = autostart_path()
    if not enabled:
        path.unlink(missing_ok=True)
        return
    def quote(arg):
        return '"' + str(arg).replace('\\', '\\\\\\\\').replace('"', '\\\\"').replace('$', '\\\\$').replace('`', '\\\\`').replace('%', '%%') + '"'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("[Desktop Entry]\nType=Application\nName=Aziz!Write!\nExec="
                    + " ".join(map(quote, (sys.executable, APP))) + "\n", encoding="utf-8")


class PushToTalk:
    def __init__(self, dictation, logger):
        self.dictation, self.logger = dictation, logger

    def start(self):
        from Xlib import XK, display
        self.display = display.Display()
        self.q = self.display.keysym_to_keycode(XK.string_to_keysym("q"))
        self.super = [code for name in ("Super_L", "Super_R")
                      if (code := self.display.keysym_to_keycode(XK.string_to_keysym(name)))]
        if not self.q or not self.super:
            raise RuntimeError("Could not resolve Super+Q in the X11 keymap")
        SOCKET.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        SOCKET.unlink(missing_ok=True)  # main already holds the instance lock
        self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.socket.bind(str(SOCKET))
        SOCKET.chmod(0o600)
        threading.Thread(target=self.listen, daemon=True).start()

    def held(self):
        keys = self.display.query_keymap()
        def down(code):
            return (keys[code // 8] >> (code % 8)) & 1
        return down(self.q) and any(map(down, self.super))

    def listen(self):
        while True:
            self.socket.recv(1)
            try:
                if not self.held():
                    continue
                try:
                    self.dictation.start()
                    while self.held():
                        time.sleep(0.02)
                finally:
                    self.dictation.stop()
            except Exception:
                self.logger.exception("push-to-talk failed")


def window_identity(window_id=None):
    from Xlib import X, error
    from Xlib.display import Display
    display = Display()
    try:
        if window_id is None:
            active = display.screen().root.get_full_property(display.intern_atom("_NET_ACTIVE_WINDOW"), X.AnyPropertyType)
            if active is None or not len(active.value) or not active.value[0]:
                return None
            window_id = int(active.value[0])
        window = display.create_resource_object("window", window_id)
        pid = window.get_full_property(display.intern_atom("_NET_WM_PID"), X.AnyPropertyType)
        return (window.id, tuple(window.get_wm_class() or ()), int(pid.value[0]) if pid is not None and len(pid.value) else None)
    except error.BadWindow:
        return None
    finally:
        display.close()


class TextTarget:
    """Paste into the original X11 window, never the currently active replacement."""
    name = "X11 text field"

    def check(self):
        from shutil import which
        missing = [name for name in ("xdotool", "xclip") if not which(name)]
        return "Install " + " and ".join(missing) if missing else None

    def capture(self):
        return WindowDelivery(window_identity())


class WindowDelivery:
    def __init__(self, target):
        self.target = target
        self.pane_id = target[0] if target else None
        self.is_ghostty = bool(target and any(name.lower() in GHOSTTY_CLASSES for name in target[1]))
        self.ghostty_focus = None
        if self.is_ghostty:
            from aziz_ghostty import snapshot
            self.ghostty_focus = snapshot(target[2])

    def show(self, _status):
        pass  # progress belongs in the tray; do not modify the target field

    def finish(self, text):
        if not text:
            return
        try:
            with _delivery_lock:
                self.paste(text)
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            logging.getLogger("aziz-write").warning("Opening transcript recovery: %s", exc)
            subprocess.run([sys.executable, str(Path(__file__).resolve()), "recover-transcript"],
                           input=text, text=True, check=True)

    def paste(self, text):
        if not self.target:
            raise RuntimeError("No original window was captured")
        window, classes, pid = self.target
        if self.is_ghostty and self.ghostty_focus is None:
            raise RuntimeError("Could not identify the original Ghostty pane")
        # Use clipboard paste, not synthesized Return events. Terminal-specific
        # paste bindings differ from normal editor/browser fields.
        terminal = any(name.lower() in {"ghostty", "com.mitchellh.ghostty", "kitty", "wezterm", "org.wezfurlong.wezterm", "xfce4-terminal", "xterm"} for name in classes)
        def run(args):
            subprocess.run(args, check=True, timeout=3)
        if window_identity(window) != self.target:
            raise RuntimeError("Original window is no longer available")
        if window_identity() != self.target:
            run(["xdotool", "windowactivate", "--sync", str(window)])
        if window_identity() != self.target:
            raise RuntimeError("Original window could not be activated")
        if self.is_ghostty:
            from aziz_ghostty import matches, restore, snapshot

            def read_pane():
                if window_identity() != self.target:
                    return None
                return snapshot(pid)

            def next_tab():
                if window_identity() != self.target:
                    raise RuntimeError("Ghostty lost focus while locating the original pane")
                run(["xdotool", "key", "--clearmodifiers", "ctrl+Page_Down"])

            if not restore(self.ghostty_focus, read_pane, next_tab):
                raise RuntimeError("Could not restore the original Ghostty pane")
        # Don't send embedded newlines or control characters to terminal prompts.
        text = " ".join(text.splitlines()) if terminal else text.rstrip("\r\n")
        text = "".join(c for c in text if c.isprintable() or (not terminal and c in "\n\t"))
        if not text:
            return
        subprocess.run(["xclip", "-selection", "clipboard", "-in"], input=text,
                       text=True, stdout=subprocess.DEVNULL, check=True, timeout=3)
        if window_identity() != self.target:
            raise RuntimeError("Focus changed before paste; transcript is on the clipboard")
        if self.is_ghostty and not matches(read_pane(), self.ghostty_focus):
            raise RuntimeError("Ghostty pane changed before paste")
        run(["xdotool", "key", "--clearmodifiers", "ctrl+shift+v" if terminal else "ctrl+v"])


def recover_transcript(text):
    import tkinter as tk
    from tkinter import ttk
    from tkinter.scrolledtext import ScrolledText

    root = tk.Tk()
    root.title("Aziz!Write! — Transcript ready")
    frame = ttk.Frame(root, padding=12)
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text="Aziz!Write! couldn't verify or paste into the original window or pane.\nCopy your transcript to paste it elsewhere, or discard it.").pack(anchor="w")
    body = ScrolledText(frame, width=68, height=12, wrap="word")
    body.insert("1.0", text)
    body.configure(state="disabled")
    body.pack(fill="both", expand=True, pady=10)
    buttons = ttk.Frame(frame)
    buttons.pack(fill="x")
    status = tk.StringVar()
    ttk.Label(buttons, textvariable=status).pack(side="left")

    def copy():
        try:
            subprocess.run(["xclip", "-selection", "clipboard", "-in"], input=text,
                           text=True, stdout=subprocess.DEVNULL, check=True, timeout=3)
        except (OSError, subprocess.SubprocessError):
            status.set("Copy failed. Select the text to copy it manually.")
        else:
            status.set("Copied to clipboard.")
            close.configure(text="Close")

    close = ttk.Button(buttons, text="Discard", command=root.destroy)
    close.pack(side="right")
    copy_button = ttk.Button(buttons, text="Copy to clipboard", command=copy)
    copy_button.pack(side="right", padx=(0, 8))
    copy_button.focus_set()
    root.mainloop()


if __name__ == "__main__":
    if sys.argv[1:] == ["recover-transcript"]:
        recover_transcript(sys.stdin.read())
        sys.exit(0)
    if sys.argv[1:] == ["configure-shortcut"]:
        configure_shortcut()
        sys.exit(0)
    if sys.argv[1:] != ["push-to-talk"]:
        sys.exit("Usage: aziz_linux.py {configure-shortcut|push-to-talk}")
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as trigger:
            trigger.settimeout(0.1)
            trigger.sendto(b"q", str(SOCKET))
    except OSError as exc:
        sys.exit(f"Aziz!Write! is not ready: {exc}")
