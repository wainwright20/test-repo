"""Minimal ISO 15765-2 (ISO-TP) helpers.

The ELM327/OBDLink adapter is run with headers on, so it hands us raw CAN
frames (including the ISO-TP PCI byte).  `reassemble` turns those frames back
into complete UDS messages, per responding CAN ID, which also lets us hear
several modules answering one broadcast.
"""

from __future__ import annotations

Frame = tuple[int, bytes]  # (CAN id, up to 8 data bytes)


def reassemble(frames: list[Frame]) -> list[Frame]:
    """Join single/first/consecutive frames into messages, in arrival order."""
    partial: dict[int, list] = {}  # id -> [expected length, buffer, next sequence number]
    messages: list[Frame] = []
    for can_id, data in frames:
        if not data:
            continue
        kind = data[0] >> 4
        if kind == 0x0:  # single frame
            length = data[0] & 0x0F
            if 0 < length <= len(data) - 1:
                messages.append((can_id, bytes(data[1 : 1 + length])))
        elif kind == 0x1 and len(data) >= 2:  # first frame
            length = ((data[0] & 0x0F) << 8) | data[1]
            partial[can_id] = [length, bytearray(data[2:]), 1]
        elif kind == 0x2:  # consecutive frame
            state = partial.get(can_id)
            if state is None:
                continue
            if (data[0] & 0x0F) != state[2]:
                del partial[can_id]  # lost a frame; drop the message
                continue
            state[1] += data[1:]
            state[2] = (state[2] + 1) & 0x0F
            if len(state[1]) >= state[0]:
                messages.append((can_id, bytes(state[1][: state[0]])))
                del partial[can_id]
        # kind 0x3 (flow control) is handled by the adapter; ignore.
    return messages


def segment(payload: bytes, pad: int = 0xAA) -> list[bytes]:
    """Split a message into 8-byte CAN frames (used by the simulator)."""
    if len(payload) <= 7:
        frame = bytes([len(payload)]) + payload
        return [frame.ljust(8, bytes([pad]))]
    if len(payload) > 0xFFF:
        raise ValueError("message too long for classic ISO-TP")
    frames = [bytes([0x10 | (len(payload) >> 8), len(payload) & 0xFF]) + payload[:6]]
    rest, sn = payload[6:], 1
    while rest:
        frames.append((bytes([0x20 | sn]) + rest[:7]).ljust(8, bytes([pad])))
        rest, sn = rest[7:], (sn + 1) & 0x0F
    return frames
