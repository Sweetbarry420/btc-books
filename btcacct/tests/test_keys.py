"""Official test vectors (BIP32, BIP49, BIP84, BIP86, BIP173/350)."""
import pytest

from btcacct.crypto import _ripemd160_py, segwit_decode, segwit_encode
from btcacct.keys import AccountDeriver, ExtPubKey, descriptor_for

ZPUB = "zpub6rFR7y4Q2AijBEqTUquhVz398htDFrtymD9xYYfG1m4wAcvPhXNfE3EfH1r1ADqtfSdVCToUG868RvUUkgDKf31mGDtKsAYz2oz2AGutZYs"
XPUB86 = "xpub6BgBgsespWvERF3LHQu6CnqdvfEvtMcQjYrcRzx53QJjSxarj2afYWcLteoGVky7D3UKDP9QyrLprQ3VCECoY49yfdDEHGCtMMj92pReUsQ"
UPUB49 = "upub5EFU65HtV5TeiSHmZZm7FUffBGy8UKeqp7vw43jYbvZPpoVsgU93oac7Wk3u6moKegAEWtGNF8DehrnHtv21XXEMYRUocHqguyjknFHYfgY"


def test_bip84():
    d = AccountDeriver(ZPUB)
    assert d.script_type == "p2wpkh"
    assert d.derive(0, 0)[1] == "bc1qcr8te4kr609gcawutmrza0j4xv80jy8z306fyu"
    assert d.derive(0, 1)[1] == "bc1qnjg0jd8228aq7egyzacy8cys3knf9xvrerkf9g"
    assert d.derive(1, 0)[1] == "bc1q8c6fshw2dlwun7ekn9qwf37cu2rn755upcp6el"


def test_bip86_taproot():
    d = AccountDeriver(XPUB86, "p2tr")
    spk, addr = d.derive(0, 0)
    assert spk.hex() == "5120a60869f0dbcf1dc659c9cecbaf8050135ea9e8cdc487053f1dc6880949dc684c"
    assert addr == "bc1p5cyxnuxmeuwuvkwfem96lqzszd02n6xdcjrs20cac6yqjjwudpxqkedrcr"
    assert d.derive(0, 1)[1] == "bc1p4qhjn9zdvkux4e44uhx8tc55attvtyu358kutcqkudyccelu0was9fqzwh"
    # m/86'/0'/0'/0/0 xpub from the BIP: check intermediate derivation too
    child = ExtPubKey.parse(XPUB86).child_pub(0).child_pub(0)
    ref = ExtPubKey.parse("xpub6H3W6JmYJXN49h5TfcVjLC3onS6uPeUTTJoVvRC8oG9vsTn2J8LwigLzq5tHbrwAzH9DGo6ThGUdWsqce8dGfwHVBxSbixjDADGGdzF7t2B")
    assert (child.pubkey, child.chaincode, child.depth) == (ref.pubkey, ref.chaincode, ref.depth)


def test_bip49_testnet():
    d = AccountDeriver(UPUB49)
    assert (d.network, d.script_type) == ("test", "p2sh-p2wpkh")
    assert d.derive(0, 0)[1] == "2Mww8dCYPUpKHofjgcXcBCEGmniw9CoaiD2"


def test_bip32_vector1_public_derivation():
    # Test vector 1: m/0H/1/2H -> m/0H/1/2H/2 (non-hardened step derivable from xpub)
    parent = ExtPubKey.parse("xpub6D4BDPcP2GT577Vvch3R8wDkScZWzQzMMUm3PWbmWvVJrZwQY4VUNgqFJPMM3No2dFDFGTsxxpG5uJh7n7epu4trkrX7x7DogT5Uv6fcLW5")
    c = parent.child_pub(2)
    ref = ExtPubKey.parse("xpub6FHa3pjLCk84BayeJxFW2SP4XRrFd1JYnxeLeU8EqN3vDfZmbqBqaGJAyiLjTAwm6ZLRQUMv1ZACTj37sR62cfN7fe5JnJ7dh8zL4fiyLHV")
    assert (c.pubkey, c.chaincode, c.fingerprint) == (ref.pubkey, ref.chaincode, ref.fingerprint)
    with pytest.raises(ValueError):
        parent.child_pub(0x80000000)


def test_private_keys_refused():
    with pytest.raises(ValueError):
        ExtPubKey.parse("xprv9s21ZrQH143K3GJpoapnV8SFfukcVBSfeCficPSGfubmSFDxo1kuHnLisriDvSnRRuL2Qrg5ggqHKNVpxR86QEC8w35uxmGoggxtQTPvfUu")


def test_descriptor_converts_zpub_to_xpub():
    d = AccountDeriver(ZPUB)
    desc = descriptor_for(d.xpub, "p2wpkh", 0)
    assert desc.startswith("wpkh(xpub") and desc.endswith("/0/*)")


@pytest.mark.parametrize("addr,spk", [
    ("BC1QW508D6QEJXTDG4Y5R3ZARVARY0C5XW7KV8F3T4", "0014751e76e8199196d454941c45d1b3a323f1433bd6"),
    ("bc1p0xlxvlhemja6c4dqv22uapctqupfhlxm9h8z3k2e72q4k9hcz7vqzk5jj0",
     "512079be667ef9dcbbac55a06295ce870b07029bfcdb2dce28d959f2815b16f81798"),
])
def test_segwit_vectors(addr, spk):
    ver, prog = segwit_decode("bc", addr)
    assert bytes([0x50 + ver if ver else 0, len(prog)]) + prog == bytes.fromhex(spk)
    assert segwit_encode("bc", ver, prog) == addr.lower()


def test_bech32m_rejected_for_v0():
    assert segwit_decode("bc", "bc1qw508d6qejxtdg4y5r3zarvary0c5xw7kemeawh") is None


def test_ripemd_fallback():
    assert _ripemd160_py(b"").hex() == "9c1185a5c5e9fc54612808977ee8f548b2258d31"
    assert _ripemd160_py(b"a" * 1000).hex() == __import__("btcacct.crypto", fromlist=["x"]).ripemd160(b"a" * 1000).hex()
