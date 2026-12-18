"""TL <-> DL 64 B flit agent (CS chapter 5): placeholder.

Planned: a monitor that decodes TL flits with ualink.tl (half-flit inference, field unpacking, flow-control
fields) and publishes the requests / responses they carry, and a driver that plays the link partner of a
TL under test (packing with ualink.tl.packer, TL credits, NOP / swap rules), with error injection.
"""
