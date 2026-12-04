import unittest
from unittest.mock import patch

from aziz_linux import WindowDelivery
from aziz_ghostty import Focus, restore


class WindowDeliveryTests(unittest.TestCase):
    def test_activates_original_kitty_window_and_pastes_without_return(self):
        target = (1, ("kitty",), 42)
        other = (2, ("editor",), 43)
        with patch("aziz_linux.window_identity", side_effect=[target, other, target, target]), \
             patch("aziz_linux.subprocess.run") as run:
            WindowDelivery(target).finish("Hello\nworld\n")
        activation, copy, paste = run.call_args_list
        self.assertEqual(activation.args[0], ["xdotool", "windowactivate", "--sync", "1"])
        self.assertEqual(copy.kwargs["input"], "Hello world")
        self.assertEqual(paste.args[0][-1], "ctrl+shift+v")

    def test_editor_preserves_multiline(self):
        target = (1, ("Mousepad",), 42)
        with patch("aziz_linux.window_identity", return_value=target), \
             patch("aziz_linux.subprocess.run") as run:
            WindowDelivery(target).finish("Hello\nworld")
        copy, paste = run.call_args_list
        self.assertEqual(copy.kwargs["input"], "Hello\nworld")
        self.assertEqual(paste.args[0][-1], "ctrl+v")

    def test_closed_window_opens_recovery_with_full_text(self):
        with patch("aziz_linux.window_identity", return_value=None), \
             patch("aziz_linux.subprocess.run") as run:
            WindowDelivery((1, ("kitty",), 42)).finish("Hello\nworld")
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0][-1], "recover-transcript")
        self.assertEqual(run.call_args.kwargs["input"], "Hello\nworld")

    def test_ghostty_never_pastes_when_original_pane_cannot_be_verified(self):
        target = (1, ("com.mitchellh.ghostty",), 42)
        original = Focus("frame", "pane1", 2)
        other = Focus("frame", "pane2", 2)
        with patch("aziz_linux.window_identity", return_value=target), \
             patch("aziz_ghostty.snapshot", side_effect=[original, other, None, None, None, None, None]), \
             patch("aziz_ghostty.time.sleep"), patch("aziz_linux.subprocess.run") as run:
            WindowDelivery(target).finish("Hello")
        self.assertEqual([call.args[0][-1] for call in run.call_args_list], ["ctrl+Page_Down", "recover-transcript"])

    def test_ghostty_finds_original_by_identity_not_tab_position(self):
        original = Focus("frame", "original", 3)
        with patch("aziz_ghostty.time.sleep"), \
             patch("aziz_ghostty.focused_pane", side_effect=[Focus("frame", "third", 3),
                                                           Focus("frame", "second", 3), original]) as read, \
             patch("aziz_linux.subprocess.run") as navigate:
            self.assertTrue(restore(original, read, navigate))
            self.assertEqual(navigate.call_count, 2)

    def test_focus_change_before_paste_opens_recovery(self):
        target = (1, ("Mousepad",), 42)
        with patch("aziz_linux.window_identity", side_effect=[target, target, target, None]), \
             patch("aziz_linux.subprocess.run") as run:
            WindowDelivery(target).finish("Hello")
        self.assertEqual([call.args[0][-1] for call in run.call_args_list], ["-in", "recover-transcript"])


if __name__ == "__main__":
    unittest.main()
