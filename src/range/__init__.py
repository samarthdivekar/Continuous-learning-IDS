"""War Room cyber range: a persistent, isolated Docker network for the live Red-vs-Blue demo.

SAFETY: every attack and every firewall rule in this package is confined to the range subnet
(guard.RANGE_SUBNET, an --internal Docker network with no route to the host, the LAN or the internet).
Any other target is refused before a command is built. Nothing here ever touches the host's network.
"""
