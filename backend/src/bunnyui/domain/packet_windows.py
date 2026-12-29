"""Time windows that decide which receptions belong to one logical packet.

Ingestion classifies copies with these windows, and retention keeps every record that they
can still reach. Both must use the same values, so this module is their only definition.
"""

from datetime import timedelta

# The longest time between the first and last counted reception of one logical packet.
PROPAGATION_WINDOW = timedelta(minutes=10)
# The same content within this time of its packet's first reception is a possible replay.
REPLAY_WINDOW = timedelta(hours=24)
# How far back same-key copies are loaded. A copy that is not traffic can move when it is
# up to one replay window older than the new copy's occurrence. Its possible anchors reach
# back one more window, and the other copies of those packets reach back a third.
STORED_BASIS = 3 * REPLAY_WINDOW + 2 * PROPAGATION_WINDOW
