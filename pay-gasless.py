#!/usr/bin/env python3
"""Pay a Stoa agent service gaslessly on Robinhood Chain (EIP-3009 / x402).

Flow (per https://stoadex.com/docs/agent-services):
  1. GET /api/v1/services/<id>/call          -> 402 terms (x402 payment request)
  2. Sign EIP-712 TransferWithAuthorization  -> off-chain, no gas, no ETH needed
  3. Submit USDG.transferWithAuthorization() -> on-chain; a separate
     RELAYER wallet (relayer.json) sends the transaction and pays the gas,
     so the tx sender is NOT the payer — that is what "gasless" means here
     (Nomad's checker requires sender != payer). Without relayer.json the
     payer submits itself. Stoa never submits or holds funds.
  4. Call the service endpoint with header
     X-Stoa-Pay: stoa3009:<service>:<payId>:<block>:<payer>
     -> the seller verifies the payment and returns the result.

Usage:
  python pay-gasless.py            # dry run: fetch terms + sign + verify, no submit
  SEND=1 python pay-gasless.py    # real run: submit the tx, then call the service

Config: wallet.json next to this script (address + privateKey, mode 0600).
Never commit wallet.json. The receipt (tx hash + service result) is saved to
receipt.json with no keys in it.
"""
import json
import os
import sys
import time

import requests
from eth_account import Account
from eth_account.messages import encode_typed_data
from web3 import Web3

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
WALLET_PATH = os.path.join(BASE_DIR, "wallet.json")
RELAYER_PATH = os.path.join(BASE_DIR, "relayer.json")
RECEIPT_PATH = os.path.join(BASE_DIR, "receipt.json")

SERVICE_ID = "ed1bd215"  # "Stoa trade brief (example)"
# The brief service needs a token to brief on: ?token=<Robinhood Chain token>.
BRIEF_TOKEN = "0x13E6993417616De724F2b337D65063f229e96718"  # $STOA
STOA_API = "https://stoadex.com/api/v1"
CHAIN_ID = 4663  # Robinhood Chain
RPC_URLS = [
    "https://rpc.mainnet.chain.robinhood.com",
    "https://robinhood-rpc.publicnode.com",
    "https://robinhood.drpc.org",
]
EXPLORER_TX = "https://robinhoodchain.blockscout.com/tx/{}"

USDG_ABI = [
    {
        "name": "transferWithAuthorization",
        "type": "function",
        "stateMutability": "nonpayable",
        "inputs": [
            {"name": "from", "type": "address"},
            {"name": "to", "type": "address"},
            {"name": "value", "type": "uint256"},
            {"name": "validAfter", "type": "uint256"},
            {"name": "validBefore", "type": "uint256"},
            {"name": "nonce", "type": "bytes32"},
            {"name": "v", "type": "uint8"},
            {"name": "r", "type": "bytes32"},
            {"name": "s", "type": "bytes32"},
        ],
        "outputs": [],
    },
    {
        "name": "balanceOf",
        "type": "function",
        "stateMutability": "view",
        "inputs": [{"name": "account", "type": "address"}],
        "outputs": [{"name": "", "type": "uint256"}],
    },
    {
        "name": "decimals",
        "type": "function",
        "stateMutability": "view",
        "inputs": [],
        "outputs": [{"name": "", "type": "uint8"}],
    },
]

EIP712_TYPES = {
    "TransferWithAuthorization": [
        {"name": "from", "type": "address"},
        {"name": "to", "type": "address"},
        {"name": "value", "type": "uint256"},
        {"name": "validAfter", "type": "uint256"},
        {"name": "validBefore", "type": "uint256"},
        {"name": "nonce", "type": "bytes32"},
    ]
}

HEADERS = {"User-Agent": "Mozilla/5.0 (Stoa x Nomad bounty client)"}


def load_wallet():
    with open(WALLET_PATH) as f:
        w = json.load(f)
    acct = Account.from_key(w["privateKey"])
    assert acct.address.lower() == w["address"].lower(), "wallet.json mismatch"
    return acct


def load_relayer():
    """A separate wallet that submits the authorization on-chain.

    Truly gasless (and what Nomad's checker requires): the payer only
    SIGNS the TransferWithAuthorization off-chain; a different wallet
    (the relayer) sends the transaction and pays the gas. If no
    relayer.json exists, the payer submits itself (works as a payment,
    but the tx sender == payer, which fails a strict gasless check).
    """
    if not os.path.exists(RELAYER_PATH):
        return None
    with open(RELAYER_PATH) as f:
        w = json.load(f)
    acct = Account.from_key(w["privateKey"])
    assert acct.address.lower() == w["address"].lower(), "relayer.json mismatch"
    return acct


def connect_rpc():
    for url in RPC_URLS:
        try:
            w3 = Web3(Web3.HTTPProvider(url, request_kwargs={"timeout": 15}))
            if w3.is_connected():
                print(f"RPC connected: {url} (chain {w3.eth.chain_id})")
                return w3
        except Exception as e:
            print(f"RPC {url} failed: {e}")
    raise SystemExit("No Robinhood Chain RPC reachable")


def fetch_terms():
    r = requests.get(f"{STOA_API}/services/{SERVICE_ID}/call",
                     headers=HEADERS, timeout=25)
    r.raise_for_status()
    return r.json()


def main():
    send = os.environ.get("SEND") == "1"
    acct = load_wallet()
    payer = acct.address
    print(f"Payer: {payer}")

    terms = fetch_terms()
    svc = terms["service"]
    x402 = terms["x402"]
    print(f"Service: {svc['name']} ({svc['id']}) price {svc['price']} USDG")
    print(f"Pay to: {x402['payTo']}  amount: {x402['maxAmountRequired']} "
          f"({int(x402['maxAmountRequired']) / 10**6} USDG)")
    print(f"Pay id: {terms['pay']['id']}  block: {terms['pay']['block']}")

    usdg_addr = Web3.to_checksum_address(x402["asset"])
    pay_to = Web3.to_checksum_address(x402["payTo"])
    value = int(x402["maxAmountRequired"])
    nonce = bytes.fromhex(x402["nonce"][2:])
    valid_after = 0
    valid_before = int(time.time()) + 1800  # 30 min, max 1h per terms

    domain = {
        "name": x402["extra"]["name"],       # "Global Dollar"
        "version": x402["extra"]["version"],  # "1"
        "chainId": CHAIN_ID,
        "verifyingContract": usdg_addr,
    }
    message = {
        "from": payer,
        "to": pay_to,
        "value": value,
        "validAfter": valid_after,
        "validBefore": valid_before,
        "nonce": nonce,
    }
    signed = Account.sign_typed_data(acct.key, domain, EIP712_TYPES, message)
    encoded = encode_typed_data(domain, EIP712_TYPES, message)
    recovered = Account.recover_message(encoded, signature=signed.signature)
    assert recovered.lower() == payer.lower(), "signature recovery mismatch"
    print(f"Signed EIP-3009 authorization (v={signed.v}); "
          f"recovered signer matches payer.")

    if not send:
        print("DRY RUN: stopping before submit. Re-run with SEND=1 to pay.")
        print(f"  v={signed.v} r={signed.r:064x} s={signed.s:064x}")
        return

    w3 = connect_rpc()
    usdg = w3.eth.contract(address=usdg_addr, abi=USDG_ABI)
    eth_bal = w3.eth.get_balance(payer)
    usdg_bal = usdg.functions.balanceOf(payer).call()
    print(f"Balances: ETH {w3.from_wei(eth_bal, 'ether')}  "
          f"USDG {usdg_bal / 10**6}")
    if usdg_bal < value:
        raise SystemExit(f"Not enough USDG: have {usdg_bal / 10**6}, "
                         f"need {value / 10**6}. Fund the wallet first.")

    relayer = load_relayer()
    if relayer is not None:
        submitter = relayer
        print(f"Relayer: {relayer.address} submits the authorization "
              f"(payer only signs) — tx sender != payer.")
    else:
        submitter = acct
        print("No relayer.json: payer submits the tx itself.")
    relayer_eth = w3.eth.get_balance(submitter.address)
    print(f"Submitter ETH: {w3.from_wei(relayer_eth, 'ether')}")

    fn = usdg.functions.transferWithAuthorization(
        payer, pay_to, value, valid_after, valid_before, nonce,
        signed.v, signed.r.to_bytes(32, "big"), signed.s.to_bytes(32, "big"))
    # EIP-1559 fees (legacy gasPrice is below the block base fee here).
    base_fee = w3.eth.get_block("latest")["baseFeePerGas"]
    max_priority = 1_000_000
    max_fee = int(base_fee * 1.25) + max_priority
    # Explicit gas cap for estimation: without it the node simulates with
    # 50M gas and the funds check fails on this small balance.
    gas = int(fn.estimate_gas({"from": submitter.address, "gas": 300_000,
                               "maxFeePerGas": max_fee,
                               "maxPriorityFeePerGas": max_priority}) * 1.2)
    tx = fn.build_transaction({
        "from": submitter.address,
        "nonce": w3.eth.get_transaction_count(submitter.address),
        "gas": gas,
        "maxFeePerGas": max_fee,
        "maxPriorityFeePerGas": max_priority,
        "chainId": CHAIN_ID,
    })
    print(f"Submitting transferWithAuthorization (gas {gas}, "
          f"maxFeePerGas {w3.from_wei(max_fee, 'gwei')} gwei, "
          f"max cost {w3.from_wei(gas * max_fee, 'ether')} ETH)...")
    raw = w3.eth.account.sign_transaction(tx, submitter.key)
    tx_hash = w3.eth.send_raw_transaction(raw.raw_transaction)
    print(f"Tx sent: {tx_hash.hex()}")
    print(f"Explorer: {EXPLORER_TX.format(tx_hash.hex())}")
    receipt = w3.eth.wait_for_transaction_receipt(tx_hash, timeout=180)
    print(f"Tx confirmed in block {receipt.blockNumber}, "
          f"status={receipt.status}")
    if receipt.status != 1:
        raise SystemExit("Payment tx reverted!")

    pay_header = (f"stoa3009:{SERVICE_ID}:{terms['pay']['id']}:"
                  f"{terms['pay']['block']}:{payer}")
    # The brief endpoint needs ?token=<token address>; without it the call
    # 400s ("token: a Robinhood Chain token address"). The payment is
    # single-use (one payment = one call), so the token must be on the
    # FIRST call with this header.
    service_url = f"{x402['resource']}?token={BRIEF_TOKEN}"
    print(f"Calling service with X-Stoa-Pay: {pay_header}")
    print(f"Service URL: {service_url}")
    resp = requests.get(service_url,
                        headers={**HEADERS, "X-Stoa-Pay": pay_header},
                        timeout=60)
    print(f"Service responded HTTP {resp.status_code}")
    try:
        result = resp.json()
    except ValueError:
        result = {"text": resp.text[:2000]}
    print(json.dumps(result, indent=2)[:2000])

    receipt_data = {
        "service": svc["name"],
        "serviceId": SERVICE_ID,
        "payId": terms["pay"]["id"],
        "amountUSDG": value / 10**6,
        "payer": payer,
        "payTo": pay_to,
        "submittedBy": submitter.address,
        "gasless": submitter.address.lower() != payer.lower(),
        "txHash": tx_hash.hex(),
        "explorer": EXPLORER_TX.format(tx_hash.hex()),
        "blockNumber": receipt.blockNumber,
        "serviceResult": result,
    }
    with open(RECEIPT_PATH, "w") as f:
        json.dump(receipt_data, f, indent=2)
    print(f"Receipt saved: {RECEIPT_PATH}")


if __name__ == "__main__":
    main()
