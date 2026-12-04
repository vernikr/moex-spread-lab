# b01 — Account, funding and risk envelope

Status: partially resolved, still blocks declaring live trading safe/approved. Updated 2026-11-03.

- b01.1 — **Partly resolved:** user confirms final loss means LQDT-relative shortfall; assistant selected delegated interim drawdown/action defaults in `../risk/pilot-policy.md`. Still open: per-idea/aggregate stress calibration, time-varying risk headroom and tax-sensitive evaluation. R05/R07/R08; numerical defaults are not empirical validation.
- b01.2 — **Partly resolved:** maximum additional allocation selected as 15,000 cumulative gross for the entire pilot, within 45,000 gross contributed funding; each use still needs explicit approval. Still open: actual origin/arrival time, prefunded survival capacity, practical collateral control and emergency availability. R01/R07/R08 plus user operational facts.
- b01.3 — **Partly resolved for offline modelling:** user confirms EBS and КПУР; R01 confirms public VTB EBS/LQDT/liquidation mechanics and the 07.10.2026 LQDT КПУР discount of 8%. Still open: exact EBS perimeter, client coefficients, pair offset, cash-VМ settlement and account-level recourse. Working values are in `../../packages/accounting/docs/vtb-account-risk-profile.md`.
- b01.4 — **Partly resolved:** the user confirms the current VTB `Профессиональный` tariff (A-09); VTB broker commission for the derivatives market is zero through 2026-12-31 inclusive and RUB 1 per contract from 2027-01-01 (VTB Appendix 9, item 3.2). Still open: exchange-fee history, optional-service status, BCS tariff, incremental costs and tax scope without inferring residency. R02/R05 plus dated primary/account evidence.

Resolution evidence: dated decisions and applicable redacted broker/account documents. No passwords or account identifiers required. Keep this group open until all parts are resolved; no archive yet.
