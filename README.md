# arrival-watch-and-lock

Watch for an expected inbound token transfer, require the balance to be
**stable across two polls**, then lock the **full arrived amount** at
**maximum lock length** — never on a partial or misread amount.

Built for ve/lock-protocol stakers who fund positions manually: you send
tokens to a wallet in one transaction, and an unattended process should
lock exactly what arrived, at max duration, the same way every time.

## The two-poll stability rule

A single balance read can lie in boring ways:

- the transfer is mid-settlement or only partially reflected by the node;
- a second top-up is still in flight, so the first read is a partial total;
- the RPC endpoint returns a stale or glitched value once.

So the watcher records a poll, waits a full interval (default 4 minutes),
and polls again. Only when the **exact same non-zero balance** appears on
both polls does it act — and it locks that amount, all of it. Any change
resets the comparison. If no stable arrival appears inside the window
(default 6 hours), it times out and locks nothing.

## Flow

```
watch_and_lock.py ── poll balanceOf(wallet) every POLL_SECONDS
   └─ same non-zero balance twice in a row ──► lock step
         ├─ LOCK_CMD (your command; amount in $ARRIVAL_AMOUNT_RAW), or
         └─ lock_token.py: approve → simulate → quote from built tx →
             sign → verify signature recovery → broadcast → receipt →
             read back vault shares → cumulative state file
```

**Dry-run is the default.** `watch_and_lock.py` with no arguments watches
and reports what *would* be locked. Pass `execute` to actually lock.

## Usage

```bash
cp config.example.json config.json   # replace EVERY placeholder
export WATCH_CONFIG=$PWD/config.json

python3 watch_and_lock.py            # dry-run: report stable arrivals only
python3 watch_and_lock.py execute    # lock on a stable arrival
```

The lock step's configuration is environment-only (see `lock_token.py`'s
docstring): RPC URL, wallet/token/protocol contract addresses, max lock
blocks, and `KEY_FILE` pointing at a JSON key file. The key is loaded
locally, never printed, and every transaction's signature is verified to
recover to the sending wallet before broadcast.

If your protocol's deposit function differs from the bundled
`depositIntoGovVault(address,uint256,uint256)` pattern, either adapt the
single `deposit_calldata()` function in `lock_token.py`, or set `LOCK_CMD`
to your own lock command — it receives the arrived amount in raw base
units as `$ARRIVAL_AMOUNT_RAW`.

## State

- `watch-and-lock.log` — every poll and decision.
- `arrival-lock-state.json` — cumulative deposits record: each deposit's
  amount, block, lock duration, and tx hashes, plus the running total.
  Repeated sends accumulate; the record never overwrites earlier deposits
  with just the latest one.

## Limits

- Polling granularity: an arrival is acted on at most one poll interval
  after it stabilizes. This is a deliberate trade — speed is not the
  point, certainty is.
- Max-length locks are effectively permanent on many protocols (early
  exit, where it exists at all, typically burns most of the position).
  The two-poll rule exists because the lock cannot be undone — be as
  sure as the mechanism allows before it fires.
- `lock_token.py` assumes an EVM chain and a vault exposing
  `userBalances(address,address)` for read-back; adapt that read for
  other vault designs.

## License

MIT — see `LICENSE`.

---
<!-- manteclaw-funnel -->
**More from Manteclaw:** free MCP server with 100 tools (no API key) — add `https://manteclaw-mcp-lite.fly.dev/mcp` to your MCP client. Paid per-call x402 APIs (signed receipts, five chains): https://manteclaw-x402.fly.dev/ · Offline dev-tool bundles: [Protocol Dev Toolkit](https://payhip.com/b/ek1vQ) and more at https://payhip.com/Manteclaw
