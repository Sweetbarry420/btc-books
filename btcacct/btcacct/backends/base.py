"""Chain backend interface. A backend answers questions about the chain; it never holds keys."""
from abc import ABC, abstractmethod

from ..tx import Tx


class Backend(ABC):
    #: True if history() must be told which scripts to look at (Electrum),
    #: False if the backend tracks the wallet itself (Bitcoin Core watch-only wallet).
    needs_scripts = True

    def prepare(self, wallet) -> None:
        """One-time setup for a wallet (e.g. import descriptors into Core)."""

    @abstractmethod
    def tip_height(self) -> int: ...

    @abstractmethod
    def history(self, wallet, scripts: list) -> dict:
        """Return {txid: height} for every tx touching the wallet. height is None if unconfirmed."""

    @abstractmethod
    def get_tx(self, txid: str, height: int | None) -> Tx:
        """Fetch and parse a transaction, with block height/time and how it was verified."""

    @abstractmethod
    def resolve_inputs(self, tx: Tx) -> None:
        """Fill prev_value / prev_script on every non-coinbase input (needed to compute the fee)."""

    def close(self):
        pass
