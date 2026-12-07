# Deal maths: formulas and default assumptions by strategy

id: deal-maths | last reviewed: 2026-12-07 | law-sensitive: no (rates are assumptions, not quotes)
strategies: btl, hmo, brrrr, flip, sa, r2r

## When it applies
Whenever the advisor needs to reproduce, sanity-check or explain a deal's numbers, or the engine output is missing. If Metalyzi's engine output is present, it is the answer (policy rule 4); use this file to explain it and to spot inconsistent inputs.

## Definitions
- **ROI** (cash-on-cash) = annual net cash flow / cash left in the deal.
- **Cash in, mortgaged buy and hold** = deposit + SDLT + legal fees + refurb + furnishing/other.
- **Cash in, refurb-and-refinance or flip** = full purchase price + SDLT + legal fees + refurb (+ furnishing) because the purchase is usually funded without a long-term mortgage first. Bridging and finance costs are separate and often omitted: add them or say they are missing.
- **Cash left in after refinance** = cash in - (refinance LTV x end value). Refinance LTV default 75%.
- **Months to payback** = cash in / monthly profit.
- **Flip profit** = end value - total cost (also show selling costs and tax as not included unless known); flip margin = profit / end value.
- If cash left in is zero or negative, ROI is **not a percentage**: show "not applicable (infinite)" and the cash released. Never print a negative ROI for that case.

## Default assumptions (use when the user gave none; always list them)
| Item | Default |
|---|---|
| Deposit | 25% of price (75% loan, interest-only) |
| Interest rate | 5% (6% for short-stay deals as a cautious setting) |
| Management | 10% of rent single let; 15% HMO (10% only if self-managed) |
| Maintenance and voids | 10% of rent |
| Landlord insurance | about £35 a month for a basic let (more for HMO) |
| Legal fees | £3,000 unless the user has a quote |
| Short-stay platform commission | 15% of turnover |
| Channel manager | about £35 a month |
| Refinance LTV | 75% of end value |
Rates are assumptions, not market quotes. Confirm with a broker.

## How to compute by strategy
1. Choose the strategy sheet: single let, HMO, refinance-to-let, flip, short-stay purchase, rent-to-rent.
2. SDLT: marginal bands with surcharge (see 04-sdlt-and-tax-pointers).
3. Cash in (basis above).
4. Monthly income: rent, or rooms x room rent x occupancy, or nightly rate x 30 x occupancy (short stay).
5. Monthly costs: loan interest (loan x rate / 12), management, maintenance, council tax, utilities, insurance, platform commission, channel manager, cleaning and consumables where relevant.
6. Profit = income - costs; annual = x 12; ROI per the definitions.
7. For any refurb deal, show both the refinance outcome and the flip outcome (see 11-brrr-and-flip).

## Worked examples (invented)
**Mortgaged HMO.** Price £120,000; 5 rooms at £450 = £2,250 a month. Loan £90,000 at 5% = £375 a month. Management 15% £337.50; maintenance 10% £225; council tax £150; bills £300. Costs £1,387.50; profit £862.50 a month = £10,350 a year. SDLT: 5% x £120,000 = £6,000 (the whole price sits in the first band). Cash in: deposit £30,000 + SDLT £6,000 + legals £3,000 + refurb £20,000 + furnishing £6,000 = £65,000. ROI = 10,350 / 65,000 = 15.9%: below the 20% target; check whether rooms or rents can be improved before dismissing it.

**Refurb-and-refinance.** Price £140,000; SDLT £7,300 (£6,250 + 7% x £15,000); legals £3,000; refurb including contingency £40,000. Cash in £190,300. End value £260,000; 75% = £195,000. Cash released £4,700, so ROI is "not applicable (infinite)". Flip comparison: £260,000 - £190,300 = £69,700 (26.8% of end value) before selling costs and tax.

**Short stay purchase quick check.** Rate £150 a night, 65% occupancy: 150 x 30 x 0.65 = £2,925 turnover a month. See 13-serviced-accommodation for cost and break-even tests.

## Not modelled by default (say so when relevant)
Bridging and development finance interest and fees; refinance and broker fees; holding costs during works; selling costs; income tax, corporation tax and capital gains tax; capital repayment; energy-efficiency upgrade work.

## Red flags to raise
- Money-in omits SDLT, legals or refurb.
- Refinance deal showing a negative or large percentage ROI where cash left in is zero or negative.
- Short-stay maintenance taken as a percentage of the mortgage payment instead of turnover.
- Rent unit confusion (weekly vs monthly, per room vs per house).
- Interest rate assumption far below current broker quotes.
- Illustrative sample inputs treated as a real deal.

## What to tell the user
Show a compact table: cash in, income, each cost, monthly and annual profit, ROI (or not applicable plus cash released), payback months, and the list of assumed defaults they can change.
