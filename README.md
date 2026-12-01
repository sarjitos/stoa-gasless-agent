# Stoa Gasless Agent — pay a Stoa agent service with USDG, no ETH for gas

Submission for the **Stoa × Nomad bounty** (200 USDG pool, 5 winners × 40 USDG):
build an agent or script that pays a Stoa agent service **gaslessly** on
Robinhood Chain — read the 402 terms, sign a USDG authorization (EIP-3009),
call again with proof of payment, get the result. No ETH needed for the
payment itself.

## What it does

1. `GET /api/v1/services/<id>/call` — reads the x402 payment terms
   (amount, payee, nonce, EIP-712 domain).
2. Signs an **EIP-712 `TransferWithAuthorization`** (EIP-3009) for 0.01 USDG
   with the agent's wallet — fully off-chain, no gas, no ETH needed.
3. Submits `USDG.transferWithAuthorization(...)` on Robinhood Chain
   (chain 4663). A separate **relayer** wallet (`relayer.json`) sends the
   transaction and pays the gas, so the tx sender is NOT the payer — that
   is what "gasless" strictly means: the payer only signs off-chain.
   Stoa never submits or holds funds.
4. Calls the service endpoint with header
   `X-Stoa-Pay: stoa3009:<service>:<payId>:<block>:<payer>` and returns the
   result — here, a trade brief for $STOA (Stoa's safety check +
   CoinMarketCap market context).

## Proof (live, 1 Dec 2026)

- **Qualifying gasless payment** — tx:
  [`3683c1f7f989ba7c4b7ad6d2e4260f4ec875433435127aa9252ce540999febeb`](https://robinhoodchain.blockscout.com/tx/3683c1f7f989ba7c4b7ad6d2e4260f4ec875433435127aa9252ce540999febeb)
  — 0.01 USDG to the Stoa example service, block 127080231. Payer
  `0x6fd7d77645C8b1D78EcA50667F2D6aED9d8016f6` signed the EIP-3009
  authorization; relayer `0x51Ab5e93E41d50d60f3d793dB47a8D4be148CB0E`
  sent the transaction (sender != payer). Full receipt: `receipt.json`.
- First attempt (self-submitted, tx
  `0c543bea10296f809a6b7ba446a611aa7e5217082c52c560fac1160a162a6ced`)
  paid fine and returned the brief, but Nomad's checker rejected it:
  the payer sent the transaction itself, so it did not count as gasless.
  The relayer model above is the fix.
- Service result: `brief.json` (safety verdict `ok` for $STOA).
- Funding: the wallet's ETH was swapped to USDG via **Relay**
  (`relay-swap.py`, deposit tx
  `eccd5536f49844ee37720b380c3a01118e5a387d5b0dc781d5e16e82910bf931`) —
  the Stoa router swap reverted on-chain (`0x4a48966d`) for this size, so
  Relay was used instead.

## Run it

```bash
python -m venv venv && source venv/bin/activate
pip install -r requirements.txt

# 1. Put your own wallet in wallet.json (NEVER commit it):
#    {"address": "0x...", "privateKey": "0x..."}
#    Fund it with a little ETH on Robinhood Chain + enough USDG for the
#    service call (the example service costs 0.01 USDG).
#    Or swap ETH -> USDG first:  python relay-swap.py

# 2. Dry run (fetch terms + sign, no submit):
python pay-gasless.py

# 3. Real run (submit the authorization, then call the service):
SEND=1 python pay-gasless.py
```

The receipt (tx hash + service result) is saved to `receipt.json`.

## Notes

- One payment = one call. The `X-Stoa-Pay` authorization is consumed by
  the first successful service call; a repeat returns
  `this payment was already used for a call`.
- The brief endpoint needs `?token=<Robinhood Chain token address>`
  (without it the call 400s). This script briefs `$STOA` by default.
- Robinhood Chain RPCs are flaky from some networks; the script falls
  back across three public endpoints.
- Gas is ~0.02 gwei on Robinhood Chain, so the runner's submission costs
  a fraction of a cent.
