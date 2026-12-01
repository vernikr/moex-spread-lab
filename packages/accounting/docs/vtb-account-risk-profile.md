# VTB EBS/KPUR account-risk profile

VTB EBS (unified brokerage account) and КПУР are user-confirmed account attributes ([A-10](../../../docs/decisions.md)). This is retained research context, not an implemented capital pre-screen; #413 retired that API and CLI. It is an offline working contract, not a client-specific broker calculation, collateral ring-fence or authorization to fund or trade.

## Risk and cash boundary

- [R01](../../../docs/research/results/received/R01/R01.md) gives `НПР1 = S − M0 − Sблок`, `НПР2 = S − Mx` and `Mx = 0.5 × M0`; `S` is broker-valued portfolio wealth, not settled RUB. The broker may calculate `M0 = ГО × k` under client terms. `НПР2 < 0` triggers broker closure; for КПУР, `НПР2 = 0` is a working closure target subject to stricter terms. Restrictive times are broker deadlines, not guaranteed notice, reaction time or preservation of both legs.
- EBS can expose core LQDT to broker recourse. Verify its eligibility, discount and actual client treatment; never count it as pilot cash, variation-margin liquidity, a pair-margin offset or a cap on account loss. Entry funding and cash reserves stay within the [pilot policy](../../../docs/risk/pilot-policy.md).
- ISS inputs do not establish VTB's client coefficients or historical margin. Actual simulation margin follows the explicit model in `core.margin`; the retired V/C screen is not a replacement for broker terms. Keep cash available for variation margin independently of collateral value.
- The [R02](../../../docs/research/results/received/R02/R02.md) EBS under-covered-margin sensitivity is `max(ГО − RUB_cash, 0) × (key_rate + 0.02) × calendar_days / 365(366)`. The retained `ebs_undercovered_margin_charge` helper uses 365. Verify the applicable portfolio/tariff clause (EBS §16 versus separate futures §17), key rate, cash classification and valuation time; this is not a known account debit or a substitute for transaction costs.

## Retired screen (#413)

The old `assess_vtb_pair` API, `account-risk-check` command, VM/uncertainty buffer constants and `vtb-account-risk.v1` output are removed. Pair preparation, standalone screener and carry reports no longer run or publish these preliminary stress scenarios. `carry-strategy.v2` and `msl-accounting.v2` identify the reduced contracts. The independent EBS undercovered-margin charge helper and its input validation remain; it is a sensitivity, not an observed broker debit.

Removal does not grant unlimited capital or replace actual positions, margin, costs, funding or reconciliation. The future capital/negative-limit model is not implemented by this cleanup.

The exact EBS perimeter, individual risk coefficients, pair offset, LQDT attribution, RUB settlement for VM/fees, liquidation sequence and shared-account recourse remain unresolved under [b01](../../../docs/blockers/b01-account-and-risk.md). Stress calibration, funding arrival/availability and applicable optional fees also need evidence; emergency funding needs explicit approval. Unknown safety-critical terms cannot be treated as zero cost or unlimited capacity; live activation stays blocked.
