# Data sourcing: licensed feeds vs scraping

Status: **design spike, for owner sign-off.** No production code changes. Brief item P3-16.
Prepared 2026-12-09. Covers both repos: this Flask backend (`metusa-deal-analyzer`) and the Next.js app (`dealcheck-uk`).

## How to read this

- **Verified**: checked on the official page on 2026-12-09 (link given).
- **Not verified**: we could not or did not read the provider's terms. Treat it as unknown, not as permitted. Several provider sites are not reachable from the build environment, and the brief's open question says the portal terms (Rightmove, Zoopla) need a **legal check**. Nothing here is legal advice.
- Costs and rate limits come from notes in this repo or from account dashboards. Where a figure is only a repo note, it is marked *(repo note, unverified)*.

## Summary

1. **Listing portals are the main risk.**
   - Today we read listings from Rightmove, Zoopla and OnTheMarket, room ads from SpareRoom and OpenRent, and short-let listings from Airbnb. We do this by scraping, through headless browsers or paid scraping intermediaries: Apify, ScrapingBee, Bright Data, Firecrawl, Jina and Playwright/Scrapling.
   - The portals' terms have not been reviewed. Using an intermediary does not change what a portal's terms allow.
   - Recommendation: **replace or licence**. Until legal review, keep each scraper behind a per-provider kill switch, and make sure every feature works with manual entry.
2. **HM Land Registry Price Paid Data is open (OGL) but has two conditions** (verified):
   - A mandatory attribution statement.
   - The *address fields* are licensed by Royal Mail and Ordnance Survey only for personal or non-commercial use, or "to display for the purpose of providing residential property price information services". Any other use needs Royal Mail's permission.
   - Showing sold comparables to a user plausibly fits the display purpose. Storing addresses in the discovery database, scoring, or **passing them on through our public API/MCP** needs confirmation.
3. **Commercial APIs** (PropertyData, AirROI, Ideal Postcodes) are the right direction, but each contract must be checked for three rights: display to end users, storage or caching, and **redistribution through our API/MCP** (task: MCP/API v2).
4. **Open government data** (EPC register, planning.data.gov.uk Article 4, police.uk, TfL) is low risk. Each needs its attribution or notice confirmed and shown.

## Inventory

| # | Source | Used for | Access | Code | Licence / terms | Attribution | Cost / rate limits | Fallback today |
|---|---|---|---|---|---|---|---|---|
| 1 | **HM Land Registry Price Paid Data** | Sold comparables, area averages, ARV and GDV comps, benchmarks, discovery sold ingest | SPARQL / linked data (`landregistry.data.gov.uk`), bulk CSV (`prod.publicdata.landregistry.gov.uk`) | BE `land_registry.py`, `scripts/update_benchmarks.py`; FE `lib/discovery/ingestSold.ts`, `lib/gdvComparables.ts` | **OGL v3.0 (verified)**. Address fields: personal or non-commercial use, or display for residential price information services; anything else needs Royal Mail ([source](https://www.gov.uk/government/statistical-data-sets/price-paid-data-downloads)) | **Required (verified):** "Contains HM Land Registry data © Crown copyright and database right 2021. This data is licensed under the Open Government Licence v3.0." | Free. Updated on the 20th working day of each month (verified) | PropertyData sold prices, then the postcode benchmark |
| 2 | **UK House Price Index** | Portfolio revaluation (P3-10, open PR) | Land Registry linked data | FE `lib/portfolio/hpi.ts` | Published by HM Land Registry ([collection](https://www.gov.uk/government/collections/uk-house-price-index-reports)); licence wording **not verified** | Expected OGL statement; **confirm wording** | Free | No update; keeps the last value |
| 3 | **EPC register** | Floor area, EPC band, ARV comps | Legacy `epc.opendatacommunities.org` (BE `app.py`); new `api.get-energy-performance-data.communities.gov.uk` (BE `arv_calculator.py`; FE) | as listed | Bulk access "subject to the terms of a copyright notice"; owners can opt out ([source](https://www.gov.uk/guidance/energy-performance-certificates-opt-out-of-public-disclosure), verified). Notice text **not verified** | Per the copyright notice (not verified) | Free with registration (`EPC_API_*` keys) | User-entered size and band |
| 4 | **planning.data.gov.uk** | Article 4 directions, licensing geography | API plus a nightly ingest | BE `scripts/ingest_article4.py`, `licensing/*`; FE | Not verified | Not verified | Free | Council list in `licensing/` |
| 5 | **police.uk** | Area crime context | API | BE `app.py` `get_crime_data` | Not verified | Not verified | Free | Section hidden |
| 6 | **TfL Unified API** | London transport context | API (`TFL_APP_ID/KEY`) | BE `transport_api.py` | Not verified | Not verified | Free with key | National Rail station list |
| 7 | **Station list** | UK transport context outside London | Static table in code, "coordinates from Wikipedia/OpenStreetMap" | BE `national_rail.py` | OpenStreetMap data is ODbL and Wikipedia is CC BY-SA. Both normally need attribution; **not verified for our use** | Probably needed | Free | — |
| 8 | **postcodes.io** | Postcode to lat/long, council, nation | Public API | BE many modules; FE | Not verified | Not verified | Free; rate limits not verified | Ideal Postcodes; AI location lookup |
| 9 | **Ideal Postcodes** | Address lookup | API (`IDEAL_POSTCODES_API_KEY`) | BE `app.py` | Commercial; terms not verified | Not verified | Paid per lookup (account) | postcodes.io |
| 10 | **PropertyData** | Rental valuations, sold prices, area context, SA data | API (`api.propertydata.co.uk`) | BE `property_data.py`, `airroi_service.py`, `arv_calculator.py`, `app.py`; FE | Commercial contract; **not verified** | Not verified | £49–149/month *(repo note `propertydata_api.md`, unverified)*; per-call credits | Land Registry, scraped rents, benchmarks |
| 11 | **AirROI** | SA nightly rate, occupancy, active listings | API (`AIRROI_API_KEY`) | BE `airroi_service.py`; FE `sa-comparables` | Commercial; not verified | Not verified | Account | Apify Airbnb scrape, then user inputs |
| 12 | **Rightmove** | Listing import, discovery search, GDV comps | Scraping: Apify actor, Scrapling/Playwright, FE scrapers | BE `app.py`, `scrapling_extractor.py`, `deals_api.py`; FE `lib/scrapers/rightmove-*` | **Not reviewed — legal check needed** | — | Intermediary costs | Manual entry |
| 13 | **Zoopla** | Listing import | Scraping: Apify, Playwright, FE scraper | BE `app.py`, `playwright_scraper.py`; FE `lib/scrapers/zoopla-listing-scraper.ts` | **Not reviewed — legal check needed** | — | Intermediary costs | Manual entry |
| 14 | **OnTheMarket** | Listing import, discovery | Scraping: Apify, Scrapling, Playwright | BE `app.py`, `adaptive_scraper.py`, `deals_api.py` | **Not reviewed — legal check needed** | — | Intermediary costs | Manual entry |
| 15 | **SpareRoom** | HMO room rents | Scraping: Apify, Bright Data, Playwright | BE `spareroom_scraper.py`, `brightdata_browser.py`, `app.py` | **Not reviewed — legal check needed** | — | Bright Data and Apify costs | OpenRent, PropertyData, benchmarks |
| 16 | **OpenRent** | Room rents | Direct HTTP scrape with a browser-like Referer | BE `app.py` `scrape_openrent_rooms` | **Not reviewed — legal check needed** | — | — | PropertyData, benchmarks |
| 17 | **Airbnb** | SA comparables | Apify `tri_angle/airbnb-scraper` | BE `app.py` | **Not reviewed — legal check needed** | — | "$30/mo subscription required" *(code comment, unverified)* | AirROI, user inputs |
| 18 | **Scraping intermediaries**: Apify, ScrapingBee, Bright Data, Firecrawl, Jina | Run the scrapes above | Paid APIs and proxies (`APIFY_*`, `SCRAPINGBEE_API_KEY`, `BRIGHTDATA_*`, `FIRECRAWL_API_KEY`) | BE `app.py`, `brightdata_browser.py`, `spareroom_scraper.py` | Their terms cover *their* service. They do **not** grant rights to the target site's data | — | Per account | Each other, then basic HTTP |
| 19 | **AI providers** (Anthropic default, OpenAI optional) | Narrative, area analysis, location fallback | API | BE `ai_gateway.py`; FE `lib/aiGateway.ts` | Commercial; not a data source for comps, but third-party data we send them must be allowed to be sent | — | Per token | Analysis without narrative |

## Attribution we must show

| Data | Statement | Where | Status |
|---|---|---|---|
| HM Land Registry Price Paid Data | "Contains HM Land Registry data © Crown copyright and database right 2021. This data is licensed under the Open Government Licence v3.0." | Every surface that shows sold prices: results comps, PDF evidence page, discovery, and API/MCP responses | **Verified wording; not yet shown everywhere** |
| UK HPI | OGL statement (confirm exact wording) | Portfolio valuation | To confirm |
| EPC register | Per the copyright notice | Wherever EPC band or floor area is shown as evidence | To confirm |
| planning.data.gov.uk, police.uk, TfL, postcodes.io (ONS/OS data) | Per each licence | Relevant cards | To confirm |
| OpenStreetMap / Wikipedia (station table) | ODbL / CC BY-SA attribution | Transport card | To confirm, or replace the table with an OGL source |

## Recommendations

| Source | Recommendation | Why | What changes (future PR, not this one) |
|---|---|---|---|
| Land Registry PPD | **Keep** | Open, authoritative, free | Add the attribution statement on every surface. Confirm with Royal Mail whether storing and redistributing address fields (discovery DB, API/MCP) is covered; until then, return postcode district + price + date through the public API, without street address |
| UK HPI | **Keep** | Open | Confirm the licence wording; add attribution |
| EPC register | **Keep**; consolidate | Open, needed for size and band | Move the legacy `opendatacommunities` calls to the new API used in `arv_calculator.py`; read and record the copyright notice |
| planning.data.gov.uk | **Keep** | Open, authoritative for Article 4 | Record the licence and attribution |
| police.uk, TfL | **Keep** | Open | Record the licence and attribution |
| Station table (OSM / Wikipedia) | **Replace** | Share-alike or attribution terms on hand-copied data | Use an OGL station dataset, or add ODbL attribution |
| postcodes.io | **Keep** (or self-host the ONS Postcode Directory) | Free; underlying data is open | Record its terms; self-hosting removes the rate-limit and availability risk |
| Ideal Postcodes | **Keep / review** | Licensed PAF via the provider | Confirm the contract allows our use and caching |
| PropertyData | **Licence (primary)** | Licensed comps and rents, replacing scraped rents | Confirm the contract covers display, caching and **redistribution via our API/MCP**; budget the credits |
| AirROI | **Licence (primary for SA)** | Licensed SA data, replacing the Airbnb scrape | Same three rights as PropertyData |
| Rightmove, Zoopla, OnTheMarket | **Replace or licence after legal review** | Terms not reviewed; scraping is the highest legal and break risk | Default listing import to user-pasted details or a licensed feed; keep scrapers off by default behind a per-provider flag |
| SpareRoom, OpenRent | **Replace** | As above | Use PropertyData rents and HMO benchmarks; a licensed room-rent source if one exists |
| Airbnb (via Apify) | **Replace** | As above | AirROI |
| Apify, ScrapingBee, Bright Data, Firecrawl, Jina | **Retire with the scrapers** | They don't change the portals' terms | Remove the keys once the replacements are live |

## Cross-cutting design (for later PRs)

- **Provider registry:** one table (in code) listing each provider's licence status, attribution text, cache TTL, and whether its data may be stored or redistributed. API/MCP responses include only fields whose provider allows redistribution.
- **Kill switches:** one env flag per scraped provider, **off by default** in production until legal sign-off. Every feature must still produce a result from manual input.
- **Provenance:** each evidence row (P3-01) carries `source` and `licence`; the PDF Evidence & Sources page (P3-11) and API responses show the attribution.
- **Caching:** store what each licence allows. For Price Paid Data, keep transaction id, price, date and postcode until the address-data question is answered.

## Decision table (owner sign-off)

| Decision | Options | Recommended | Owner decision | Date |
|---|---|---|---|---|
| D1. Listing portal scraping (Rightmove, Zoopla, OnTheMarket) | Keep / Off by default pending legal review / Licence | Off by default pending legal review | ☐ | |
| D2. Room-rent scraping (SpareRoom, OpenRent) | Keep / Replace with PropertyData | Replace | ☐ | |
| D3. Airbnb scraping via Apify | Keep / Replace with AirROI | Replace | ☐ | |
| D4. Land Registry address fields in storage and API/MCP | Ask Royal Mail / Strip addresses from storage and API / Keep as is | Ask Royal Mail; strip from API until answered | ☐ | |
| D5. Add HM Land Registry attribution on every surface | Yes / No | Yes (licence requirement) | ☐ | |
| D6. PropertyData and AirROI contracts cover display, caching and redistribution | Confirmed / Renegotiate / Not needed | Confirm before MCP/API v2 ships | ☐ | |
| D7. Replace the OSM/Wikipedia station table | Yes / Add attribution | Yes | ☐ | |
| D8. Self-host postcode lookup (ONS Postcode Directory) | Yes / Keep postcodes.io | Keep for now; revisit on rate limits | ☐ | |

## Open questions

- Rightmove, Zoopla, OnTheMarket, SpareRoom, OpenRent and Airbnb terms of use: **legal review needed** (brief P3-16 open question). Not read for this document.
- The exact EPC copyright notice, and the licences for planning.data.gov.uk, police.uk, TfL and postcodes.io: to be read and recorded.
- Royal Mail's position on Price Paid address fields for storage, scoring and API redistribution.
