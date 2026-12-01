"""Tests for choking, logging, termination. Run from the project root:
    python -m unittest discover -s tests -v
"""
import io
import os
import random
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bitfield import Bitfield
from message import CHOKE, UNCHOKE, INTERESTED, NOT_INTERESTED
from peer_logger import PeerLogger
from neighbor_state import NeighborState
from choke_manager import ChokeManager
from termination import TerminationDetector, ShutdownManager


class FakeNeighbor:
    def __init__(self, peer_id, bytes_received=0, interested=True):
        self.peer_id = peer_id
        self.bytes_received = bytes_received
        self.interested = interested
        self.choked = True
        self.choke_messages = 0
        self.unchoke_messages = 0

    def wants_our_pieces(self): return self.interested
    def we_are_choking_them(self): return self.choked
    def has_whole_file(self): return False

    def choke(self):
        self.choked = True
        self.choke_messages += 1

    def unchoke(self):
        self.choked = False
        self.unchoke_messages += 1

    def take_bytes_received_this_interval(self):
        count, self.bytes_received = self.bytes_received, 0
        return count


class RecordingConnection:
    def __init__(self):
        self.sent_types = []

    def send(self, message):
        self.sent_types.append(message.type)


def make_logger(own_id=1001):
    log_text = io.StringIO()
    return PeerLogger(own_id, writer=log_text, current_time_text=lambda: "T"), log_text


def make_manager(preferred_count, neighbors, we_have_file=False, seed=1, seconds=1):
    logger, log_text = make_logger()
    manager = ChokeManager(preferred_count, seconds, seconds, lambda: neighbors,
                           lambda: we_have_file, logger, random.Random(seed))
    return manager, log_text


class PreferredNeighborTests(unittest.TestCase):
    def test_top_k_by_download_rate(self):
        n = [FakeNeighbor(1, 100), FakeNeighbor(2, 500), FakeNeighbor(3, 300), FakeNeighbor(4, 50)]
        manager, _ = make_manager(2, n)
        manager.pick_preferred_neighbors()
        self.assertFalse(n[1].choked)
        self.assertFalse(n[2].choked)
        self.assertTrue(n[0].choked and n[3].choked)
        self.assertEqual(0, n[0].unchoke_messages + n[0].choke_messages)

    def test_uninterested_neighbors_are_never_preferred(self):
        n = [FakeNeighbor(1, 9999, interested=False), FakeNeighbor(2, 1), FakeNeighbor(3, 2)]
        manager, _ = make_manager(2, n)
        manager.pick_preferred_neighbors()
        self.assertTrue(n[0].choked)
        self.assertFalse(n[1].choked or n[2].choked)

    def test_fewer_interested_than_k(self):
        n = [FakeNeighbor(1, 5), FakeNeighbor(2, 5, interested=False)]
        manager, _ = make_manager(3, n)
        manager.pick_preferred_neighbors()
        self.assertFalse(n[0].choked)
        self.assertTrue(n[1].choked)

    def test_ties_are_broken_randomly(self):
        winners = set()
        for seed in range(300):
            n = [FakeNeighbor(1, 10), FakeNeighbor(2, 10), FakeNeighbor(3, 10)]
            manager, _ = make_manager(1, n, seed=seed)
            manager.pick_preferred_neighbors()
            winners |= {x.peer_id for x in n if not x.choked}
        self.assertEqual({1, 2, 3}, winners)

    def test_higher_rate_always_beats_a_tie_below_it(self):
        for seed in range(100):
            n = [FakeNeighbor(1, 10), FakeNeighbor(2, 10), FakeNeighbor(3, 99)]
            manager, _ = make_manager(2, n, seed=seed)
            manager.pick_preferred_neighbors()
            self.assertFalse(n[2].choked)

    def test_when_we_have_the_whole_file_rates_are_ignored(self):
        winners = set()
        for seed in range(300):
            n = [FakeNeighbor(1, 1000), FakeNeighbor(2, 10), FakeNeighbor(3, 0)]
            manager, _ = make_manager(1, n, we_have_file=True, seed=seed)
            manager.pick_preferred_neighbors()
            winners |= {x.peer_id for x in n if not x.choked}
        self.assertEqual({1, 2, 3}, winners)

    def test_download_counters_reset_every_interval(self):
        n = [FakeNeighbor(1, 500), FakeNeighbor(2, 100)]
        manager, _ = make_manager(1, n)
        manager.pick_preferred_neighbors()
        self.assertFalse(n[0].choked)
        self.assertTrue(n[1].choked)
        self.assertEqual(0, n[0].bytes_received + n[1].bytes_received)
        n[1].bytes_received = 700                 # new interval: neighbor 2 is faster
        manager.pick_preferred_neighbors()
        self.assertTrue(n[0].choked)
        self.assertFalse(n[1].choked)
        self.assertEqual(1, n[0].choke_messages)
        self.assertEqual(1, n[1].unchoke_messages)

    def test_no_duplicate_unchoke_for_already_unchoked_neighbor(self):
        n = [FakeNeighbor(1, 500), FakeNeighbor(2, 100)]
        manager, _ = make_manager(1, n)
        manager.pick_preferred_neighbors()
        n[0].bytes_received = 500
        manager.pick_preferred_neighbors()
        self.assertEqual(1, n[0].unchoke_messages)
        self.assertEqual(0, n[0].choke_messages)

    def test_log_only_when_the_set_changes_sorted_and_comma_separated(self):
        n = [FakeNeighbor(1003, 5), FakeNeighbor(1002, 9), FakeNeighbor(1004, 1)]
        manager, log_text = make_manager(2, n)
        manager.pick_preferred_neighbors()
        n[0].bytes_received, n[1].bytes_received = 5, 9      # same winners again
        manager.pick_preferred_neighbors()
        self.assertEqual(["[T]: Peer 1001 has the preferred neighbors 1002,1003."],
                         log_text.getvalue().splitlines())


class OptimisticNeighborTests(unittest.TestCase):
    def test_only_picks_choked_and_interested(self):
        for seed in range(50):
            already_unchoked = FakeNeighbor(1)
            already_unchoked.choked = False
            uninterested = FakeNeighbor(2, interested=False)
            eligible = FakeNeighbor(3)
            manager, _ = make_manager(1, [already_unchoked, uninterested, eligible], seed=seed)
            manager.pick_optimistic_neighbor()
            self.assertIs(eligible, manager.get_optimistic_neighbor())
            self.assertFalse(eligible.choked)
            self.assertTrue(uninterested.choked)

    def test_picks_are_spread_randomly(self):
        seen = set()
        for seed in range(100):
            n = [FakeNeighbor(1), FakeNeighbor(2), FakeNeighbor(3)]
            manager, _ = make_manager(1, n, seed=seed)
            manager.pick_optimistic_neighbor()
            seen.add(manager.get_optimistic_neighbor().peer_id)
        self.assertEqual({1, 2, 3}, seen)

    def test_previous_optimistic_is_choked_when_replaced(self):
        a, b = FakeNeighbor(1), FakeNeighbor(2)
        manager, _ = make_manager(0, [a, b])            # nobody is preferred
        manager.pick_optimistic_neighbor()
        first = manager.get_optimistic_neighbor()
        other = b if first is a else a
        manager.pick_optimistic_neighbor()              # only 'other' is still choked
        self.assertIs(other, manager.get_optimistic_neighbor())
        self.assertTrue(first.choked)
        self.assertFalse(other.choked)

    def test_preferred_and_optimistic_at_once_is_allowed(self):
        c, d = FakeNeighbor(1), FakeNeighbor(2, 900)
        manager, _ = make_manager(1, [c, d])
        manager.pick_preferred_neighbors()              # d is preferred and unchoked
        manager.pick_optimistic_neighbor()              # c becomes optimistic
        self.assertIs(c, manager.get_optimistic_neighbor())
        self.assertFalse(c.choked or d.choked)

    def test_preferred_round_does_not_choke_the_optimistic_neighbor(self):
        a, b = FakeNeighbor(1), FakeNeighbor(2)
        manager, _ = make_manager(1, [a, b])
        manager.pick_optimistic_neighbor()
        optimistic = manager.get_optimistic_neighbor()
        other = b if optimistic is a else a
        other.bytes_received = 100                       # 'other' becomes preferred
        manager.pick_preferred_neighbors()
        self.assertFalse(optimistic.choked or other.choked)
        self.assertEqual(0, optimistic.choke_messages)

    def test_keeps_current_when_nobody_is_eligible(self):
        a = FakeNeighbor(1)
        manager, _ = make_manager(1, [a])
        manager.pick_optimistic_neighbor()
        manager.pick_optimistic_neighbor()               # a is unchoked now, so nobody eligible
        self.assertIs(a, manager.get_optimistic_neighbor())
        self.assertEqual(1, a.unchoke_messages)


class TimerTests(unittest.TestCase):
    def test_timers_fire_and_stop_cleanly(self):
        a, b = FakeNeighbor(1), FakeNeighbor(2)
        manager, log_text = make_manager(1, [a, b], we_have_file=True, seed=3, seconds=1)
        manager.start_timers()
        time.sleep(2.5)
        manager.stop_timers()
        unchokes_at_stop = a.unchoke_messages + b.unchoke_messages
        self.assertGreaterEqual(unchokes_at_stop, 1)
        self.assertIn("preferred neighbors", log_text.getvalue())
        time.sleep(1.2)
        self.assertEqual(unchokes_at_stop, a.unchoke_messages + b.unchoke_messages)

    def test_a_crashing_round_does_not_kill_the_timer(self):
        calls = []
        def flaky_neighbors():
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("boom")
            return []
        logger, _ = make_logger()
        manager = ChokeManager(1, 1, 100, flaky_neighbors, lambda: False, logger)
        manager.start_timers()
        time.sleep(2.5)
        manager.stop_timers()
        self.assertGreaterEqual(len(calls), 2)


class LoggerTests(unittest.TestCase):
    def test_every_required_line_format(self):
        logger, log_text = make_logger()
        logger.log_made_connection_to(2)
        logger.log_got_connection_from(3)
        logger.log_preferred_neighbors_changed([2, 3])
        logger.log_optimistic_neighbor_changed(4)
        logger.log_unchoked_by(5)
        logger.log_choked_by(6)
        logger.log_received_have(7, 12)
        logger.log_received_interested(8)
        logger.log_received_not_interested(9)
        logger.log_downloaded_piece(3, 2, 10)
        logger.log_downloaded_whole_file()
        self.assertEqual([
            "[T]: Peer 1001 makes a connection to Peer 2.",
            "[T]: Peer 1001 is connected from Peer 3.",
            "[T]: Peer 1001 has the preferred neighbors 2,3.",
            "[T]: Peer 1001 has the optimistically unchoked neighbor 4.",
            "[T]: Peer 1001 is unchoked by 5.",
            "[T]: Peer 1001 is choked by 6.",
            "[T]: Peer 1001 received the 'have' message from 7 for the piece 12.",
            "[T]: Peer 1001 received the 'interested' message from 8.",
            "[T]: Peer 1001 received the 'not interested' message from 9.",
            "[T]: Peer 1001 has downloaded the piece 3 from 2. Now the number of pieces it has is 10.",
            "[T]: Peer 1001 has downloaded the complete file.",
        ], log_text.getvalue().splitlines())

    def test_writes_log_file_and_ignores_lines_after_close(self):
        with tempfile.TemporaryDirectory() as folder:
            logger = PeerLogger(1001, folder=folder)
            logger.log_downloaded_whole_file()
            logger.close()
            logger.log_downloaded_whole_file()           # ignored
            with open(os.path.join(folder, "log_peer_1001.log"), encoding="utf-8") as f:
                lines = f.read().splitlines()
        self.assertEqual(1, len(lines))
        self.assertTrue(lines[0].endswith("Peer 1001 has downloaded the complete file."))


class NeighborStateTests(unittest.TestCase):
    def make_state(self, total_pieces=10, on_finished=None):
        connection = RecordingConnection()
        logger, log_text = make_logger()
        state = NeighborState(1001, 1002, total_pieces, connection, logger, on_finished)
        return state, connection, log_text

    def test_bitfield_interest_and_message_sending(self):
        state, connection, _ = self.make_state()
        state.handle_bitfield_message(bytes([0b10100000, 0]))       # pieces 0 and 2
        ours = Bitfield(10)
        ours.set(0)
        state.update_our_interest(ours)                              # they have piece 2
        state.update_our_interest(ours)                              # unchanged: no repeat
        self.assertEqual([INTERESTED], connection.sent_types)
        self.assertEqual([2], state.pieces_we_could_request(ours))
        ours.set(2)
        state.update_our_interest(ours)
        self.assertEqual([INTERESTED, NOT_INTERESTED], connection.sent_types)

    def test_they_want_our_pieces_tracking_and_logging(self):
        state, _, log_text = self.make_state()
        self.assertFalse(state.wants_our_pieces())
        state.handle_interested_message()
        self.assertTrue(state.wants_our_pieces())
        state.handle_not_interested_message()
        self.assertFalse(state.wants_our_pieces())
        self.assertIn("received the 'interested' message from 1002.", log_text.getvalue())
        self.assertIn("received the 'not interested' message from 1002.", log_text.getvalue())

    def test_choke_state_and_messages(self):
        state, connection, _ = self.make_state()
        self.assertTrue(state.we_are_choking_them())
        state.unchoke()
        self.assertFalse(state.we_are_choking_them())
        state.choke()
        self.assertTrue(state.we_are_choking_them())
        self.assertEqual([UNCHOKE, CHOKE], connection.sent_types)

    def test_being_choked_and_unchoked_by_them_is_logged(self):
        state, _, log_text = self.make_state()
        state.handle_unchoked_by_neighbor()
        self.assertFalse(state.they_are_choking_us())
        state.handle_choked_by_neighbor()
        self.assertTrue(state.they_are_choking_us())
        self.assertIn("is unchoked by 1002.", log_text.getvalue())
        self.assertIn("is choked by 1002.", log_text.getvalue())

    def test_byte_counter_restarts_after_being_read(self):
        state, _, _ = self.make_state()
        state.record_bytes_received(40)
        state.record_bytes_received(2)
        self.assertEqual(42, state.take_bytes_received_this_interval())
        self.assertEqual(0, state.take_bytes_received_this_interval())

    def test_have_messages_complete_the_neighbor(self):
        finished = []
        state, _, log_text = self.make_state(on_finished=finished.append)
        self.assertFalse(state.has_whole_file())
        for piece in range(10):
            state.handle_have_message(piece)
        self.assertTrue(state.has_whole_file())
        self.assertIn(1002, finished)
        self.assertIn("received the 'have' message from 1002 for the piece 9.", log_text.getvalue())

    def test_full_bitfield_marks_neighbor_finished(self):
        finished = []
        state, _, _ = self.make_state(on_finished=finished.append)
        state.handle_bitfield_message(bytes([0xFF, 0b11000000]))
        self.assertTrue(state.has_whole_file())
        self.assertEqual([1002], finished)

    def test_malformed_bitfield_is_rejected(self):
        state, _, _ = self.make_state()
        with self.assertRaises(ValueError):
            state.handle_bitfield_message(bytes([0xFF]))             # too short

    def test_works_with_choke_manager_end_to_end(self):
        connections = [RecordingConnection() for _ in range(3)]
        logger, log_text = make_logger()
        states = [NeighborState(1001, 1002 + i, 10, connections[i], logger) for i in range(3)]
        for s in states:
            s.handle_interested_message()
        states[1].record_bytes_received(5000)
        manager = ChokeManager(1, 1, 1, lambda: states, lambda: False, logger, random.Random(1))
        manager.pick_preferred_neighbors()
        self.assertEqual([UNCHOKE], connections[1].sent_types)
        self.assertEqual([], connections[0].sent_types)
        self.assertIn("has the preferred neighbors 1003.", log_text.getvalue())


class TerminationTests(unittest.TestCase):
    def test_detector(self):
        detector = TerminationDetector([1001, 1002, 1003])
        detector.mark_peer_finished(1001)
        detector.mark_peer_finished(1001)        # duplicate
        detector.mark_peer_finished(9999)        # unknown
        self.assertFalse(detector.is_everyone_finished())
        self.assertEqual(2, detector.how_many_peers_are_unfinished())
        self.assertFalse(detector.wait_until_everyone_finished(0.1))
        helper = threading.Thread(target=lambda: (detector.mark_peer_finished(1002),
                                                  detector.mark_peer_finished(1003)))
        helper.start()
        self.assertTrue(detector.wait_until_everyone_finished(2))
        self.assertTrue(detector.is_everyone_finished())

    def test_empty_peer_list_is_already_finished(self):
        self.assertTrue(TerminationDetector([]).is_everyone_finished())

    def test_shutdown_closes_newest_first_once_and_survives_failures(self):
        order = []
        shutdown = ShutdownManager()
        shutdown.add_thing_to_close("logger", lambda: order.append("logger"))
        shutdown.add_thing_to_close("bad", lambda: 1 / 0)
        shutdown.add_thing_to_close("timers", lambda: order.append("timers"))
        shutdown.close_everything()
        shutdown.close_everything()
        self.assertEqual(["timers", "logger"], order)


if __name__ == "__main__":
    unittest.main()
