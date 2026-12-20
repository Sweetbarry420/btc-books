"""Raw transaction / header parsing and script classification."""
from dataclasses import dataclass, field

from .crypto import dsha256


class _R:
    def __init__(self, b: bytes):
        self.b, self.i = b, 0

    def take(self, n):
        if self.i + n > len(self.b):
            raise ValueError("truncated data")
        v = self.b[self.i:self.i + n]
        self.i += n
        return v

    def u32(self):
        return int.from_bytes(self.take(4), "little")

    def u64(self):
        return int.from_bytes(self.take(8), "little")

    def varint(self):
        n = self.take(1)[0]
        if n < 0xFD:
            return n
        return int.from_bytes(self.take({0xFD: 2, 0xFE: 4, 0xFF: 8}[n]), "little")

    def varbytes(self):
        return self.take(self.varint())


def _varint(n):
    if n < 0xFD:
        return bytes([n])
    if n <= 0xFFFF:
        return b"\xfd" + n.to_bytes(2, "little")
    if n <= 0xFFFFFFFF:
        return b"\xfe" + n.to_bytes(4, "little")
    return b"\xff" + n.to_bytes(8, "little")


@dataclass
class TxIn:
    prev_txid: str  # display (big-endian) hex
    prev_vout: int
    script_sig: bytes
    sequence: int
    # Filled in by the backend when the previous output is resolved:
    prev_value: int | None = None  # sats
    prev_script: bytes | None = None

    @property
    def is_coinbase(self):
        return self.prev_txid == "00" * 32 and self.prev_vout == 0xFFFFFFFF


@dataclass
class TxOut:
    value: int  # sats
    script: bytes


@dataclass
class Tx:
    txid: str
    version: int
    inputs: list
    outputs: list
    locktime: int
    height: int | None = None  # confirmed block height, None if unconfirmed
    block_hash: str | None = None
    block_time: int | None = None
    verified: str = "none"  # 'merkle' when inclusion was proven against a PoW-checked header
    raw: bytes = field(default=b"", repr=False)

    @property
    def is_coinbase(self):
        return len(self.inputs) == 1 and self.inputs[0].is_coinbase


def parse_tx(raw: bytes) -> Tx:
    r = _R(raw)
    version = r.u32()
    segwit = False
    if r.b[r.i] == 0 and r.b[r.i + 1] == 1:
        segwit = True
        r.take(2)
    ins = []
    for _ in range(r.varint()):
        prev = r.take(32)[::-1].hex()
        vout = r.u32()
        ins.append(TxIn(prev, vout, r.varbytes(), r.u32()))
    outs = [TxOut(r.u64(), r.varbytes()) for _ in range(r.varint())]
    if segwit:
        for _ in ins:
            for _ in range(r.varint()):
                r.varbytes()
    locktime = r.u32()
    if r.i != len(raw):
        raise ValueError("trailing bytes after transaction")
    # txid = hash of the legacy (non-witness) serialization
    legacy = (version.to_bytes(4, "little") + _varint(len(ins)) +
              b"".join(bytes.fromhex(i.prev_txid)[::-1] + i.prev_vout.to_bytes(4, "little") +
                       _varint(len(i.script_sig)) + i.script_sig + i.sequence.to_bytes(4, "little")
                       for i in ins) +
              _varint(len(outs)) +
              b"".join(o.value.to_bytes(8, "little") + _varint(len(o.script)) + o.script for o in outs) +
              locktime.to_bytes(4, "little"))
    return Tx(dsha256(legacy)[::-1].hex(), version, ins, outs, locktime, raw=raw)


@dataclass
class Header:
    hash: str
    version: int
    prev: str
    merkle_root: bytes  # internal byte order
    time: int
    bits: int

    def target(self):
        exp, mant = self.bits >> 24, self.bits & 0xFFFFFF
        return mant << (8 * (exp - 3))

    def pow_ok(self):
        return int(self.hash, 16) <= self.target()


def parse_header(raw: bytes) -> Header:
    if len(raw) != 80:
        raise ValueError("header must be 80 bytes")
    return Header(dsha256(raw)[::-1].hex(), int.from_bytes(raw[:4], "little"), raw[4:36][::-1].hex(),
                  raw[36:68], int.from_bytes(raw[68:72], "little"), int.from_bytes(raw[72:76], "little"))


def merkle_root_from_branch(txid: str, branch: list, pos: int) -> bytes:
    h = bytes.fromhex(txid)[::-1]
    for sib in branch:
        s = bytes.fromhex(sib)[::-1]
        h = dsha256(s + h) if pos & 1 else dsha256(h + s)
        pos >>= 1
    return h


def classify_script(script: bytes) -> str:
    """Map a scriptPubKey to the spec's UTXO script_type enum (plus 'op_return')."""
    n = len(script)
    if n >= 1 and script[0] == 0x6A:
        return "op_return"
    if n == 25 and script[:3] == b"\x76\xa9\x14" and script[23:] == b"\x88\xac":
        return "p2pkh"
    if n == 23 and script[:2] == b"\xa9\x14" and script[22] == 0x87:
        return "p2sh"
    if n == 22 and script[:2] == b"\x00\x14":
        return "p2wpkh"
    if n == 34 and script[:2] == b"\x00\x20":
        return "p2wsh"
    if n == 34 and script[:2] == b"\x51\x20":
        return "p2tr"
    if n >= 3 and script[-1] == 0xAE:  # OP_CHECKMULTISIG (bare multisig)
        return "multisig"
    return "other"
