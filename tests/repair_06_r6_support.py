from __future__ import annotations


class ReorgRpc:
    """Present a reorged view of exactly one confirmed block.

    The port keeps talking to a live anvil for identity, nonce and gas reads;
    only the canonical block and the transaction receipt that carried the
    confirmation are rewritten. This makes every reorg schedule deterministic
    without depending on anvil's snapshot timing.

    modes:
      canonical - delegate every call (the block is canonical again)
      missing   - the block is gone and the transaction has no receipt
      remined   - the block is gone, the same transaction re-mined (status 1)
      reverted  - the block is gone, the same transaction re-mined (status 0)
    """

    def __init__(
        self,
        port,
        *,
        block_number: int,
        block_hash: str,
        live_receipt: dict,
    ) -> None:
        self.port = port
        self.original = port.rpc.call
        self.block_number = int(block_number)
        self.block_hash = str(block_hash)
        self.live_receipt = dict(live_receipt)
        self.tx_hash = str(live_receipt["transactionHash"])
        self.mode = "canonical"
        self.replacement: dict | None = None
        self.new_block_hash: str | None = None
        self.broadcasts = 0

    def reorg(self, mode: str) -> "ReorgRpc":
        self.mode = mode
        self.replacement = None
        self.new_block_hash = None
        return self

    def remine(
        self, *, status: str, block_hash: str, block_number: int | None = None
    ) -> "ReorgRpc":
        number = self.block_number if block_number is None else int(block_number)
        self.mode = "remined" if status == "0x1" else "reverted"
        self.new_block_hash = block_hash
        self.replacement = {
            **self.live_receipt,
            "transactionHash": self.tx_hash,
            "blockHash": block_hash,
            "blockNumber": hex(number),
            "status": status,
        }
        return self

    def install(self) -> "ReorgRpc":
        self.port.rpc.call = self.call
        return self

    def restore(self) -> None:
        self.port.rpc.call = self.original

    def call(self, method: str, params=None):
        params = params or []
        if method == "eth_sendRawTransaction":
            self.broadcasts += 1
        if self.mode != "canonical":
            if method == "eth_getBlockByNumber" and params:
                try:
                    number = int(str(params[0]), 16)
                except (TypeError, ValueError):
                    number = None
                if number == self.block_number:
                    if self.mode == "missing":
                        return None
                    if self.new_block_hash is not None:
                        return {
                            "hash": self.new_block_hash,
                            "number": hex(number),
                            "timestamp": "0x1",
                        }
            if (
                method == "eth_getTransactionReceipt"
                and params
                and str(params[0]).lower() == self.tx_hash.lower()
            ):
                if self.mode == "missing":
                    return None
                return dict(self.replacement or {})
        return self.original(method, params)
