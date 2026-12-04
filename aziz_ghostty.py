"""Find Ghostty's focused GTK terminal surface through AT-SPI on X11."""
from dataclasses import dataclass
import logging
import time

log = logging.getLogger("aziz-write")


@dataclass(frozen=True)
class Focus:
    frame: str
    pane: str
    tabs: int


def focused_pane(pid):
    if pid is None:
        return None
    import gi
    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi

    def descendants(node, under_scroll=False):
        role = node.get_role()
        yield node, role, under_scroll
        for index in range(node.get_child_count()):
            child = node.get_child_at_index(index)
            if child is not None:
                child.clear_cache()
                yield from descendants(child, under_scroll or role == Atspi.Role.SCROLL_PANE)

    desktop = Atspi.get_desktop(0)
    if desktop is None:
        return None
    desktop.clear_cache()
    for i in range(desktop.get_child_count()):
        app = desktop.get_child_at_index(i)
        if app is None or app.get_process_id() != pid:
            continue
        app.clear_cache()
        for j in range(app.get_child_count()):
            frame = app.get_child_at_index(j)
            if frame is None:
                continue
            frame.clear_cache()
            if frame.get_role() != Atspi.Role.FRAME or not frame.get_state_set().contains(Atspi.StateType.ACTIVE):
                continue
            panes, tabs = [], 0
            for node, role, under_scroll in descendants(frame):
                if role == Atspi.Role.PAGE_TAB:
                    tabs += 1
                elif under_scroll and role in (Atspi.Role.PANEL, Atspi.Role.TERMINAL):
                    if node.get_state_set().contains(Atspi.StateType.FOCUSED):
                        panes.append(node.path)
            if len(panes) == 1:
                return Focus(frame.path, panes[0], tabs)
    return None


def snapshot(pid):
    try:
        return focused_pane(pid)
    except Exception:
        log.warning("Could not inspect Ghostty with AT-SPI", exc_info=True)
        return None


def matches(current, target):
    return current is not None and (current.frame, current.pane) == (target.frame, target.pane)


def restore(target, read, navigate):
    """Try Ghostty's default next-tab shortcut, never accept an unverified pane."""
    current = read()
    if current is None or current.frame != target.frame:
        return False
    if matches(current, target):
        return True
    visited = {current.pane}
    # At most one pass through the currently exposed tabs, even if keybindings
    # are customized or Ghostty's accessibility tree is incomplete.
    for _ in range(min(max(current.tabs - 1, 0), 24)):
        previous = current
        navigate()
        for _ in range(5):
            time.sleep(0.04)
            current = read()
            if current is not None and current.pane != previous.pane:
                break
        if current is None or current.frame != target.frame or current.pane in visited:
            return False
        if matches(current, target):
            return True
        visited.add(current.pane)
    return False
