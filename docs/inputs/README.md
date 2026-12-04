# Input register

Received 2026-10-07; the current tariff file was received 2026-12-04. Source documents remain in their original language; newly authored interpretation is English.

| File | Handling | Role |
|---|---|---|
| `brief.md` | Verbatim | User objectives, constraints and mandatory stage sequence |
| `AGENTS.source.md` | Credential removed | Original workstation guidance; root `AGENTS.md` is the applicable cloud adaptation |
| `server-spec.redacted.md` | Production host address replaced with `<VPS_HOST>` | User-provided hardware and production protection rules; not remotely verified |
| `prof_privilegiya.pdf` | Verbatim, five pages | Earlier user-provided VTB tariff evidence; not used as the current tariff after A-09 |
| `moy_online_praym.pdf` | Verbatim, four pages | Earlier user-provided VTB tariff evidence (`Мой Онлайн Прайм`, received 2026-11-03); superseded by `professionalny.pdf` |
| `professionalny.pdf` | Verbatim, four pages | Current user-provided VTB tariff evidence for A-09 (`Профессиональный`, document dated 2026-07-31, received 2026-12-04) |
| `vtb_appendix9_2026-07-31.pdf` | Verbatim, 47 pages | Public VTB brokerage tariffs (Appendix 9 to the Regulation, version of 2026-07-31), downloaded 2026-12-04 from `https://www.vtb.ru/media-files/vtb.ru/sitepages/personal/investicii/documents/reglament/2026-07-31-prilogenie_9_k_reglamentu.pdf`; evidence for the post-2026 derivatives fee (A-09, #472) |
| `manifest.json` | SHA-256 of committed source copies | Detect changes; redacted copies are not claimed to match original byte streams |

## Tariff observations

Earlier PDF extraction, reviewed 2026-10-07:
- Page 5 states no broker commission on derivatives through **2026-12-31 inclusive**; exchange commission depends on instrument.
- Page 1 states a no-broker-commission promotion on exchange-traded funds through the same date. This does not establish zero total cost of liquidating/rebuying LQDT.
- Page 2 lists RUB 150 for securities settlement operations, with shareholder discounts. Incremental applicability to this strategy/account needs clarification.
- Pages 2–4 describe optional Advisory services with different charges, including RUB 10 per derivatives contract in specified cases. Do not substitute these for the base tariff without confirming service subscription.
- Page 5 lists overnight borrowing charges by borrowed asset. These are not automatically financing charges on futures notional or on every margin allocation.

On 2026-12-04 the user confirmed `Профессиональный` as the current tariff (`professionalny.pdf`, document dated 2026-07-31). Its terms relevant here:
- broker commission for the derivatives market is zero through **2026-12-31 inclusive**, the same as `Мой Онлайн Прайм`. The document does not state the post-2026 commission;
- securities and currency broker commission depends on daily turnover: 0.045% up to RUB 1m, 0.035% up to RUB 10m, 0.025% up to RUB 50m, and 0.018% above that;
- ETF (БПИФ) purchases and sales carry no broker commission through 2026-12-31. The securities exchange fee is 0% for maker and 0.03% for taker orders (minimum RUB 0.02);
- the settlement-operations fee is RUB 390 a month, or RUB 100 a month with 300–9000 VTB shares, or zero above that. It is charged only in months with a securities trade;
- overnight margin lending and Advisory Pro charges are separate and are not assumed active.

VTB Appendix 9 (`vtb_appendix9_2026-07-31.pdf`, page 5, item 3.2 "Заключение сделки на Площадке Срочный рынок для Клиентов – физических лиц") sets the derivatives broker commission at **RUB 0 per contract through 2026-12-31 inclusive and RUB 1 per contract from 2027-01-01**. The exceptions listed there (Advisory Pro/Lite subaccounts and plans `Универсальный`, `VIP`, `Профессиональный участник РЦБ`, `Инвестор группа ВТБ`, `Специальный 1/2`) do not include plan No. 60 `Профессиональный`. The same table (page 9) assigns plan No. 60 to scale D for securities. This is the post-2026 term used by A-09.

The earlier `Мой Онлайн Прайм` text below remains as the record of the 2026-11-03 evidence. The current user confirmation and `moy_online_praym.pdf` established the working VTB base tariff until 2026-12-04. The current PDF states: broker commission for the derivatives market is zero through 2026-12-31 inclusive; exchange commission on the derivatives market depends on the instrument; margin lending is free during the trading day and has separate overnight rates; optional Advisory Pro charges are separate and are not assumed active. This does not establish margin rules, collateral eligibility, KPUR treatment, liquidation procedure or pricing after 2026-12-31. Historical tests must not apply this promotion retroactively.

## Security

The uploaded agent file contained a GitHub credential. Its value is absent from all committed copies. The credential was used only for the requested GitHub actions. User should revoke/rotate it after this task because it appeared in an uploaded document. Do not reproduce it in issues, logs, remote URLs or future prompts.
