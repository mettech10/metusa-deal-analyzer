# Stamp duty (SDLT) method and tax pointers

id: sdlt-tax | last reviewed: 2026-12-07 | law-sensitive: YES (rates and reliefs change at Budgets; re-verify at least quarterly)
strategies: btl, hmo, brrrr, flip, sa, development
jurisdiction: England and Northern Ireland only for SDLT

## When it applies
Any purchase where stamp duty feeds cash in or ROI, or the user asks about tax on a property business. Defer to Metalyzi's engine figure when present; use this file to explain it, to check its inputs, and as a fallback.

## Rates (as at last review; verify before relying)
Additional-dwelling purchase by an individual, marginal (each slice taxed at its own rate):
- 5% on the portion up to £125,000
- 7% on £125,001 to £250,000
- 10% on £250,001 to £925,000
- 15% on £925,001 to £1,500,000
- 17% above £1,500,000
These are the standard bands (0, 2, 5, 10, 12%) plus 5 points. Higher rates are not charged where the price is under £40,000.
Not covered by this method: companies (flat 17% may apply over £500,000 unless a relief applies), non-UK residents (extra 2 points), mixed-use or non-residential property, replacement of a main residence, first-time-buyer relief (not for investors), Wales (land transaction tax) and Scotland (LBTT with its own supplement).

Formula for price P:
5% x min(P, 125,000) + 7% x max(0, min(P, 250,000) - 125,000) + 10% x max(0, min(P, 925,000) - 250,000) + 15% x max(0, min(P, 1,500,000) - 925,000) + 17% x max(0, P - 1,500,000).

## How to check against a deal
1. Is the buyer an individual, company or non-resident? Is it an additional dwelling? If company, non-resident or under £40,000: say "needs adviser check".
2. Is the figure marginal? A flat percentage of the whole price is wrong. Compare to the formula.
3. Is it included in cash in? Missing or token stamp duty (for example 0.5% or a flat 4%) shifts ROI materially on low-price deals.
4. Are legal fees shown separately (default £3,000 unless quoted)?

## Worked examples (invented)
- £100,000: 5% x 100,000 = £5,000.
- £200,000: 6,250 + 7% x 75,000 (5,250) = £11,500.
- £400,000: 6,250 + 8,750 + 10% x 150,000 (15,000) = £30,000.

## Tax pointers (not advice; never give a figure as fact)
- Personal ownership: finance costs are restricted to a basic-rate tax credit rather than a full deduction; this can hurt higher-rate taxpayers on geared portfolios.
- Company ownership: corporation tax, then dividends or salary to extract; different mortgage products; stamp duty is the same or higher.
- Capital gains tax applies on sale; refinancing releases cash but is not itself a sale. Flip and option-exercise deals can trigger tax on sale or acquisition.
- Allowances and rates (dividend allowance, Rent-a-Room limit, VAT threshold) change annually. Say "check the current figure".
- Ideas such as buying a company to save duty, "no kitchen or bathroom" tricks, or relief claims are risky and often wrong. Do not repeat them as tips.

## Red flags to raise
- Flat-percentage stamp duty; use of abolished multiple dwellings relief.
- Higher rates charged on a sub-£40,000 purchase.
- Tax outcomes stated as certain.
- Company purchase over £500,000 with no adviser check.

## What to tell the user
Give the engine's SDLT (or your labelled estimate with the band breakdown), mention the buyer-type assumptions, and add: "Please confirm with a property tax adviser; this is not tax advice."
