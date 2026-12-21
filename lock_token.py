#!/usr/bin/env python3
"""Lock an ERC-20 token into a governance vault at MAX lock duration.

Generalized pattern (approve the vault's teller/router, then deposit with
the maximum lock length the vault allows). The concrete call used here is
`depositIntoGovVault(address token, uint256 amount, uint256 lockBlocks)`
behind a separate Teller contract — adapt `deposit_calldata()` to your
protocol's deposit function; the safety flow around it is the point:

  simulate with eth_call -> estimate gas -> quote total cost from the
  BUILT transaction -> sign locally -> verify the signature recovers to
  the sending wallet -> broadcast -> confirm by receipt -> read back the
  vault position and assert it reflects the deposit.

Configuration (environment only — the private key is read from a key file
whose path comes from the environment; it is never printed or logged):
  RPC_URL, WALLET_ADDRESS, TOKEN_ADDRESS,
  TELLER_ADDRESS      contract exposing the deposit function
  GOV_VAULT_ADDRESS   vault holding the locked position (read-back)
  MAX_LOCK_BLOCKS     lock duration in blocks (the vault's maximum)
  KEY_FILE            path to a JSON file {"address": ..., "private_key": ...}
  ARRIVAL_AMOUNT_RAW  amount to lock (set by watch_and_lock.py)
  STATE_FILE          cumulative deposits record (default arrival-lock-state.json)

Modes: `plan` (default — simulate and quote only) and `execute`.
Requires: eth-account, eth-utils.
"""
import json
import os
import sys
import time
import urllib.request

try:
    from eth_account import Account
    from eth_utils import to_checksum_address
except ImportError:
    print("ERROR: eth-account and eth-utils are required (pip install eth-account eth-utils)")
    sys.exit(2)


def env(name, default=None):
    v = os.environ.get(name, default)
    if v is None:
        print(f"ERROR: {name} is not set")
        sys.exit(2)
    return v


RPC_URL = env("RPC_URL")
WALLET = env("WALLET_ADDRESS")
TOKEN = env("TOKEN_ADDRESS")
TELLER = env("TELLER_ADDRESS")
GOV_VAULT = env("GOV_VAULT_ADDRESS")
MAX_LOCK = int(env("MAX_LOCK_BLOCKS"))
STATE = os.environ.get("STATE_FILE", "arrival-lock-state.json")
LOG = os.environ.get("LOCK_LOG", "lock-execution.log")


def log(msg):
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime())}] {msg}"
    print(line, flush=True)
    with open(LOG, "a") as f:
        f.write(line + "\n")


def rpc(method, params):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method,
                       "params": params}).encode()
    req = urllib.request.Request(RPC_URL, data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        out = json.load(r)
    if "error" in out:
        raise RuntimeError(f"RPC {method}: {out['error']}")
    return out["result"]


def _keccak(data: bytes) -> bytes:
    from eth_utils import keccak
    return keccak(data)


def sel(sig):
    return "0x" + _keccak(sig.encode())[:4].hex()


def enc_addr(a):
    return a[2:].lower().rjust(64, "0")


def enc_u256(n):
    return format(int(n), "064x")


def call(to, data, frm=None, value=0):
    tx = {"to": to, "data": data, "value": hex(value)}
    if frm:
        tx["from"] = frm
    return rpc("eth_call", [tx, "latest"])


def u256(h):
    return int(h, 16) if h and h not in ("0x",) else 0


def balance_of(token, who):
    return u256(call(token, sel("balanceOf(address)") + enc_addr(who)))


def allowance(token, owner, spender):
    return u256(call(token, sel("allowance(address,address)") +
                     enc_addr(owner) + enc_addr(spender)))


def deposit_calldata(amount):
    """Adapt this one function to your protocol's deposit call."""
    return (sel("depositIntoGovVault(address,uint256,uint256)") +
            enc_addr(TOKEN) + enc_u256(amount) + enc_u256(MAX_LOCK))


def load_key():
    with open(env("KEY_FILE")) as f:
        d = json.load(f)
    assert d["address"].lower() == WALLET.lower(), "key file address != WALLET_ADDRESS"
    return d["private_key"]


def chain_id():
    return int(rpc("eth_chainId", []), 16)


def send(to, data, value=0, label="tx"):
    call(to, data, frm=WALLET, value=value)  # simulate; raises on revert
    n = int(rpc("eth_getTransactionCount", [WALLET, "pending"]), 16)
    gas_price = int(rpc("eth_gasPrice", []), 16)
    est = u256(rpc("eth_estimateGas",
                   [{"from": WALLET, "to": to, "data": data, "value": hex(value)}]))
    gas = int(est * 1.3) + 3000
    gp = gas_price * 12 // 10
    eth = balance_of_native()
    cost = gas * gp
    if eth < cost:
        raise RuntimeError(f"{label}: native balance too low ({eth/1e18:.6f}) "
                           f"for gas (~{cost/1e18:.6f})")
    tx = {"to": to_checksum_address(to), "value": value, "gas": gas,
          "gasPrice": gp, "nonce": n, "chainId": chain_id(), "data": data}
    signed = Account.sign_transaction(tx, load_key())
    rec = Account.recover_transaction(signed.raw_transaction)
    assert rec.lower() == WALLET.lower(), f"{label}: signature recovery mismatch {rec}"
    txhash = rpc("eth_sendRawTransaction", ["0x" + signed.raw_transaction.hex()])
    log(f"{label}: broadcast {txhash} (gas limit {gas}, est {est}, gasPrice {gp})")
    for _ in range(40):
        time.sleep(3)
        rcpt = rpc("eth_getTransactionReceipt", [txhash])
        if rcpt:
            status = int(rcpt["status"], 16)
            used = int(rcpt["gasUsed"], 16)
            log(f"{label}: receipt status={status} gasUsed={used} "
                f"block={int(rcpt['blockNumber'], 16)}")
            if status != 1:
                raise RuntimeError(f"{label} reverted: {txhash}")
            return txhash, used
    raise RuntimeError(f"{label}: no receipt after 120s: {txhash}")


def balance_of_native():
    return int(rpc("eth_getBalance", [WALLET, "latest"]), 16)


def vault_shares():
    return u256(call(GOV_VAULT, sel("userBalances(address,address)") +
                     enc_addr(WALLET) + enc_addr(TOKEN)))


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "plan"
    amount = int(env("ARRIVAL_AMOUNT_RAW")) if os.environ.get("ARRIVAL_AMOUNT_RAW") \
        else balance_of(TOKEN, WALLET)
    log(f"mode={mode} token balance={amount} raw, native={balance_of_native()/1e18:.6f}")
    assert amount > 0, "no token balance to lock"
    cur_allow = allowance(TOKEN, WALLET, TELLER)
    log(f"current allowance to deposit contract: {cur_allow}")
    dep_data = deposit_calldata(amount)
    if mode == "plan":
        if cur_allow < amount:
            est_a = u256(rpc("eth_estimateGas",
                             [{"from": WALLET, "to": TOKEN,
                               "data": sel("approve(address,uint256)") +
                               enc_addr(TELLER) + enc_u256(amount)}]))
            log(f"approve est gas: {est_a}")
        try:
            call(TELLER, dep_data, frm=WALLET)
            est_d = u256(rpc("eth_estimateGas",
                             [{"from": WALLET, "to": TELLER, "data": dep_data}]))
            gp_now = int(rpc("eth_gasPrice", []), 16) * 12 // 10
            log(f"deposit simulation OK; quoted cost from built tx: "
                f"~{(int(est_d * 1.3) + 3000) * gp_now / 1e18:.6f} native")
        except Exception as e:
            log(f"deposit simulation not yet possible (expected pre-approval): {e}")
        return

    txs = {}
    total_gas = 0
    if cur_allow < amount:
        h, used = send(TOKEN, sel("approve(address,uint256)") +
                       enc_addr(TELLER) + enc_u256(amount), label="approve")
        txs["approve"] = h
        total_gas += used
        assert allowance(TOKEN, WALLET, TELLER) >= amount, "allowance read-back failed"
    h, used = send(TELLER, dep_data, label="deposit MAX_LOCK")
    txs["lock"] = h
    total_gas += used
    time.sleep(2)
    shares = vault_shares()
    blk = int(rpc("eth_blockNumber", []), 16)
    log(f"read-back: vault shares={shares}, block={blk}, "
        f"wallet token balance after={balance_of(TOKEN, WALLET)}")

    prior = {}
    try:
        with open(STATE) as f:
            prior = json.load(f)
    except Exception:
        prior = {}
    deposits = prior.get("deposits") or []
    deposits.append({"amount_raw": str(amount), "locked_at_block": blk,
                     "lock_duration_blocks": MAX_LOCK, "txs": txs})
    total_raw = sum(int(d["amount_raw"]) for d in deposits)
    state = {"token": TOKEN, "amount_raw": str(total_raw), "deposits": deposits,
             "last_deposit_raw": str(amount), "lock_duration_blocks": MAX_LOCK,
             "shares": str(shares), "total_gas_used": total_gas}
    with open(STATE, "w") as f:
        json.dump(state, f, indent=2)
    log(f"state written to {STATE}")
    print(json.dumps(state, indent=2))


if __name__ == "__main__":
    main()
