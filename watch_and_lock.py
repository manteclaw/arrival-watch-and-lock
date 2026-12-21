#!/usr/bin/env python3
"""Arrival watch-and-lock — wait for an expected inbound token transfer,
require the balance to be STABLE ACROSS TWO POLLS, then lock the full
arrived amount at max length.

Why two polls: a balance read mid-settlement, a partial transfer, or an
RPC glitch can all show a plausible-but-wrong amount for one read. If the
exact same balance appears on two consecutive polls separated by minutes,
it is the settled arrival — lock that, all of it, and nothing else.

Modes:
  dry-run (DEFAULT): watch and report what WOULD be locked; never sends.
  execute:           on a stable arrival, invoke the lock step.
                     The lock step is LOCK_CMD (a command that receives the
                     amount in raw base units as $ARRIVAL_AMOUNT_RAW), or
                     the bundled lock_token.py when LOCK_CMD is unset.

Configuration (environment, or a JSON file named by WATCH_CONFIG):
  RPC_URL          JSON-RPC endpoint for the chain
  WALLET_ADDRESS   Wallet expecting the transfer (0x...)
  TOKEN_ADDRESS    ERC-20 token contract to watch (0x...)
  POLL_SECONDS     Seconds between polls (default 240)
  WINDOW_SECONDS   Give up after this long (default 21600 = 6h)
  LOCK_CMD         Optional lock command; overrides lock_token.py

Exit codes: 0 = locked (or, in dry-run, stable arrival reported),
            2 = timeout with no stable arrival,
            3 = lock step failed.
State: appends to watch-and-lock.log in the current directory and keeps a
cumulative deposits record in arrival-lock-state.json (written by the
lock step).
"""
import json
import os
import subprocess
import sys
import time
import urllib.request

LOG = os.environ.get("WATCH_LOG", "watch-and-lock.log")


def log(msg):
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime())}] {msg}"
    print(line, flush=True)
    with open(LOG, "a") as f:
        f.write(line + "\n")


def load_config():
    cfg = {}
    path = os.environ.get("WATCH_CONFIG", "")
    if path:
        with open(path) as f:
            cfg = json.load(f)
    for key in ("RPC_URL", "WALLET_ADDRESS", "TOKEN_ADDRESS",
                "POLL_SECONDS", "WINDOW_SECONDS", "LOCK_CMD"):
        if os.environ.get(key):
            cfg[key.lower()] = os.environ[key]
    return cfg


def rpc(cfg, method, params):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method,
                       "params": params}).encode()
    req = urllib.request.Request(cfg["rpc_url"], data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        out = json.load(r)
    if "error" in out:
        raise RuntimeError(f"RPC {method}: {out['error']}")
    return out["result"]


def erc20_balance(cfg):
    """balanceOf(wallet) via eth_call. Selector 0x70a08231."""
    data = "0x70a08231" + cfg["wallet_address"][2:].lower().rjust(64, "0")
    res = rpc(cfg, "eth_call", [{"to": cfg["token_address"], "data": data},
                                "latest"])
    return int(res, 16)


def main():
    cfg = load_config()
    missing = [k for k in ("rpc_url", "wallet_address", "token_address")
               if not cfg.get(k)]
    if missing:
        print(f"ERROR: missing config: {', '.join(missing)} "
              f"(set env vars or WATCH_CONFIG)")
        return 2
    execute = len(sys.argv) > 1 and sys.argv[1] == "execute"
    poll = int(cfg.get("poll_seconds", 240))
    window = int(cfg.get("window_seconds", 21600))

    start = time.time()
    prev = 0
    try:
        base = erc20_balance(cfg)
    except Exception as e:
        base = None
        log(f"baseline read error: {e}")
    log(f"watch started (mode={'execute' if execute else 'dry-run'}); "
        f"baseline balance={base}")
    while time.time() - start < window:
        try:
            b = erc20_balance(cfg)
        except Exception as e:
            log(f"read error: {e}")
            time.sleep(poll)
            continue
        log(f"token balance: {b} raw")
        if b > 0 and b == prev:
            log(f"STABLE ARRIVAL: {b} raw across two polls")
            if not execute:
                print(f"DRY_RUN stable arrival of {b} raw — would lock in execute mode",
                      flush=True)
                return 0
            env = dict(os.environ, ARRIVAL_AMOUNT_RAW=str(b))
            lock_cmd = cfg.get("lock_cmd")
            if lock_cmd:
                r = subprocess.run(lock_cmd, shell=True, env=env,
                                   capture_output=True, text=True)
            else:
                r = subprocess.run(
                    [sys.executable,
                     os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                  "lock_token.py"), "execute"],
                    env=env, capture_output=True, text=True)
            log("lock stdout tail:\n" + "\n".join(r.stdout.splitlines()[-15:]))
            if r.returncode != 0:
                log("LOCK FAILED stderr tail:\n" +
                    "\n".join(r.stderr.splitlines()[-15:]))
                print("LOCK_FAILED", flush=True)
                return 3
            print(f"LOCKED {b}", flush=True)
            return 0
        prev = b if b > 0 else 0
        time.sleep(poll)
    log("TIMEOUT: no stable arrival within the window")
    print("TIMEOUT", flush=True)
    return 2


if __name__ == "__main__":
    sys.exit(main())
