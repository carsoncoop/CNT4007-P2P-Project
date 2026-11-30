# termination.py
#
# detecting that all peers are done.
#
# This is on Eddy's task list. peerProcess.py already uses the class below
# with these names, so fill it in (or update peerProcess.py to match).
#
# What peerProcess.py expects:
#   tracker = TerminationTracker(all_peer_ids)   every ID in PeerInfo.cfg, including ours
#   tracker.mark_complete(peer_id)               called when a peer (or we) has every piece
#   tracker.all_done                             a threading.Event that gets set once
#                                                every peer is complete; Peer.run()
#                                                waits on it, then shuts down
import threading


class TerminationTracker:
    def __init__(self, all_peer_ids):
        # We keep the peers we're still waiting on, so "everyone is done"
        # just means this set is empty.
        self._waiting_on = set(all_peer_ids)
        # Every neighbor's reader thread calls mark_complete(), so the set
        # needs a lock.
        self._lock = threading.Lock()
        # Peer.run() sleeps on this instead of checking in a loop.
        self.all_done = threading.Event()
        # no peers at all means there's nothing to wait for
        if not self._waiting_on:
            self.all_done.set()

    # Called when a peer (or we) has every piece. We hear about the same peer more than once
    def mark_complete(self, peer_id):
        with self._lock:
            self._waiting_on.discard(peer_id)
            if not self._waiting_on:
                self.all_done.set()

    # How many peers we're still waiting on
    def peers_remaining(self):
        with self._lock:
            return len(self._waiting_on)