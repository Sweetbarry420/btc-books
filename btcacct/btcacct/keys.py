"""Extended public keys (BIP32) and the scripts/addresses they generate.

Supported single-sig account keys:
  xpub/tpub  -> p2pkh (BIP44)          unless --script-type overrides (e.g. p2tr for BIP86)
  ypub/upub  -> p2sh-p2wpkh (BIP49)
  zpub/vpub  -> p2wpkh (BIP84)
The key is expected at the account level (e.g. m/84'/0'/0'); chain 0 = receive, 1 = change.
Multisig (Ypub/Zpub, sortedmulti descriptors) is not supported in this version.
"""
from dataclasses import dataclass

from .crypto import (N, G, b58check_decode, b58check_encode, hash160, hmac_sha512,
                     point_add, point_mul, sec_decode, sec_encode, segwit_encode,
                     taproot_output_key)

VERSIONS = {
    bytes.fromhex("0488b21e"): ("main", "p2pkh"),
    bytes.fromhex("049d7cb2"): ("main", "p2sh-p2wpkh"),
    bytes.fromhex("04b24746"): ("main", "p2wpkh"),
    bytes.fromhex("043587cf"): ("test", "p2pkh"),
    bytes.fromhex("044a5262"): ("test", "p2sh-p2wpkh"),
    bytes.fromhex("045f1c1f"): ("test", "p2wpkh"),
}
PLAIN_VERSION = {"main": bytes.fromhex("0488b21e"), "test": bytes.fromhex("043587cf")}
SCRIPT_TYPES = ("p2pkh", "p2sh-p2wpkh", "p2wpkh", "p2tr")
HRP = {"main": "bc", "test": "tb"}
P2PKH_VER = {"main": b"\x00", "test": b"\x6f"}
P2SH_VER = {"main": b"\x05", "test": b"\xc4"}


@dataclass(frozen=True)
class ExtPubKey:
    network: str
    default_script: str
    depth: int
    fingerprint: bytes
    child: int
    chaincode: bytes
    pubkey: bytes  # 33-byte compressed

    @classmethod
    def parse(cls, s: str) -> "ExtPubKey":
        raw = b58check_decode(s.strip())
        if len(raw) != 78:
            raise ValueError("extended key must be 78 bytes")
        ver = raw[:4]
        if ver not in VERSIONS:
            raise ValueError("unsupported key version (private keys are refused on purpose)")
        net, st = VERSIONS[ver]
        pub = raw[45:78]
        sec_decode(pub)  # validates the point
        return cls(net, st, raw[4], raw[5:9], int.from_bytes(raw[9:13], "big"), raw[13:45], pub)

    def child_pub(self, i: int) -> "ExtPubKey":
        if i >= 0x80000000:
            raise ValueError("cannot derive hardened children from a public key")
        I = hmac_sha512(self.chaincode, self.pubkey + i.to_bytes(4, "big"))
        il = int.from_bytes(I[:32], "big")
        if il >= N:
            raise ValueError("invalid child (il >= n); skip index")
        pt = point_add(point_mul(G, il), sec_decode(self.pubkey))
        if pt is None:
            raise ValueError("invalid child (point at infinity); skip index")
        return ExtPubKey(self.network, self.default_script, self.depth + 1,
                         hash160(self.pubkey)[:4], i, I[32:], sec_encode(pt))

    def to_plain_xpub(self) -> str:
        """Re-encode with xpub/tpub version bytes (what Bitcoin Core descriptors want)."""
        body = (PLAIN_VERSION[self.network] + bytes([self.depth]) + self.fingerprint +
                self.child.to_bytes(4, "big") + self.chaincode + self.pubkey)
        return b58check_encode(body)


def script_for(pub33: bytes, script_type: str) -> bytes:
    if script_type == "p2pkh":
        return b"\x76\xa9\x14" + hash160(pub33) + b"\x88\xac"
    if script_type == "p2wpkh":
        return b"\x00\x14" + hash160(pub33)
    if script_type == "p2sh-p2wpkh":
        redeem = b"\x00\x14" + hash160(pub33)
        return b"\xa9\x14" + hash160(redeem) + b"\x87"
    if script_type == "p2tr":
        return b"\x51\x20" + taproot_output_key(pub33)
    raise ValueError(f"unknown script type {script_type}")


def address_for_script(script: bytes, network: str) -> str | None:
    """Standard address for a scriptPubKey, or None (OP_RETURN, bare multisig, ...)."""
    if len(script) == 25 and script[:3] == b"\x76\xa9\x14" and script[23:] == b"\x88\xac":
        return b58check_encode(P2PKH_VER[network] + script[3:23])
    if len(script) == 23 and script[:2] == b"\xa9\x14" and script[22] == 0x87:
        return b58check_encode(P2SH_VER[network] + script[2:22])
    if 4 <= len(script) <= 42 and (script[0] == 0 or 0x51 <= script[0] <= 0x60) and script[1] == len(script) - 2:
        ver = 0 if script[0] == 0 else script[0] - 0x50
        return segwit_encode(HRP[network], ver, script[2:])
    return None


def descriptor_for(xpub: ExtPubKey, script_type: str, chain: int) -> str:
    """Output descriptor (without checksum) for one chain of the account."""
    k = f"{xpub.to_plain_xpub()}/{chain}/*"
    return {"p2pkh": f"pkh({k})", "p2wpkh": f"wpkh({k})",
            "p2sh-p2wpkh": f"sh(wpkh({k}))", "p2tr": f"tr({k})"}[script_type]


class AccountDeriver:
    """Caches chain-level keys so each address costs one child derivation."""

    def __init__(self, xpub_str: str, script_type: str | None = None):
        self.xpub = ExtPubKey.parse(xpub_str)
        self.script_type = script_type or self.xpub.default_script
        if self.script_type not in SCRIPT_TYPES:
            raise ValueError(f"script type must be one of {SCRIPT_TYPES}")
        self._chains = {0: self.xpub.child_pub(0), 1: self.xpub.child_pub(1)}

    @property
    def network(self):
        return self.xpub.network

    def derive(self, chain: int, index: int):
        pub = self._chains[chain].child_pub(index).pubkey
        spk = script_for(pub, self.script_type)
        return spk, address_for_script(spk, self.network)


def script_for_address(addr: str, network: str) -> bytes:
    from .crypto import b58check_decode, segwit_decode
    dec = segwit_decode(HRP[network], addr)
    if dec:
        ver, prog = dec
        return bytes([0x50 + ver if ver else 0, len(prog)]) + prog
    raw = b58check_decode(addr)
    if raw[:1] == P2PKH_VER[network]:
        return b"\x76\xa9\x14" + raw[1:] + b"\x88\xac"
    if raw[:1] == P2SH_VER[network]:
        return b"\xa9\x14" + raw[1:] + b"\x87"
    raise ValueError("unknown address")
