"""lobby_vote.wire_timer (s72): the MCO Lobby(2) timer the client lobby panel turns into a countdown."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
import lobby_vote  # noqa: E402


def panel_seconds(timer, since_update):
    """What the client shows: value = clock - (clock_at_update + timer), m:ss only when > 0."""
    value = since_update - timer
    return int(value) if value > 0 else None


class WireTimer(unittest.TestCase):
    def test_negative_whole_seconds(self):
        self.assertEqual(lobby_vote.wire_timer(119.7), -119.0)
        self.assertEqual(lobby_vote.wire_timer(0.4), -0.0)
        self.assertEqual(lobby_vote.wire_timer(-3.0), -0.0)            # overdue: 0:00, never negative time

    def test_panel_counts_down_with_one_update_per_second(self):
        shown = []
        for sent_at in range(5):                                      # lobby with 20.5 s left, 1 Hz updates
            remaining = 20.5 - sent_at
            timer = lobby_vote.wire_timer(remaining)
            shown += [panel_seconds(timer, dt / 4) for dt in range(4)]  # frames within that second
        self.assertEqual(shown[::4], [20, 19, 18, 17, 16])
        self.assertTrue(all(a >= b for a, b in zip(shown, shown[1:])))  # never jumps back up

    def test_positive_timer_stays_hidden(self):
        # what was sent before: +remaining -> the panel never shows a countdown during the lobby
        self.assertIsNone(panel_seconds(20.0, 0.5))


if __name__ == "__main__":
    unittest.main()
