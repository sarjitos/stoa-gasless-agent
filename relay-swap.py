#!/usr/bin/env python3
"""Swap ETH -> USDG on Robinhood Chain via Relay (relay.link).

Relay is solver-based: we send ETH to Relay's depository contract and a
solver fills USDG to our wallet on the same chain within seconds.
Quote: POST https://api.relay.link/quote/v2 (no API key needed).
Status: GET https://api.relay.link/intents/status/v3?requestId=<id>

Keeps a gas reserve in ETH. Verifies the quote step before signing.
"""
import json
import os
import time

import requests
from eth_account import Account
from web3 import Web3

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
WALLET_PATH = os.path.join(BASE_DIR, "wallet.json")

CHAIN_ID = 4663
USDG = "0x5fc5360D0400a0Fd4f2af552ADD042D716F1d168"
NATIVE = "0x0000000000000000000000000000000000000000"
RELAY_API = "https://api.relay.link"
RPC_URLS = [
    "https://robinhood-rpc.publicnode.com",
    "https://robinhood.drpc.org",
    "https://rpc.mainnet.chain.robinhood.com",
]
# Sell 0.000065 ETH, keep ~0.0000156 ETH for gas.
AMOUNT_IN_WEI = 65_000_000_000_000

USDG_ABI = [
    {"name": "balanceOf", "type": "function", "stateMutability": "view",
     "inputs": [{"name": "account", "type": "address"}],
     "outputs": [{"name": "", "type": "uint256"}]},
]

HEADERS = {"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"}


def connect_rpc():
    for url in RPC_URLS:
        try:
            w3 = Web3(Web3.HTTPProvider(url, request_kwargs={"timeout": 20}))
            if w3.is_connected():
                print(f"RPC connected: {url}")
                return w3
        except Exception as e:
            print(f"RPC {url} failed: {e}")
    raise SystemExit("No Robinhood Chain RPC reachable")


def get_quote(payer):
    r = requests.post(
        f"{RELAY_API}/quote/v2", headers=HEADERS, timeout=30, json={
            "user": payer,
            "originChainId": CHAIN_ID,
            "destinationChainId": CHAIN_ID,
            "originCurrency": NATIVE,
            "destinationCurrency": USDG,
            "amount": str(AMOUNT_IN_WEI),
            "recipient": payer,
            "tradeType": "EXACT_INPUT",
        })
    r.raise_for_status()
    return r.json()


def main():
    with open(WALLET_PATH) as f:
        w = json.load(f)
    acct = Account.from_key(w["privateKey"])
    payer = acct.address

    w3 = connect_rpc()
    usdg = w3.eth.contract(address=USDG, abi=USDG_ABI)
    print(f"ETH balance: {w3.from_wei(w3.eth.get_balance(payer), 'ether')}")
    print(f"USDG balance: {usdg.functions.balanceOf(payer).call() / 10**6}")

    q = get_quote(payer)
    if "steps" not in q:
        raise SystemExit(f"Quote error: {json.dumps(q)[:500]}")
    out = q["details"]["currencyOut"]
    print(f"Relay quote: sell {AMOUNT_IN_WEI / 10**18} ETH -> "
          f"{out['amountFormatted']} USDG (min {int(out['minimumAmount']) / 10**6})")
    step = q["steps"][0]
    item = step["items"][0]
    tx = item["data"]
    if int(tx["chainId"]) != CHAIN_ID or int(tx["value"]) != AMOUNT_IN_WEI:
        raise SystemExit(f"Unexpected quote tx: {json.dumps(tx)[:300]}")
    request_id = q["requestId"]
    print(f"Relay requestId: {request_id}")
    print(f"Deposit to: {tx['to']}  value: {int(tx['value']) / 10**18} ETH")

    base_fee = w3.eth.get_block("latest")["baseFeePerGas"]
    max_fee = max(int(tx.get("maxFeePerGas") or 0),
                  int(base_fee * 1.25) + 1_000_000)
    max_priority = 1_000_000
    raw_tx = {
        "to": Web3.to_checksum_address(tx["to"]),
        "value": int(tx["value"]),
        "data": tx["data"],
        "from": payer,
        "nonce": w3.eth.get_transaction_count(payer),
        "maxFeePerGas": max_fee,
        "maxPriorityFeePerGas": max_priority,
        "chainId": CHAIN_ID,
        # Explicit gas cap: without it the node simulates with 50M gas and
        # the funds check (gas*price + value) fails on this small balance.
        "gas": 400_000,
    }
    raw_tx["gas"] = int(w3.eth.estimate_gas(raw_tx) * 1.2)
    print(f"Deposit tx: gas {raw_tx['gas']}, "
          f"max cost {w3.from_wei(raw_tx['gas'] * max_fee, 'ether')} ETH")
    signed = w3.eth.account.sign_transaction(raw_tx, acct.key)
    tx_hash = w3.eth.send_raw_transaction(signed.raw_transaction)
    print(f"Deposit tx sent: {tx_hash.hex()}")
    print(f"Explorer: https://robinhoodchain.blockscout.com/tx/{tx_hash.hex()}")
    receipt = w3.eth.wait_for_transaction_receipt(tx_hash, timeout=180)
    print(f"Deposit confirmed in block {receipt.blockNumber}, "
          f"status={receipt.status}")
    if receipt.status != 1:
        raise SystemExit("Deposit tx reverted!")

    # Wait for the solver to fill USDG (usually seconds).
    print("Waiting for solver fill...")
    deadline = time.time() + 240
    while time.time() < deadline:
        bal = usdg.functions.balanceOf(payer).call() / 10**6
        if bal > 0:
            print(f"USDG balance now: {bal}")
            break
        try:
            st = requests.get(
                f"{RELAY_API}/intents/status/v3",
                params={"requestId": request_id},
                headers={"User-Agent": "Mozilla/5.0"}, timeout=15).json()
            print("  relay status:", st.get("status"),
                  st.get("details", ""))
        except Exception as e:
            print("  status check failed:", e)
        time.sleep(10)
    else:
        raise SystemExit("Solver fill timed out after 4 min; "
                         "check the requestId on relay.link")

    print(f"ETH balance now: {w3.from_wei(w3.eth.get_balance(payer), 'ether')}")


if __name__ == "__main__":
    main()
