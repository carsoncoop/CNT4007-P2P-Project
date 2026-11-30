# neighborstate.py
#
# Everything we keep track of about one neighbor: which pieces they have,
# who is choking whom, who is interested in whom, and how fast they’ve been
# sending to us.
#
# The Peer class (peerProcess.py) creates one NeighborState per connection
# and it's kept up to date as messages come in.

#
# The ChokeManager (chokeManager.py) also uses these objects. It needs these
# exact names, so don’t rename them without
# changing chokeManager.py too:
#   peer_id
#   take_bytes_received_this_interval()
#   wants_our_pieces()
#   we_are_choking_them()
#   choke()
#   unchoke()
#
# The interest tracking and download-rate counter parts are on Eddy's task
# list, so they're left as TODO stubs below.
import threading

from bitfield import Bitfield
from message import Message


class NeighborState:
    # peer_id: the neighbor's ID
    # connection: their NeighborConnection, used to send them messages
    # num_pieces: how many pieces the file has (so we can size their bitfield)
    def __init__(self, peer_id, connection, num_pieces):
        self.peer_id = peer_id
        self.connection = connection
        # Which pieces THEY have. It starts empty and gets filled in by their
        # BITFIELD message and then each HAVE message that follows.
        self.bitfield = Bitfield(num_pieces)
        # Two threads touch this object: the neighbor's reader thread and the
        # ChokeManager's timer threads. The lock keeps the choke flags
        # consistent between them.
        self.lock = threading.Lock()

        # Per the spec, every connection starts out choked in both directions.
        # they_are_choking_us: if True, we can't request pieces from them
        self.they_are_choking_us = True
        # we_choke_them: if True, we ignore their requests
        self.we_choke_them = True
        # The piece we asked them for and are still waiting on.
        # None means we aren't waiting on anything from them.
        self.pending_request = None
        self.they_are_interested = False
        self.we_are_interested = None   # None = "haven't told them anything yet"
        self.bytes_received = 0

    # Used by the ChokeManager to see if we're already choking them.
    def we_are_choking_them(self):
        return self.we_choke_them

    # Choke them: stop sending them pieces. Sends a CHOKE message only if they
    # weren't already choked, so they never get the same message twice in a row.
    def choke(self):
        with self.lock:
            if self.we_choke_them:
                return
            self.we_choke_them = True
        # send outside the lock; send() just adds it to a queue
        self.connection.send(Message.choke())

    # Unchoke them: they can now request pieces from us. Same idea as choke().
    def unchoke(self):
        with self.lock:
            if not self.we_choke_them:
                return
            self.we_choke_them = False
        self.connection.send(Message.unchoke())

    # ----- TODO (Eddy): interested / not-interested tracking -----

    # Called when they send INTERESTED (True) or NOT_INTERESTED (False).
    # peerProcess.py writes the log line, so this only remembers the answer.
    def set_they_are_interested(self, interested):
        with self.lock:
            self.they_are_interested = interested


    # Used by the ChokeManager: True if they want pieces we have.
    def wants_our_pieces(self):
        with self.lock:
            return self.they_are_interested

    # Decide whether we want any of their pieces (compare self.bitfield with
    # our_bitfield, our own Bitfield object), and send them INTERESTED or
    # NOT_INTERESTED. Called after every HAVE, BITFIELD, and piece we
    # download, so it should only send a message when the answer changes.
    # Start with "interested" as None (we haven't told them anything yet), so the
    # FIRST decision is always sent. The spec requires 'not interested' after a
    # bitfield with nothing new. After that, only send when the answer changes.
    def update_our_interest(self, our_bitfield):
        # missing_from gives the pieces they have that we don't
        wanted = len(our_bitfield.missing_from(self.bitfield)) > 0
        with self.lock:
            if self.we_are_interested == wanted:
                return
            self.we_are_interested = wanted
            # Unlike choke()/unchoke(), this send stays inside the lock on
            # purpose. Two threads can call this for the same neighbor at the
            # same time (their reader thread and whichever thread just
            # finished a piece), and if the send were outside the lock the
            # INTERESTED / NOT_INTERESTED messages could go out in the wrong
            # order. send() only adds to a queue, so holding the lock is fine.
            self.connection.send(Message.interested() if wanted
                                 else Message.not_interested())

    # Called when a piece arrives from them, with the number of data bytes.
    def add_bytes_received(self, n):
        with self.lock:
            self.bytes_received += n

    # Called by the ChokeManager each unchoking interval. Should return the
    # bytes they sent since the last call, and reset the count to 0.
    def take_bytes_received_this_interval(self):
        with self.lock:
            count = self.bytes_received
            self.bytes_received = 0
            return count
