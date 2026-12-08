from flask import Flask, render_template, request, jsonify, send_file, session, redirect, url_for, abort
from flask_cors import CORS
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from werkzeug.security import generate_password_hash, check_password_hash
from functools import wraps
from collections import defaultdict
import threading
import json
import os
import hmac
import hashlib
from datetime import datetime, timedelta
import pdfkit
from jinja2 import Template
import requests
import secrets
import re
import io
from html import escape
from ai_gateway import ai_gateway
from regulatory_context import REGULATORY_CONTEXT
from projection import (
    DEFAULT_CAPITAL_GROWTH_PCT, DEFAULT_COST_GROWTH_PCT, DEFAULT_RENT_GROWTH_PCT,
    monthly_mortgage_payment, project_years,
)

# Import Land Registry API
from land_registry import land_registry

# Import PropertyData API (premium data)
from property_data import property_data, get_market_context as get_propertydata_context

# Import Transport APIs
from transport_api import transport_api, get_transport_context  # TfL (London)
from national_rail import national_rail, get_national_rail_context  # UK-wide

# Import Web Scrapers
from scrapling_extractor import extract_property_from_url  # For most sites

# Import SpareRoom scraper (Bright Data Scraping Browser)
try:
    from spareroom_scraper import SpareRoomScraper, scrape_spareroom_live
    SPAREROOM_AVAILABLE = True
except ImportError:
    SPAREROOM_AVAILABLE = False
    print("[WARN] spareroom_scraper not available — SpareRoom live scraping disabled")

# Import Airroi service (SA/R2SA short-let market data)
try:
    from airroi_service import airroi_service
    AIRROI_AVAILABLE = airroi_service.is_configured()
except ImportError:
    AIRROI_AVAILABLE = False
    airroi_service = None
    print("[WARN] airroi_service not available — Airroi SA market data disabled")

# Import shared ARV calculator (Flip + BRRRR) and GDV calculator (Development)
try:
    from arv_calculator import calculate_arv as _calculate_arv
    ARV_CALCULATOR_AVAILABLE = True
except ImportError:
    ARV_CALCULATOR_AVAILABLE = False
    _calculate_arv = None
    print("[WARN] arv_calculator not available — auto-ARV disabled")

try:
    from arv_calculator import calculate_gdv as _calculate_gdv
    GDV_CALCULATOR_AVAILABLE = True
except ImportError:
    GDV_CALCULATOR_AVAILABLE = False
    _calculate_gdv = None
    print("[WARN] calculate_gdv not available — auto-GDV disabled")

def _parse_property_markdown(text: str, source: str = 'scraper') -> dict:
    """Parse property details from markdown/plain text returned by a scraper.
    Shared by scrape_with_jina() and scrape_with_firecrawl().
    """
    data = {
        'address': None,
        'postcode': None,
        'price': None,
        'property_type': None,
        'bedrooms': None,
        'description': None,
        'sqm': None,
    }

    # --- Price ---
    price_patterns = [
        r'£([\d,]+)',
        r'price[":\s]*£?([\d,]+)',
    ]
    for pattern in price_patterns:
        price_match = re.search(pattern, text, re.IGNORECASE)
        if price_match:
            try:
                val = int(price_match.group(1).replace(',', ''))
                if val > 10000:
                    data['price'] = val
                    break
            except Exception:
                pass

    # --- Bedrooms ---
    bed_candidates = []

    bed_near_type = re.search(
        r'(\d+)\s*bed(?:room)?s?\s+(?:semi-detached|detached|terraced|flat|house|bungalow|apartment)',
        text, re.IGNORECASE
    )
    if bed_near_type:
        val = int(bed_near_type.group(1))
        if 1 <= val <= 20:
            bed_candidates.append(('near_type', val, 90))

    title_bed = re.search(r'^Title:.*?(\d+)\s*bed', text[:500], re.IGNORECASE | re.MULTILINE)
    if title_bed:
        val = int(title_bed.group(1))
        if 1 <= val <= 20:
            bed_candidates.append(('title', val, 80))

    plain_bed = re.search(r'(\d+)\s*bed(?:room)?s?', text, re.IGNORECASE)
    if plain_bed:
        val = int(plain_bed.group(1))
        if 1 <= val <= 20:
            bed_candidates.append(('plain', val, 50))

    if bed_candidates:
        bed_candidates.sort(key=lambda x: x[2], reverse=True)
        data['bedrooms'] = bed_candidates[0][1]
        print(f"[{source}] Bedroom candidates: {bed_candidates}")
    else:
        data['bedrooms'] = None

    # --- Property type ---
    property_types = ['semi-detached', 'detached', 'semi', 'terraced', 'flat', 'bungalow', 'apartment']
    for ptype in property_types:
        if re.search(r'\b' + ptype + r'\b', text, re.IGNORECASE):
            data['property_type'] = 'Semi-Detached' if ptype.lower() == 'semi' else ptype.title()
            break

    # --- Floor area (sqm) ---
    sqm_val = None
    sqm_patterns_list = [
        (r'(\d+(?:\.\d+)?)\s*(?:sq\.?\s*m|m²|m2|sqm)\b', False),
        (r'(\d+(?:\.\d+)?)\s*(?:sq\.?\s*ft|ft²|sqft)\b', True),
    ]
    for pat, is_sqft in sqm_patterns_list:
        m = re.search(pat, text, re.IGNORECASE)
        if m:
            val = float(m.group(1))
            if is_sqft:
                val = val / 10.764
            if 10 <= val <= 2000:
                sqm_val = round(val, 1)
                break
    data['sqm'] = sqm_val
    print(f"[{source}] Floor area: {sqm_val} sqm")

    # --- Postcode ---
    VALID_AREAS = {
        'AB', 'AL', 'B', 'BA', 'BB', 'BD', 'BH', 'BL', 'BN', 'BR', 'BS', 'BT',
        'CA', 'CB', 'CF', 'CH', 'CM', 'CO', 'CR', 'CT', 'CV', 'CW', 'DA', 'DD',
        'DE', 'DG', 'DH', 'DL', 'DN', 'DT', 'DY', 'E', 'EC', 'EH', 'EN', 'EX',
        'FK', 'FY', 'G', 'GL', 'GU', 'HA', 'HD', 'HG', 'HP', 'HR', 'HS', 'HU',
        'HX', 'IG', 'IP', 'IV', 'KA', 'KT', 'KW', 'KY', 'L', 'LA', 'LD', 'LE',
        'LL', 'LN', 'LS', 'LU', 'M', 'ME', 'MK', 'ML', 'N', 'NE', 'NG', 'NN',
        'NP', 'NR', 'NW', 'OL', 'OX', 'PA', 'PE', 'PH', 'PL', 'PO', 'PR', 'RG',
        'RH', 'RM', 'S', 'SA', 'SE', 'SG', 'SK', 'SL', 'SM', 'SN', 'SO', 'SP',
        'SR', 'SS', 'ST', 'SW', 'SY', 'TA', 'TD', 'TF', 'TN', 'TQ', 'TR', 'TS',
        'TW', 'UB', 'W', 'WA', 'WC', 'WD', 'WF', 'WN', 'WR', 'WS', 'WV', 'YO', 'ZE'
    }

    postcode_pattern = r'[A-Z]{1,2}\d[A-Z\d]?(?:\s)?\d[A-Z]{2}'
    all_postcodes = re.findall(postcode_pattern, text.upper())

    def format_postcode(pc):
        pc = pc.strip()
        if ' ' not in pc:
            pc = pc[:-3] + ' ' + pc[-3:]
        return pc

    def is_valid_area(pc):
        area = pc.split()[0]
        area_letters = ''.join(c for c in area if c.isalpha())
        return area_letters in VALID_AREAS

    def valid_pc(fp):
        return (re.match(r'^[A-Z]{1,2}\d[A-Z\d]?\s\d[A-Z]{2}$', fp)
                and is_valid_area(fp))

    found_postcode = None

    # Strategy 0: scan the first 1200 chars (title/URL are at the top)
    header_pcs = re.findall(postcode_pattern, text[:1200].upper())
    for pc in header_pcs:
        fp = format_postcode(pc)
        if valid_pc(fp):
            found_postcode = fp
            print(f"[{source}] Postcode from header scan: {fp}")
            break

    # Strategy 1: parse the "Title:" line
    if not found_postcode:
        title_search = re.search(r'Title:\s*(.+)', text, re.IGNORECASE)
        if title_search:
            title_text = title_search.group(1)
            title_pcs = re.findall(postcode_pattern, title_text.upper())
            for pc in title_pcs:
                fp = format_postcode(pc)
                if valid_pc(fp):
                    found_postcode = fp
                    print(f"[{source}] Postcode from title line: {fp}")
                    break

    # Strategy 2: explicit label — "Postcode: OL1 3LA"
    if not found_postcode:
        explicit = re.search(
            r'postcode[:\s]+([A-Z]{1,2}\d[A-Z\d]?(?:\s)?\d[A-Z]{2})',
            text, re.IGNORECASE
        )
        if explicit:
            fp = format_postcode(explicit.group(1).upper())
            if valid_pc(fp):
                found_postcode = fp
                print(f"[{source}] Postcode from explicit label: {fp}")

    # Strategy 3: score every candidate; penalise agent/footer context
    if not found_postcode:
        postcode_scores = {}
        for pc in all_postcodes:
            formatted_pc = format_postcode(pc)
            if formatted_pc in postcode_scores:
                continue
            if not valid_pc(formatted_pc):
                continue

            best_score = 0
            for match in re.finditer(re.escape(pc), text.upper()):
                idx = match.start()
                context = text[max(0, idx - 300):idx + 300].lower()
                score = 0

                if idx < 3000:
                    score += 60

                if any(w in context for w in ['price', '£', 'for sale', 'asking']):
                    score += 80
                if any(w in context for w in ['bedroom', 'bed', 'house', 'flat', 'property']):
                    score += 60
                if any(w in context for w in ['road', 'street', 'avenue', 'lane', 'drive', 'close']):
                    score += 50
                if 'address' in context or 'postcode' in context:
                    score += 40

                if any(w in context for w in ['estate agent', 'branch', 'contact us',
                                               'tel:', 'phone', 'call us', 'our office']):
                    score -= 200
                if any(w in context for w in ['agent address', 'agent postcode',
                                               'branch address', 'office address']):
                    score -= 100
                if any(w in context for w in ['vat', 'registration', 'company number']):
                    score -= 200

                best_score = max(best_score, score)
            postcode_scores[formatted_pc] = best_score

        if postcode_scores:
            sorted_pcs = sorted(postcode_scores.items(), key=lambda x: x[1], reverse=True)
            print(f"[{source}] Postcode candidates: {sorted_pcs[:5]}")
            best_postcode = sorted_pcs[0][0] if sorted_pcs[0][1] >= 0 else None
            found_postcode = best_postcode
            print(f"[{source}] Selected postcode (scored): {best_postcode}")
        else:
            print(f"[{source}] No valid postcodes found")

    data['postcode'] = found_postcode

    # --- Address ---
    title_line = re.search(r'^Title:\s*(.+)$', text, re.MULTILINE | re.IGNORECASE)
    if title_line:
        title = title_line.group(1).strip()
        title = re.sub(
            r'\s*[-|]\s*(Rightmove|Zoopla|OnTheMarket|Property|For Sale).*',
            '', title, flags=re.IGNORECASE
        )
        title = title.strip()
        if title and len(title) > 5:
            if data['postcode'] and data['postcode'] not in title:
                title = f"{title}, {data['postcode']}"
            data['address'] = title

    if not data['address']:
        addr_pattern = re.search(
            r'([A-Z][a-z]+(?:\s[A-Z][a-z]+)?\s+(?:Road|Street|Avenue|Lane|Drive|Way|Close|Crescent|Gardens))'
            r'[,\s]+([^,\n]{5,50})',
            text
        )
        if addr_pattern:
            data['address'] = f"{addr_pattern.group(1)}, {addr_pattern.group(2).strip()}"

    if not data['address']:
        data['address'] = "Address not available"

    print(f"[{source}] Extracted: price={data['price']}, beds={data['bedrooms']}, "
          f"sqm={data['sqm']}, postcode={data['postcode']}, address={str(data['address'])[:60]}")
    return data


def _apify_run_actor(actor_id: str, input_payload: dict, timeout_secs: int = 60) -> list:
    """Run an Apify actor synchronously and return its dataset items.
    Uses the run-sync-get-dataset-items endpoint so we get results in one call.
    Returns a list of result objects, or an empty list on failure.
    """
    if not APIFY_API_TOKEN:
        print(f"[Apify] ERROR: No APIFY_API_TOKEN configured — skipping actor {actor_id}. "
              "Set APIFY_API_TOKEN in environment variables.")
        return []

    # Apify API requires username~actorName format (tilde, not slash) in URLs
    api_actor_id = actor_id.replace('/', '~')
    api_url = (
        f'https://api.apify.com/v2/acts/{api_actor_id}/run-sync-get-dataset-items'
        f'?token={APIFY_API_TOKEN}&timeout={timeout_secs}&memory=512'
    )
    print(f"[Apify/{actor_id}] Starting run — timeout={timeout_secs}s, memory=512MB")
    print(f"[Apify/{actor_id}] Input payload: {json.dumps(input_payload)[:300]}")
    try:
        response = requests.post(
            api_url,
            json=input_payload,
            timeout=timeout_secs + 10,
        )
        print(f"[Apify/{actor_id}] HTTP {response.status_code} — "
              f"Content-Length: {len(response.content)} bytes")

        if response.status_code not in (200, 201):
            if response.status_code == 402:
                print(f"[Apify/{actor_id}] PAYMENT REQUIRED — free plan credit may be exhausted "
                      "or actor requires paid subscription. Check https://console.apify.com/billing")
            elif response.status_code == 404:
                print(f"[Apify/{actor_id}] ACTOR NOT FOUND — the actor ID may be incorrect or "
                      "the actor has been removed from Apify Store")
            elif response.status_code == 401:
                print(f"[Apify/{actor_id}] UNAUTHORIZED — APIFY_API_TOKEN is invalid or expired. "
                      "Generate a new token at https://console.apify.com/settings/integrations")
            else:
                print(f"[Apify/{actor_id}] ERROR: HTTP {response.status_code} — {response.text[:500]}")
            return []

        items = response.json()
        if not isinstance(items, list):
            # Apify sometimes returns a run status object instead of dataset items
            if isinstance(items, dict) and items.get('status'):
                run_status = items.get('status')
                print(f"[Apify/{actor_id}] Actor run status: {run_status}")
                if run_status in ('FAILED', 'TIMED-OUT', 'ABORTED'):
                    print(f"[Apify/{actor_id}] Actor run {run_status}: {items.get('statusMessage', 'no details')}")
                return []
            print(f"[Apify/{actor_id}] Unexpected response shape: {str(items)[:500]}")
            return []

        if len(items) == 0:
            print(f"[Apify/{actor_id}] WARNING: Actor returned empty dataset (0 items). "
                  "The actor ran successfully but found no data for this input.")
        else:
            print(f"[Apify/{actor_id}] Success — returned {len(items)} item(s)")
        return items
    except requests.exceptions.Timeout:
        print(f"[Apify/{actor_id}] TIMEOUT after {timeout_secs + 10}s — "
              "actor may need more time or is stuck")
        return []
    except requests.exceptions.ConnectionError as e:
        print(f"[Apify/{actor_id}] CONNECTION ERROR — cannot reach api.apify.com: {e}")
        return []
    except Exception as e:
        print(f"[Apify/{actor_id}] EXCEPTION: {type(e).__name__}: {e}")
        return []


def _parse_price(raw) -> int | None:
    """Parse a price value from various formats (int, '£250,000', '250000 GBP', etc.)."""
    if raw is None:
        return None
    try:
        return int(str(raw).replace('£', '').replace(',', '').replace('GBP', '').split()[0])
    except Exception:
        return None


def _parse_int(raw) -> int | None:
    """Safely coerce a value to int."""
    try:
        return int(raw) if raw is not None else None
    except Exception:
        return None


def scrape_rightmove_with_apify(url: str) -> dict:
    """Scrape a single Rightmove listing using the Apify Rightmove actor.
    Returns a rich dict with all available property fields.
    """
    print(f"[Apify/Rightmove] Scraping {url}")
    items = _apify_run_actor(
        APIFY_RIGHTMOVE_ACTOR_ID,
        {'propertyUrls': [{'url': url}], 'maxProperties': 1},
        timeout_secs=55,
    )
    if not items:
        return None

    item = items[0]

    # ── Images ───────────────────────────────────────────────────────────────
    images_raw = item.get('images') or item.get('propertyImages') or []
    if isinstance(images_raw, list):
        image_urls = [
            (img.get('srcUrl') or img.get('url') or img) if isinstance(img, dict) else str(img)
            for img in images_raw
        ]
        image_urls = [u for u in image_urls if isinstance(u, str) and u.startswith('http')]
    else:
        image_urls = []

    floorplan_raw = item.get('floorplans') or item.get('floorPlanImages') or []
    if isinstance(floorplan_raw, list):
        floorplan_urls = [
            (fp.get('srcUrl') or fp.get('url') or fp) if isinstance(fp, dict) else str(fp)
            for fp in floorplan_raw
        ]
        floorplan_urls = [u for u in floorplan_urls if isinstance(u, str) and u.startswith('http')]
    else:
        floorplan_urls = []

    # ── Agent ────────────────────────────────────────────────────────────────
    agent_raw = item.get('agent') or item.get('contactInfo') or {}
    if isinstance(agent_raw, str):
        agent = {'name': agent_raw}
    elif isinstance(agent_raw, dict):
        agent = agent_raw
    else:
        agent = {}

    # ── Key features ────────────────────────────────────────────────────────
    features_raw = item.get('keyFeatures') or item.get('features') or []
    if isinstance(features_raw, str):
        features = [f.strip() for f in features_raw.split('\n') if f.strip()]
    elif isinstance(features_raw, list):
        features = [str(f) for f in features_raw if f]
    else:
        features = []

    # ── Tenure / lease ───────────────────────────────────────────────────────
    tenure_raw = item.get('tenure') or item.get('tenureType') or ''
    if isinstance(tenure_raw, dict):
        tenure_type = tenure_raw.get('tenureType') or tenure_raw.get('type') or ''
        lease_years = _parse_int(tenure_raw.get('yearsRemainingOnLease') or tenure_raw.get('leaseYearsRemaining'))
    else:
        tenure_type = str(tenure_raw)
        lease_years = None

    # ── Floor area ───────────────────────────────────────────────────────────
    # dhrumil/rightmove-scraper returns sizeSqFeetMin/Max; other actors use floorAreaSqft/sqft
    sqft = _parse_int(
        item.get('floorAreaSqft')
        or item.get('sqft')
        or item.get('sizeSqFeetMax')
        or item.get('sizeSqFeetMin')
    )
    sqm = item.get('floorAreaSqm') or item.get('sqm')

    # Fallback: parse floor area from description / descriptionHtml / features text
    if not sqft and not sqm:
        text_sources = [
            item.get('description') or '',
            item.get('descriptionHtml') or '',
            ' '.join(item.get('features') or []) if isinstance(item.get('features'), list) else '',
            ' '.join(item.get('keyFeatures') or []) if isinstance(item.get('keyFeatures'), list) else '',
        ]
        combined_text = ' '.join(text_sources)
        import re as _re
        sqft_patterns = [
            (r'(\d[\d,]*(?:\.\d+)?)\s*(?:sq\.?\s*ft|ft²|sqft|square\s*feet)\b', 'sqft'),
            (r'(\d[\d,]*(?:\.\d+)?)\s*(?:sq\.?\s*m|m²|m2|sqm|square\s*met(?:re|er)s?)\b', 'sqm'),
        ]
        for pat, unit in sqft_patterns:
            m = _re.search(pat, combined_text, _re.IGNORECASE)
            if m:
                val = float(m.group(1).replace(',', ''))
                if unit == 'sqft' and 100 <= val <= 20000:
                    sqft = int(val)
                    print(f"[Rightmove] Floor area from description regex: {sqft} sqft")
                    break
                elif unit == 'sqm' and 10 <= val <= 2000:
                    sqm = round(val, 1)
                    sqft = round(val * 10.764)
                    print(f"[Rightmove] Floor area from description regex: {sqm} sqm → {sqft} sqft")
                    break

    if sqm is None and sqft:
        sqm = round(sqft / 10.764, 1)
    sqm = round(float(sqm), 1) if sqm else None
    print(f"[Rightmove] Floor area final: sqft={sqft}, sqm={sqm}")

    # ── Postcode (from outcode + incode if not direct) ──────────────────────
    postcode = item.get('postcode') or item.get('propertyPostcode')
    if not postcode and item.get('outcode') and item.get('incode'):
        postcode = f"{item['outcode']} {item['incode']}"

    data = {
        # Core fields — maps both old and new actor output field names
        'address':        item.get('displayAddress') or item.get('address') or item.get('propertyAddress') or 'Address not available',
        'postcode':       postcode,
        'price':          _parse_price(item.get('price') or item.get('priceAmount')),
        'property_type':  item.get('propertyType') or item.get('type') or None,
        'bedrooms':       _parse_int(item.get('bedrooms') or item.get('beds')),
        'description':    item.get('description') or item.get('summary') or None,
        'sqm':            sqm,
        # Extended fields
        'sqft':           sqft,
        'bathrooms':      _parse_int(item.get('bathrooms') or item.get('baths')),
        'tenure_type':    tenure_type or None,
        'lease_years':    lease_years,
        'key_features':   features,
        'images':         image_urls,
        'floorplans':     floorplan_urls,
        'agent_name':     agent.get('name') or agent.get('agentName') or item.get('agentName') or item.get('agent') or None,
        'agent_phone':    agent.get('telephone') or agent.get('phone') or item.get('agentPhone') or None,
        'agent_address':  agent.get('address') or agent.get('branchAddress') or item.get('agentDisplayAddress') or None,
        'listing_url':    url,
        'source':         'rightmove',
        'council_tax_band': item.get('councilTaxBand') or None,
    }
    print(f"[Apify/Rightmove] Extracted: price={data['price']}, beds={data['bedrooms']}, "
          f"postcode={data['postcode']}, images={len(image_urls)}")
    return data


def scrape_onthemarket_with_apify(url: str) -> dict:
    """Scrape a single OnTheMarket listing using the Apify OnTheMarket actor.
    Returns a rich dict with all available property fields.
    """
    print(f"[Apify/OnTheMarket] Scraping {url}")
    items = _apify_run_actor(
        APIFY_ONTHEMARKET_ACTOR_ID,
        {'startUrls': [{'url': url}], 'limit': 1},
        timeout_secs=55,
    )
    if not items:
        return None

    item = items[0]

    # ── Images ───────────────────────────────────────────────────────────────
    images_raw = item.get('images') or item.get('propertyImages') or []
    if isinstance(images_raw, list):
        image_urls = [
            (img.get('srcUrl') or img.get('url') or img) if isinstance(img, dict) else str(img)
            for img in images_raw
        ]
        image_urls = [u for u in image_urls if isinstance(u, str) and u.startswith('http')]
    else:
        image_urls = []

    floorplan_raw = item.get('floorplans') or item.get('floorPlanImages') or []
    if isinstance(floorplan_raw, list):
        floorplan_urls = [
            (fp.get('srcUrl') or fp.get('url') or fp) if isinstance(fp, dict) else str(fp)
            for fp in floorplan_raw
        ]
        floorplan_urls = [u for u in floorplan_urls if isinstance(u, str) and u.startswith('http')]
    else:
        floorplan_urls = []

    # ── Agent ────────────────────────────────────────────────────────────────
    agent_raw = item.get('agent') or item.get('contactInfo') or {}
    if isinstance(agent_raw, str):
        agent = {'name': agent_raw}
    elif isinstance(agent_raw, dict):
        agent = agent_raw
    else:
        agent = {}

    # ── Key features ────────────────────────────────────────────────────────
    features_raw = item.get('keyFeatures') or item.get('features') or item.get('key_features') or []
    if isinstance(features_raw, str):
        features = [f.strip() for f in features_raw.split('\n') if f.strip()]
    elif isinstance(features_raw, list):
        features = [str(f) for f in features_raw if f]
    else:
        features = []

    # ── Tenure / lease ───────────────────────────────────────────────────────
    tenure_raw = item.get('tenure') or item.get('tenureType') or ''
    if isinstance(tenure_raw, dict):
        tenure_type = tenure_raw.get('tenureType') or tenure_raw.get('type') or ''
        lease_years = _parse_int(tenure_raw.get('yearsRemainingOnLease') or tenure_raw.get('leaseYearsRemaining'))
    else:
        tenure_type = str(tenure_raw)
        lease_years = None

    # ── Floor area ───────────────────────────────────────────────────────────
    sqft = _parse_int(
        item.get('floorAreaSqft')
        or item.get('sqft')
        or item.get('sizeSqFeetMax')
        or item.get('sizeSqFeetMin')
    )
    sqm = item.get('floorAreaSqm') or item.get('sqm')
    if sqm is None and sqft:
        sqm = round(sqft / 10.764, 1)
    sqm = round(float(sqm), 1) if sqm else None

    data = {
        # Core fields — handle both old and new actor output formats
        'address':        item.get('display_address') or item.get('address') or item.get('propertyAddress') or 'Address not available',
        'postcode':       item.get('postcode') or None,
        'price':          _parse_price(item.get('price') or item.get('priceAmount')),
        'property_type':  item.get('property_type') or item.get('propertyType') or item.get('type') or None,
        'bedrooms':       _parse_int(item.get('bedrooms') or item.get('beds')),
        'description':    item.get('description') or item.get('summary') or None,
        'sqm':            sqm,
        # Extended fields
        'sqft':           sqft,
        'bathrooms':      _parse_int(item.get('bathrooms') or item.get('baths')),
        'tenure_type':    tenure_type or None,
        'lease_years':    lease_years,
        'key_features':   features,
        'images':         image_urls,
        'floorplans':     floorplan_urls,
        'agent_name':     agent.get('name') or agent.get('agentName') or item.get('agentName') or item.get('agent_name') or None,
        'agent_phone':    agent.get('telephone') or agent.get('phone') or item.get('agentPhone') or item.get('agent_phone') or None,
        'agent_address':  agent.get('address') or agent.get('branchAddress') or item.get('agent_address') or None,
        'listing_url':    url,
        'source':         'onthemarket',
    }
    print(f"[Apify/OTM] Extracted: price={data['price']}, beds={data['bedrooms']}, "
          f"postcode={data['postcode']}, images={len(image_urls)}")
    return data


def scrape_zoopla_with_apify(url: str) -> dict:
    """Scrape a single Zoopla listing using the Apify Zoopla actor.
    Returns a rich dict with all available property fields.
    """
    print(f"[Apify/Zoopla] Scraping {url}")
    items = _apify_run_actor(
        APIFY_ZOOPLA_ACTOR_ID,
        {'startUrls': [{'url': url}], 'maxItems': 1},
        timeout_secs=60,
    )
    if not items:
        return None

    item = items[0]

    # ── Images ───────────────────────────────────────────────────────────────
    images_raw = item.get('images') or item.get('propertyImages') or item.get('photos') or []
    if isinstance(images_raw, list):
        image_urls = [
            (img.get('srcUrl') or img.get('url') or img.get('src') or img) if isinstance(img, dict) else str(img)
            for img in images_raw
        ]
        image_urls = [u for u in image_urls if isinstance(u, str) and u.startswith('http')]
    else:
        image_urls = []

    floorplan_raw = item.get('floorplans') or item.get('floorPlanImages') or item.get('floorPlan') or []
    if isinstance(floorplan_raw, list):
        floorplan_urls = [
            (fp.get('srcUrl') or fp.get('url') or fp.get('src') or fp) if isinstance(fp, dict) else str(fp)
            for fp in floorplan_raw
        ]
        floorplan_urls = [u for u in floorplan_urls if isinstance(u, str) and u.startswith('http')]
    elif isinstance(floorplan_raw, str) and floorplan_raw.startswith('http'):
        floorplan_urls = [floorplan_raw]
    else:
        floorplan_urls = []

    # ── Agent ────────────────────────────────────────────────────────────────
    agent_raw = item.get('agent') or item.get('contactInfo') or item.get('branchDetails') or {}
    if isinstance(agent_raw, str):
        agent = {'name': agent_raw}
    elif isinstance(agent_raw, dict):
        agent = agent_raw
    else:
        agent = {}

    # ── Key features ────────────────────────────────────────────────────────
    features_raw = item.get('keyFeatures') or item.get('features') or item.get('bulletPoints') or []
    if isinstance(features_raw, str):
        features = [f.strip() for f in features_raw.split('\n') if f.strip()]
    elif isinstance(features_raw, list):
        features = [str(f) for f in features_raw if f]
    else:
        features = []

    # ── Tenure / lease ───────────────────────────────────────────────────────
    tenure_raw = item.get('tenure') or item.get('tenureType') or ''
    if isinstance(tenure_raw, dict):
        tenure_type = tenure_raw.get('tenureType') or tenure_raw.get('type') or ''
        lease_years = _parse_int(tenure_raw.get('yearsRemainingOnLease') or tenure_raw.get('leaseYearsRemaining'))
    else:
        tenure_type = str(tenure_raw)
        lease_years = None

    # ── Floor area ───────────────────────────────────────────────────────────
    sqft = _parse_int(
        item.get('floorAreaSqft') or item.get('floorArea') or item.get('sizeSqFeetMax')
        or item.get('sizeSqFeetMin') or item.get('sqft')
    )
    sqm = item.get('floorAreaSqm') or item.get('sqm') or item.get('sizeMetric')
    if sqm is None and sqft:
        sqm = round(sqft / 10.764, 1)
    sqm = round(float(sqm), 1) if sqm else None

    # ── Address / postcode ───────────────────────────────────────────────────
    address = (item.get('displayAddress') or item.get('address') or
               item.get('title') or item.get('propertyAddress') or 'Address not available')
    postcode = item.get('postcode') or item.get('outcode') or None
    # Try to extract postcode from address if not provided
    if not postcode and address:
        import re as _re
        pc_match = _re.search(r'[A-Z]{1,2}\d[\dA-Z]?\s*\d[A-Z]{2}', address.upper())
        if pc_match:
            postcode = pc_match.group(0)

    data = {
        'address':        address,
        'postcode':       postcode,
        'price':          _parse_price(item.get('price') or item.get('priceAmount') or item.get('priceActual')),
        'property_type':  item.get('propertyType') or item.get('property_type') or item.get('type') or None,
        'bedrooms':       _parse_int(item.get('bedrooms') or item.get('beds') or item.get('numBedrooms')),
        'description':    item.get('description') or item.get('summary') or item.get('detailedDescription') or None,
        'sqm':            sqm,
        'sqft':           sqft,
        'bathrooms':      _parse_int(item.get('bathrooms') or item.get('baths') or item.get('numBathrooms')),
        'tenure_type':    tenure_type or None,
        'lease_years':    lease_years,
        'key_features':   features,
        'images':         image_urls,
        'floorplans':     floorplan_urls,
        'agent_name':     agent.get('name') or agent.get('agentName') or item.get('agentName') or item.get('branchName') or None,
        'agent_phone':    agent.get('telephone') or agent.get('phone') or item.get('agentPhone') or None,
        'agent_address':  agent.get('address') or agent.get('branchAddress') or None,
        'listing_url':    url,
        'source':         'zoopla',
    }
    print(f"[Apify/Zoopla] Extracted: price={data['price']}, beds={data['bedrooms']}, "
          f"postcode={data['postcode']}, images={len(image_urls)}")
    return data


def get_spareroom_search_url(postcode: str) -> str:
    """Build a SpareRoom search URL for a given postcode.
    SpareRoom renders local results via client-side JavaScript, making automated
    scraping unreliable. This returns a direct search link for manual lookup.
    """
    return (
        f'https://www.spareroom.co.uk/flatshare/?search_by=postcode'
        f'&search={postcode.replace(" ", "+")}'
        f'&miles_from_max=2&rooms_for=0&rooms_offered=1'
    )


def scrape_openrent_rooms(district: str, max_results: int = 15) -> list:
    """Scrape room listings from OpenRent for a given postcode district.

    OpenRent serves real, location-filtered room listings in server-rendered HTML,
    unlike SpareRoom which renders organic results via client-side JavaScript.
    Uses the isRoomOnly=true filter to get HMO-style room listings only.

    TODO: Add proxy rotation if blocking becomes an issue in future.

    Args:
        district: Postcode district e.g. "M14", "SK16", "LS6"
        max_results: Maximum number of room listings to return

    Returns:
        List of room listing dicts with title, rentPcm, roomType, etc.
    """
    import time
    import random
    from bs4 import BeautifulSoup

    # OpenRent migrated from .com to .co.uk (301 redirect)
    search_url = (
        f'https://www.openrent.co.uk/properties-to-rent/{district.lower()}'
        f'?term={district.upper()}'
        f'&prices_min=0&prices_max=2500'
        f'&bedrooms_min=0&bedrooms_max=0'
        f'&isRoomOnly=true'
    )
    print(f"[OpenRent] Fetching rooms for {district}: {search_url}")

    # Random delay 1-3s to avoid rate limiting
    time.sleep(1 + random.random() * 2)

    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
                       'AppleWebKit/537.36 (KHTML, like Gecko) '
                       'Chrome/120.0.0.0 Safari/537.36',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,'
                  'image/webp,*/*;q=0.8',
        'Accept-Language': 'en-GB,en;q=0.9',
        'Accept-Encoding': 'gzip, deflate, br',
        'Connection': 'keep-alive',
        'Upgrade-Insecure-Requests': '1',
        'Cache-Control': 'max-age=0',
        'Referer': 'https://www.openrent.com/',
    }

    try:
        resp = requests.get(search_url, headers=headers, timeout=15, allow_redirects=True)
        resp.raise_for_status()
    except Exception as e:
        print(f"[OpenRent] Fetch error: {e}")
        return []

    html = resp.text
    if resp.status_code == 403 or 'captcha' in html.lower()[:2000]:
        print(f"[OpenRent] Blocked (status={resp.status_code}), first 500 chars: {html[:500]}")
        return []

    soup = BeautifulSoup(html, 'html.parser')
    cards = soup.select('a.pli')

    if not cards:
        print(f"[OpenRent] No .pli cards found. HTML sample: {html[:2000]}")
        return []

    results = []
    for card in cards:
        text = card.get_text(' ', strip=True)

        # Only include room-in-a-shared listings (HMO relevant)
        is_room = 'room in a shared' in text.lower()
        if not is_room:
            continue

        # Monthly rent (handles "£580 per month" and "from £700 per month")
        price_match = re.search(r'(?:from\s+)?£([\d,]+)\s*per month', text, re.I)
        rent_pcm = int(price_match.group(1).replace(',', '')) if price_match else None

        # Title: prefer img alt text (clean), fallback to regex on card text
        img_el = card.select_one('img')
        alt_text = (img_el.get('alt', '') if img_el else '').strip()
        if alt_text and 'room in a shared' in alt_text.lower():
            title = alt_text
        else:
            title_match = re.search(
                r'(Room in a Shared (?:House|Flat|Property),\s*[^,]+(?:,\s*[A-Z]{1,2}\d{1,2}[A-Z]?)?)',
                text, re.I
            )
            title = title_match.group(1).strip() if title_match else 'Room to rent'

        # Distance from search centre
        dist_match = re.search(r'([\d.]+)\s*km', text)
        distance_km = float(dist_match.group(1)) if dist_match else None

        # Room type detection from title
        room_type = 'double'  # OpenRent defaults; refine if possible
        if 'single' in text.lower():
            room_type = 'single'
        elif 'en-suite' in text.lower() or 'ensuite' in text.lower():
            room_type = 'en-suite'
        elif 'studio' in text.lower():
            room_type = 'studio'

        # Bills included detection
        bills_text = text.lower()
        if 'bills inc' in bills_text or 'all bills' in bills_text:
            bills_included = True
        elif 'bills not' in bills_text or 'excl' in bills_text:
            bills_included = False
        else:
            bills_included = None  # Unknown

        # Listing URL
        href = card.get('href', '')
        listing_url = f"https://www.openrent.com{href}" if href.startswith('/') else href

        # Image URL
        img = card.select_one('img')
        image_url = ''
        if img:
            src = img.get('src', '') or img.get('data-src', '')
            if src and 'NoImage' not in src:
                image_url = f"https:{src}" if src.startswith('//') else src

        # Extract area/postcode from title
        area_match = re.search(r',\s*([A-Z]{1,2}\d{1,2}[A-Z]?)\s*$', title)
        area = area_match.group(1) if area_match else district.upper()

        results.append({
            'title': title[:120],
            'rentPcm': rent_pcm,
            'roomType': room_type,
            'billsIncluded': bills_included,
            'area': area,
            'distanceKm': distance_km,
            'listingUrl': listing_url,
            'imageUrl': image_url,
            'source': 'openrent',
        })

        if len(results) >= max_results:
            break

    print(f"[OpenRent] Found {len(results)} room listings for {district}")
    return results


def scrape_spareroom_with_apify(district: str, max_results: int = 12) -> list:
    """Scrape room listings from SpareRoom using the Apify SpareRoom actor.

    The actor expects startUrls — pre-built SpareRoom search URLs.
    This runs on Apify's infrastructure, bypassing IP blocks from Render.

    Args:
        district: Postcode district e.g. "M14", "LS6", "SK16"
        max_results: Maximum number of room listings to return

    Returns:
        List of room listing dicts with title, rentPcm, roomType, etc.
    """
    print(f"[SpareRoom/Apify] Searching rooms for district {district}, max={max_results}")

    # Build SpareRoom search URL — rooms offered, near this postcode district
    search_url = (
        f'https://www.spareroom.co.uk/flatshare/?search_by=postcode'
        f'&search={district}'
        f'&miles_from_max=2&rooms_for=0&rooms_offered=1&mode=list'
    )

    items = _apify_run_actor(
        APIFY_SPAREROOM_ACTOR_ID,
        {
            'startUrls': [{'url': search_url}],
            'maxItems': max_results,
        },
        timeout_secs=60,
    )

    if not items:
        print(f"[SpareRoom/Apify] No items returned for {district}")
        return []

    # Log the raw keys from the first item to help debug field mapping
    print(f"[SpareRoom/Apify] Raw item keys: {sorted(items[0].keys())}")
    print(f"[SpareRoom/Apify] First item sample: {json.dumps(items[0], default=str)[:800]}")

    results = []
    for item in items:
        # Normalise fields — SpareRoom actor may return varied shapes
        title = (
            item.get('title')
            or item.get('adTitle')
            or item.get('ad_title')
            or item.get('heading')
            or 'Room to rent'
        )

        # Extract rent — could be weekly or monthly
        rent_pcm = None
        rent_raw = (
            item.get('rent') or item.get('price') or item.get('rentPcm')
            or item.get('monthlyRent') or item.get('monthly_rent')
            or item.get('price_per_month')
        )
        rent_pw = item.get('rentPw') or item.get('weeklyRent') or item.get('price_per_week')

        if rent_raw:
            try:
                val = int(re.sub(r'[^\d]', '', str(rent_raw).split('.')[0]))
                # If the actor labels it as weekly, convert; otherwise assume monthly
                per = str(item.get('rentPer', item.get('rent_per', item.get('price_period', 'month')))).lower()
                if 'week' in per or ('pw' in str(rent_raw).lower()):
                    rent_pcm = round(val * 52 / 12)
                elif val > 0:
                    rent_pcm = val
            except Exception:
                pass

        if not rent_pcm and rent_pw:
            try:
                val = int(re.sub(r'[^\d]', '', str(rent_pw).split('.')[0]))
                rent_pcm = round(val * 52 / 12)
            except Exception:
                pass

        # Room type
        room_type = 'double'
        type_text = str(item.get('roomType', item.get('type', item.get('room_type', '')))).lower()
        if 'single' in type_text:
            room_type = 'single'
        elif 'en-suite' in type_text or 'ensuite' in type_text:
            room_type = 'en-suite'
        elif 'studio' in type_text:
            room_type = 'studio'

        # Bills
        bills_val = item.get('bills', item.get('billsIncluded', item.get('bills_included', '')))
        bills_text = str(bills_val).lower()
        if 'inc' in bills_text or 'yes' in bills_text or bills_text == 'true':
            bills_included = True
        elif 'exc' in bills_text or 'no' in bills_text or bills_text == 'false':
            bills_included = False
        else:
            bills_included = None

        # URL & image
        listing_url = (
            item.get('url') or item.get('listingUrl') or item.get('link')
            or item.get('listing_url') or item.get('detailUrl') or ''
        )
        if listing_url and not listing_url.startswith('http'):
            listing_url = f'https://www.spareroom.co.uk{listing_url}'

        image_url = (
            item.get('image') or item.get('imageUrl') or item.get('mainImage')
            or item.get('image_url') or item.get('photo') or ''
        )

        # Area
        area = (
            item.get('area') or item.get('location') or item.get('postcode')
            or item.get('where') or item.get('neighbourhood') or district.upper()
        )
        if isinstance(area, dict):
            area = area.get('name', area.get('postcode', district.upper()))

        results.append({
            'title': str(title)[:120],
            'rentPcm': rent_pcm,
            'roomType': room_type,
            'billsIncluded': bills_included,
            'area': str(area)[:60],
            'distanceKm': None,
            'listingUrl': listing_url,
            'imageUrl': image_url,
            'source': 'spareroom',
        })

        if len(results) >= max_results:
            break

    print(f"[SpareRoom/Apify] Parsed {len(results)} rooms for {district}")
    return results


def scrape_with_firecrawl(url: str) -> dict:
    """Scrape property using Firecrawl API (firecrawl.dev).
    Returns clean markdown — same format as Jina but with better JS rendering.
    Free tier: 500 pages/month. Set FIRECRAWL_API_KEY env var.
    """
    if not FIRECRAWL_API_KEY:
        print("[Firecrawl] No API key configured, skipping")
        return None

    try:
        headers = {
            'Authorization': f'Bearer {FIRECRAWL_API_KEY}',
            'Content-Type': 'application/json',
        }
        payload = {
            'url': url,
            'formats': ['markdown'],
            'onlyMainContent': True,
            'timeout': 20000,
        }
        response = requests.post(
            'https://api.firecrawl.dev/v1/scrape',
            headers=headers,
            json=payload,
            timeout=25,
        )
        if response.status_code != 200:
            print(f"[Firecrawl] Error: status {response.status_code}")
            return None

        body = response.json()
        if not body.get('success'):
            print("[Firecrawl] API returned success=false")
            return None

        text = body.get('data', {}).get('markdown', '')
        if not text or len(text) < 200:
            print("[Firecrawl] Empty or very short response")
            return None

        return _parse_property_markdown(text, source='Firecrawl')

    except Exception as e:
        print(f"[Firecrawl] Exception: {e}")
        return None

def scrape_with_scrapingbee(url: str) -> dict:
    """Scrape property using ScrapingBee API with JS rendering and premium UK proxies.
    Used as a fallback when Jina and direct scraping fail (e.g. Rightmove/Zoopla block).
    Requires SCRAPINGBEE_API_KEY env var.
    """
    if not SCRAPINGBEE_API_KEY:
        print("[ScrapingBee] No API key configured, skipping")
        return None

    try:
        params = {
            'api_key': SCRAPINGBEE_API_KEY,
            'url': url,
            'render_js': 'true',
            'premium_proxy': 'true',
            'country_code': 'gb',
            'wait': '2000',
        }
        response = requests.get(
            'https://app.scrapingbee.com/api/v1/',
            params=params,
            timeout=55,
        )

        if response.status_code != 200:
            print(f"[ScrapingBee] Error: status {response.status_code}")
            return None

        html = response.text
        if not html or len(html) < 500:
            print("[ScrapingBee] Empty or very short response")
            return None

        # Use the existing PropertyExtractor to parse the raw HTML
        from scrapling_extractor import PropertyExtractor
        extractor = PropertyExtractor()
        # Bypass the fetch() method — we already have the HTML
        text = re.sub(r'<[^>]+>', ' ', html)
        text = re.sub(r'\s+', ' ', text)

        data = {
            'address': None,
            'postcode': None,
            'price': None,
            'property_type': None,
            'bedrooms': None,
            'description': None,
            'sqm': None,
        }

        # Price
        price_match = re.search(r'£([\d,]+)', html)
        if price_match:
            try:
                val = int(price_match.group(1).replace(',', ''))
                if val > 10000:
                    data['price'] = val
            except Exception:
                pass

        # Postcode
        data['postcode'] = extractor._extract_postcode(html, text, url)

        # Bedrooms
        bed_match = re.search(r'(\d+)\s*bed(?:room)?s?', text, re.IGNORECASE)
        if bed_match:
            val = int(bed_match.group(1))
            if 1 <= val <= 20:
                data['bedrooms'] = val

        # Property type
        for ptype in ['semi-detached', 'detached', 'terraced', 'flat', 'bungalow', 'apartment']:
            if re.search(r'\b' + ptype + r'\b', text, re.IGNORECASE):
                data['property_type'] = 'Semi-Detached' if 'semi' in ptype.lower() else ptype.title()
                break

        # Floor area
        sqm_patterns = [
            (r'(\d+(?:\.\d+)?)\s*(?:sq\.?\s*m|m²|m2|sqm)\b', False),
            (r'(\d+(?:\.\d+)?)\s*(?:sq\.?\s*ft|ft²|sqft)\b', True),
        ]
        for pat, is_sqft in sqm_patterns:
            m = re.search(pat, text, re.IGNORECASE)
            if m:
                val = float(m.group(1))
                if is_sqft:
                    val = val / 10.764
                if 10 <= val <= 2000:
                    data['sqm'] = round(val, 1)
                    break

        # Address from page title
        title_match = re.search(r'<title>(.*?)</title>', html, re.IGNORECASE)
        if title_match:
            title = title_match.group(1)
            title = re.sub(r'\s*[-|]\s*(Rightmove|Zoopla|OnTheMarket|Property|For Sale).*',
                           '', title, flags=re.IGNORECASE).strip()
            if title and len(title) > 5:
                if data['postcode'] and data['postcode'] not in title:
                    title = f"{title}, {data['postcode']}"
                data['address'] = title

        if not data['address']:
            data['address'] = "Address not available"

        print(f"[ScrapingBee] Extracted: price={data['price']}, beds={data['bedrooms']}, "
              f"postcode={data['postcode']}, address={str(data['address'])[:60]}")
        return data

    except Exception as e:
        print(f"[ScrapingBee] Exception: {e}")
        return None


def validate_postcode_str(postcode):
    """Quick validation of UK postcode format"""
    if not postcode:
        return False
    pattern = r'^[A-Z]{1,2}\d[A-Z\d]?\s?\d[A-Z]{2}$'
    return bool(re.match(pattern, postcode.upper().strip()))


def resolve_postcode_from_address(address: str) -> str | None:
    """Query Ideal Postcodes Address Search API with a scraped address string.

    Submits the address to Royal Mail PAF and returns the postcode of the
    closest-matching result.  Returns None if the key is unset, the request
    fails, or no results are returned.
    """
    if not IDEAL_POSTCODES_API_KEY or not address:
        return None
    try:
        resp = requests.get(
            'https://api.ideal-postcodes.co.uk/v1/addresses',
            params={'api_key': IDEAL_POSTCODES_API_KEY, 'q': address},
            timeout=5,
        )
        body = resp.json()
        results = body.get('result', {}).get('hits', [])
        if results:
            postcode = results[0].get('postcode', '')
            if postcode:
                print(f"[IdealPostcodes] Resolved '{address[:60]}' → {postcode}")
                return postcode.upper().strip()
    except Exception as e:
        print(f"[IdealPostcodes] Error resolving postcode: {e}")
    return None


def get_floor_area_from_epc(address: str, postcode: str) -> float | None:
    """Look up a property's total floor area (sqm) from the UK EPC Open Data API.

    Registration at https://epc.opendatacommunities.org is required.
    Set EPC_API_EMAIL and EPC_API_KEY environment variables.
    Returns None if the API is unconfigured, the property is not found, or the
    request fails.
    """
    if not EPC_API_EMAIL or not EPC_API_KEY:
        return None
    try:
        import base64
        credentials = base64.b64encode(f"{EPC_API_EMAIL}:{EPC_API_KEY}".encode()).decode()
        params = {'size': 1}
        if postcode:
            params['postcode'] = postcode.replace(' ', '').upper()
        if address:
            # Strip the postcode from the address string so we don't double-up
            addr_clean = re.sub(r'[A-Z]{1,2}[0-9][A-Z0-9]?\s?[0-9][A-Z]{2}', '', address, flags=re.IGNORECASE).strip().strip(',')
            if addr_clean:
                params['address'] = addr_clean[:100]
        resp = requests.get(
            'https://epc.opendatacommunities.org/api/v1/domestic/search',
            headers={
                'Authorization': f'Basic {credentials}',
                'Accept': 'application/json',
            },
            params=params,
            timeout=8,
        )
        if resp.status_code != 200:
            print(f"[EPC] API error: {resp.status_code}")
            return None
        body = resp.json()
        columns = body.get('column-names', [])
        rows    = body.get('rows', [])
        if not rows:
            print(f"[EPC] No records found for {address}, {postcode}")
            return None
        try:
            idx = columns.index('total-floor-area')
            val = rows[0][idx]
            if val not in (None, '', 'N/A'):
                area = float(val)
                if 10 <= area <= 2000:
                    print(f"[EPC] Floor area: {area} sqm for {postcode}")
                    return area
        except (ValueError, IndexError):
            pass
    except Exception as e:
        print(f"[EPC] Error: {e}")
    return None


# Security: Input validation functions
def validate_postcode(postcode):
    """Validate UK postcode format"""
    pattern = r'^[A-Z]{1,2}[0-9][A-Z0-9]?\s?[0-9][A-Z]{2}$'
    return re.match(pattern, postcode.upper().strip()) is not None

def sanitize_input(value, max_length=500):
    """Sanitize user input to prevent XSS"""
    if not isinstance(value, str):
        return str(value)[:max_length]
    # Escape HTML entities
    sanitized = escape(value.strip())
    # Truncate to max length
    return sanitized[:max_length]

def validate_numeric(value, min_val=0, max_val=100000000):
    """Validate numeric inputs"""
    try:
        num = float(value)
        return min_val <= num <= max_val
    except (ValueError, TypeError):
        return False

def is_safe_external_url(url, max_len=2000):
    """SSRF guard for endpoints that fetch user-supplied URLs server-side.

    Allows only plain http(s) URLs on default ports whose host resolves
    exclusively to public addresses — blocks loopback/private/link-local
    ranges (cloud metadata, internal services). DNS-rebinding after this
    check is still theoretically possible; scrapers should not be granted
    network access beyond what they need.
    """
    import socket
    import ipaddress
    from urllib.parse import urlparse

    if not url or len(url) > max_len:
        return False
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    if parsed.scheme not in ('http', 'https'):
        return False
    if not parsed.hostname or parsed.username or parsed.password:
        return False
    if parsed.port not in (None, 80, 443):
        return False
    try:
        infos = socket.getaddrinfo(parsed.hostname, None)
    except (socket.gaierror, UnicodeError):
        return False
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            return False
        if (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_reserved or ip.is_multicast or ip.is_unspecified):
            return False
    return True

app = Flask(__name__, template_folder='templates')

# Render/Railway terminate TLS at a single proxy hop — trust one X-Forwarded-*
# entry so request.remote_addr (rate-limit key, admin log IP) is the real
# client, not the proxy. Without this every visitor shares one limiter bucket.
from werkzeug.middleware.proxy_fix import ProxyFix
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

# Security: Generate secret key from environment or random
app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY') or secrets.token_hex(32)
if not os.environ.get('SECRET_KEY'):
    # Random fallback is secure but rotates on every restart/worker, which
    # invalidates admin sessions — set SECRET_KEY in the environment.
    app.logger.warning(
        'SECRET_KEY env var not set — using a random per-process key; '
        'admin sessions will not survive restarts or multiple workers.')

# Security: Session configuration
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
app.config['SESSION_COOKIE_SECURE'] = os.environ.get('FLASK_ENV') == 'production'
app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(minutes=30)

# ── Admin Authentication Configuration ─────────────────────────────────────
ADMIN_USERNAME = os.environ.get('ADMIN_USERNAME', 'admin')
_admin_raw_password = os.environ.get('ADMIN_PASSWORD', '')
ADMIN_PASSWORD_HASH = generate_password_hash(_admin_raw_password) if _admin_raw_password else None
ADMIN_SESSION_TIMEOUT_MINUTES = int(os.environ.get('ADMIN_SESSION_TIMEOUT', '30'))

# ── Analytics & Error Tracking (in-memory, thread-safe) ────────────────────
_analytics_lock = threading.Lock()
_analytics = {
    'total_visits': 0,
    'page_counts': defaultdict(int),
    'api_counts': defaultdict(int),
    'daily_visits': defaultdict(int),
    'hourly_visits': defaultdict(int),
    'error_log': [],       # last 100 errors
    'recent_requests': [], # last 50 requests
    'start_time': datetime.utcnow().isoformat(),
}

def _record_visit(path, method, status_code=200, is_error=False, error_detail=None):
    """Thread-safe visit/analytics recorder."""
    now = datetime.utcnow()
    date_str = now.strftime('%Y-%m-%d')
    hour_str = now.strftime('%Y-%m-%d %H:00')
    user_agent = request.headers.get('User-Agent', '')[:200]
    ip = get_remote_address()

    entry = {
        'ts': now.isoformat(),
        'path': path,
        'method': method,
        'status': status_code,
        'ip': ip,
        'ua': user_agent,
    }

    with _analytics_lock:
        _analytics['total_visits'] += 1
        _analytics['daily_visits'][date_str] += 1
        _analytics['hourly_visits'][hour_str] += 1

        if (path.startswith('/api/') or path.startswith('/v1/')
                or path in ('/analyze', '/ai-analyze', '/extract-url',
                            '/epc-lookup', '/download-pdf')):
            _analytics['api_counts'][path] += 1
        else:
            _analytics['page_counts'][path] += 1

        _analytics['recent_requests'].append(entry)
        if len(_analytics['recent_requests']) > 50:
            _analytics['recent_requests'] = _analytics['recent_requests'][-50:]

        if is_error:
            err_entry = {**entry, 'error': error_detail or 'Unknown error'}
            _analytics['error_log'].append(err_entry)
            if len(_analytics['error_log']) > 100:
                _analytics['error_log'] = _analytics['error_log'][-100:]


def admin_required(f):
    """Decorator: require active admin session with inactivity timeout."""
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get('admin_logged_in'):
            return redirect(url_for('admin_login'))
        last_activity = session.get('admin_last_activity')
        if last_activity:
            last_dt = datetime.fromisoformat(last_activity)
            if datetime.utcnow() - last_dt > timedelta(minutes=ADMIN_SESSION_TIMEOUT_MINUTES):
                session.clear()
                return redirect(url_for('admin_login') + '?timeout=1')
        session['admin_last_activity'] = datetime.utcnow().isoformat()
        return f(*args, **kwargs)
    return decorated


@app.before_request
def track_analytics():
    """Record every incoming request for analytics (skip static/admin)."""
    path = request.path
    if path.startswith('/admin') or path.startswith('/static'):
        return
    _record_visit(path, request.method)

# Security: Configure CORS properly (restrict in production)
_allowed_origins = [
    "https://metusaproperty.co.uk",
    "https://analyzer.metusaproperty.co.uk",
    # dealcheck-uk / Metalyzi frontend
    "https://metalyzi.co.uk",
    "https://www.metalyzi.co.uk",
    "https://dealcheck-uk.vercel.app",
]
# Allow additional origins via env var (comma-separated) - use for Vercel preview URLs
_extra_origins = os.environ.get('CORS_ALLOWED_ORIGINS', '')
if _extra_origins:
    _allowed_origins.extend([o.strip() for o in _extra_origins.split(',') if o.strip()])
CORS(app, resources={
    r"/analyze":                         {"origins": _allowed_origins},
    r"/ai-analyze":                      {"origins": _allowed_origins},
    r"/extract-url":                     {"origins": _allowed_origins},
    r"/epc-lookup":                      {"origins": _allowed_origins},
    r"/download-pdf":                    {"origins": _allowed_origins},
    r"/api/*":                           {"origins": _allowed_origins},
    r"/v1/*": {
        "origins": _allowed_origins,
        "allow_headers": [
            "Content-Type",
            "Authorization",
            "Idempotency-Key",
            "X-User-Id",
            "X-Cron-Secret",
            "X-Org-Id",
            "X-Mtd-Org-Id",
            "X-Mtd-User-Id",
            "X-Mtd-User-Email",
        ],
        "expose_headers": ["Idempotency-Key"],
        "methods": ["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    },
})

# Ltd Co Calculator (landlord MVP) — pure calc, pinned rate pack.
from ltd_co.flask_api import ltd_co_api_bp, ltd_co_bp

app.register_blueprint(ltd_co_bp)
app.register_blueprint(ltd_co_api_bp)

# Security: Rate limiting to prevent abuse
# Use Redis-backed limits when available so they survive restarts and are
# shared across workers; in-memory only as a local-dev fallback.
_limiter_storage = (os.environ.get('RATELIMIT_STORAGE_URI')
                    or os.environ.get('REDIS_URL')
                    or 'memory://')
limiter = Limiter(
    app=app,
    key_func=get_remote_address,
    default_limits=["200 per day", "50 per hour"],
    storage_uri=_limiter_storage,
)

# Compliance Cockpit MVP (/v1/compliance/*) — catalogue, status engine,
# reminder stubs, evidence upload. Kept as a package so app.py stays the
# analysis monolith rather than growing another few hundred lines here.
try:
    from compliance.blueprint import register_compliance
    register_compliance(app, limiter=limiter)
except Exception as _compliance_exc:
    print(f"[WARN] compliance blueprint not registered: {_compliance_exc}")

# Metalyzi MTD Pack v1 (/v1/mtd/*) — records, CSV import, quarter packs.
# No HMRC submit. Optional so the deal analyser still boots without mtd/.
try:
    from mtd.blueprint import configure_mtd, mtd_bp
    configure_mtd(app)
    app.register_blueprint(mtd_bp)
except Exception as _mtd_exc:  # pragma: no cover - keep deal analyser booting
    print(f"[WARN] MTD Pack v1 not loaded: {_mtd_exc}")

# Security: Add hardening headers to every response
@app.after_request
def set_security_headers(response):
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['X-Frame-Options'] = 'DENY'
    response.headers['Referrer-Policy'] = 'strict-origin-when-cross-origin'
    return response

# ── Apify (actor-based scraping for Rightmove, OnTheMarket, SpareRoom) ───────
APIFY_API_TOKEN = os.environ.get('APIFY_API_TOKEN', '')

# Verified actor IDs from Apify Store (2026-03-30)
APIFY_RIGHTMOVE_ACTOR_ID    = 'dhrumil/rightmove-scraper'
APIFY_ONTHEMARKET_ACTOR_ID  = 'fatihtahta/onthemarket-scraper'
APIFY_SPAREROOM_ACTOR_ID    = 'memo23/spareroom-scraper'
APIFY_ZOOPLA_ACTOR_ID       = 'getdataforme/zoopla-actor'  # $15/mo (cheapest with individual URL support)
APIFY_AIRBNB_ACTOR_ID       = 'tri_angle/airbnb-scraper'

# Rental comparables actor — automation-lab/rightmove-scraper
# Chosen over dhrumil/rightmove-scraper for rental comps because it accepts
# searchLocation (raw postcode), channel ("RENT"), minBedrooms, maxBedrooms,
# radius as direct input fields — no need to resolve Rightmove location IDs.
# Actively maintained (last updated 2026-03-29), returns price, address,
# propertySubType, bedrooms, bathrooms, images, agent info, and listing URL.
APIFY_RIGHTMOVE_RENTAL_ACTOR_ID = 'automation-lab/rightmove-scraper'

# ── Firecrawl API (URL-to-markdown, runs in parallel with Apify) ─────────────
FIRECRAWL_API_KEY = os.environ.get('FIRECRAWL_API_KEY', '')

# ── ScrapingBee (legacy, no longer used) ─────────────────────────────────────
SCRAPINGBEE_API_KEY = os.environ.get('SCRAPINGBEE_API_KEY', '')

# ── Ideal Postcodes (address → postcode lookup) ─────────────────────────────
IDEAL_POSTCODES_API_KEY = os.environ.get('IDEAL_POSTCODES_API_KEY', '')

# ── EPC Open Data API (floor area lookup) ────────────────────────────────────
EPC_API_EMAIL = os.environ.get('EPC_API_EMAIL', '')
EPC_API_KEY   = os.environ.get('EPC_API_KEY', '')

# ── Supabase (optional) ────────────────────────────────────────────────────
_SUPABASE_URL = os.environ.get('SUPABASE_URL', '').rstrip('/')
_SUPABASE_KEY = os.environ.get('SUPABASE_SERVICE_KEY', '') or os.environ.get('SUPABASE_ANON_KEY', '')

def _sb_headers():
    return {
        'apikey': _SUPABASE_KEY,
        'Authorization': f'Bearer {_SUPABASE_KEY}',
        'Content-Type': 'application/json',
    }

def supabase_upsert_subscription(row: dict):
    """Write/update a subscription row in Supabase. Silently ignores errors if not configured."""
    if not _SUPABASE_URL or not _SUPABASE_KEY:
        return
    try:
        requests.post(
            f'{_SUPABASE_URL}/rest/v1/subscriptions',
            json=row,
            headers={**_sb_headers(), 'Prefer': 'resolution=merge-duplicates,return=minimal'},
            timeout=6,
        )
    except Exception as e:
        app.logger.warning(f'[Supabase] upsert failed: {e}')

def check_subscription(email: str) -> bool:
    """Return True if email has an active subscription. Open-access when Supabase not configured."""
    if not _SUPABASE_URL or not _SUPABASE_KEY:
        return True
    if not email:
        return False
    try:
        resp = requests.get(
            f'{_SUPABASE_URL}/rest/v1/subscriptions',
            params={'email': f'eq.{email}', 'status': f'eq.active', 'select': 'id'},
            headers=_sb_headers(),
            timeout=5,
        )
        return resp.status_code == 200 and len(resp.json()) > 0
    except Exception as e:
        app.logger.warning(f'[Supabase] subscription check failed: {e}')
        return True  # Fail open — don't block users on infra error

# ── Stripe HMAC verification ───────────────────────────────────────────────
def verify_stripe_signature(raw_body: bytes, signature_header: str, secret: str) -> bool:
    """
    Verify Stripe webhook signature.
    Header format: t=TIMESTAMP,v1=HMAC_SHA256_HEX,...
    Signed string:  {timestamp}.{raw_body}
    """
    if not signature_header or not secret:
        return False
    try:
        parts: dict[str, list] = {}
        for item in signature_header.split(','):
            key, _, value = item.partition('=')
            parts.setdefault(key.strip(), []).append(value.strip())
        ts         = parts.get('t', [''])[0]
        signatures = parts.get('v1', [])
        if not ts or not signatures:
            return False
        signed   = f'{ts}.{raw_body.decode("utf-8")}'
        expected = hmac.new(secret.encode(), signed.encode(), hashlib.sha256).hexdigest()
        return any(hmac.compare_digest(expected, sig) for sig in signatures)
    except Exception:
        return False

# PDF Generation Configuration
PDF_CONFIG = {
    'page-size': 'A4',
    'margin-top': '0.5in',
    'margin-right': '0.5in',
    'margin-bottom': '0.5in',
    'margin-left': '0.5in',
    'encoding': 'UTF-8',
    'enable-local-file-access': None
}

def calculate_stamp_duty(price, second_property=True, first_time_buyer=False):
    """
    Calculate UK Stamp Duty Land Tax (SDLT) for England & NI.
    Rates effective from 1 April 2025 (mirrors lib/calculations.ts in dealcheck-uk).

    Three buyer categories:
    1. First-time buyer: 0% to £300k, 5% on £300k-£500k; relief lost above £500k
       (falls back to standard residential bands above £500k — NO surcharge)
    2. Standard buyer (primary residence, no surcharge): 0/2/5/10/12%
    3. Additional property (investment/second home): standard + 5% surcharge

    Apr-2025 changes from previous code:
    - FTB relief reverted from the temporary £425k/£625k (Sep 2022 – Mar 2025)
      back to the permanent £300k/£500k thresholds when the temporary cut
      expired 31 March 2025.
    - Standard residential 0% threshold reverted from £250k to £125k, and
      the £125k–£250k @ 2% band was reinstated.
    - Additional-property surcharge was already 5% (correct for Apr 2025).
    """
    if price < 40000:
        return 0
    if first_time_buyer:
        # First-time buyer relief (England/NI, Apr-2025+)
        # 0% up to £300,000
        # 5% on £300,001 to £500,000
        # Above £500,000: relief does not apply — fall through to standard rates (NO surcharge)
        if price <= 300000:
            return 0
        elif price <= 500000:
            return (price - 300000) * 0.05
        # else: FTB relief lost above £500k — fall through to standard residential
    if first_time_buyer or not second_property:
        # Standard residential rates (primary residence, no surcharge)
        # Also used for FTB above £625k (relief lost).
        # 0% to £125k, 2% to £250k, 5% to £925k, 10% to £1.5m, 12% above.
        if price <= 125000:
            return 0
        elif price <= 250000:
            return (price - 125000) * 0.02
        elif price <= 925000:
            return 2500 + ((price - 250000) * 0.05)
        elif price <= 1500000:
            return 36250 + ((price - 925000) * 0.10)
        else:
            return 93750 + ((price - 1500000) * 0.12)
    # Additional property / investment rates (standard + 5% surcharge)
    # £0-£125k:    0% + 5% =  5%
    # £125k-£250k: 2% + 5% =  7%
    # £250k-£925k: 5% + 5% = 10%
    # £925k-£1.5m: 10% + 5% = 15%
    # Above £1.5m: 12% + 5% = 17%
    if price <= 125000:
        return price * 0.05
    elif price <= 250000:
        return (125000 * 0.05) + ((price - 125000) * 0.07)
    elif price <= 925000:
        return (125000 * 0.05) + (125000 * 0.07) + ((price - 250000) * 0.10)
    elif price <= 1500000:
        return (125000 * 0.05) + (125000 * 0.07) + (675000 * 0.10) + ((price - 925000) * 0.15)
    else:
        return (125000 * 0.05) + (125000 * 0.07) + (675000 * 0.10) + (575000 * 0.15) + ((price - 1500000) * 0.17)

def calculate_deal_score(deal_type, gross_yield, net_yield, monthly_cashflow, cash_on_cash, risk_level, brr_metrics=None, flip_metrics=None):
    """
    Calculate AI-powered deal score (0-100)
    Based on multiple factors weighted by deal type
    
    Scoring rubric:
    90-100: Excellent deal (exceeds all benchmarks)
    75-89:  Good deal (meets most benchmarks)
    60-74:  Decent deal (acceptable but not great)
    40-59:  Mediocre deal (borderline)
    20-39:  Poor deal (below benchmarks)
    0-19:   Bad deal (avoid)
    """
    score = 0
    
    # Yield scoring (30 points max) - Most important metric
    if deal_type == 'HMO':
        if gross_yield >= 12:
            score += 30
        elif gross_yield >= 10:
            score += 24
        elif gross_yield >= 8:
            score += 18
        elif gross_yield >= 6:
            score += 10
        elif gross_yield >= 4:
            score += 5
        else:
            score -= 10
    else:
        # BTL scoring - higher threshold
        if gross_yield >= 8:
            score += 30
        elif gross_yield >= 7:
            score += 24
        elif gross_yield >= 6:
            score += 18
        elif gross_yield >= 5:
            score += 10
        elif gross_yield >= 4:
            score += 5
        else:
            score -= 10
    
    # Cashflow scoring (25 points max)
    if monthly_cashflow >= 400:
        score += 25
    elif monthly_cashflow >= 300:
        score += 20
    elif monthly_cashflow >= 200:
        score += 15
    elif monthly_cashflow >= 100:
        score += 8
    elif monthly_cashflow >= 0:
        score += 2
    else:
        score -= 15
    
    # Cash-on-cash scoring (25 points max)
    if cash_on_cash >= 12:
        score += 25
    elif cash_on_cash >= 10:
        score += 20
    elif cash_on_cash >= 8:
        score += 15
    elif cash_on_cash >= 6:
        score += 10
    elif cash_on_cash >= 4:
        score += 5
    else:
        score -= 10
    
    # Strategy-specific scoring (15 points max) - Net yield/ROI
    if deal_type == 'BRR' and brr_metrics:
        brr_roi = brr_metrics.get('brr_roi', 0)
        if brr_roi >= 30:
            score += 15
        elif brr_roi >= 25:
            score += 12
        elif brr_roi >= 20:
            score += 8
        elif brr_roi >= 15:
            score += 4
    elif deal_type == 'FLIP' and flip_metrics:
        flip_roi = flip_metrics.get('flip_roi', 0)
        if flip_roi >= 25:
            score += 15
        elif flip_roi >= 20:
            score += 12
        elif flip_roi >= 15:
            score += 8
        elif flip_roi >= 10:
            score += 4
    else:
        # BTL/HMO - Net yield (after all expenses)
        if net_yield >= 5:
            score += 15
        elif net_yield >= 4:
            score += 10
        elif net_yield >= 3:
            score += 5
        elif net_yield >= 2:
            score += 2
        else:
            score -= 5
    
    # Risk adjustment (5 points max)
    if risk_level == 'LOW':
        score += 5
    elif risk_level == 'MEDIUM':
        score += 0
    else:
        score -= 10
    
    # Ensure score is within 0-100
    return max(0, min(100, score))

def generate_5_year_projection(*, value0, annual_income, rent_linked_costs, other_costs,
                               loan, annual_rate, term_years, mortgage_type,
                               monthly_payment, rent_growth_pct, cost_growth_pct,
                               capital_growth_pct, capital_invested, fixed_balance=None):
    """
    5-year projection from the request's own loan, rate, mortgage type, term
    and growth rates (projection.py, same formulas as dealcheck-uk P1-07).

    Returns the legacy keys (annual_rent, annual_net, cumulative_cashflow,
    property_value, equity, total_return) plus loan_balance, annual_mortgage,
    annual_costs and equity_net.
    """
    rows = project_years(
        value0=value0, annual_income=annual_income,
        rent_linked_costs=rent_linked_costs, other_costs=other_costs,
        loan=loan, annual_rate=annual_rate, term_years=term_years,
        mortgage_type=mortgage_type, monthly_payment=monthly_payment,
        fixed_balance=fixed_balance,
        rent_growth_pct=rent_growth_pct, cost_growth_pct=cost_growth_pct,
        capital_growth_pct=capital_growth_pct, capital_invested=capital_invested,
    )
    return [{
        'year': r['year'],
        'annual_rent': r['annualRent'],
        'annual_net': r['annualCashFlow'],
        'cumulative_cashflow': r['cumulativeCashFlow'],
        'property_value': r['propertyValue'],
        'equity': r['equity'],
        'total_return': r['totalReturn'],
        'loan_balance': r['loanBalance'],
        'annual_mortgage': r['annualMortgage'],
        'annual_costs': r['annualCosts'],
        'equity_net': r['equityNet'],
    } for r in rows]


def _float_or(value, default):
    try:
        if value is None or value == '':
            return float(default)
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def get_score_label(score):
    """Get label for deal score based on new rubric"""
    if score >= 90:
        return "Excellent"
    elif score >= 75:
        return "Good"
    elif score >= 60:
        return "Decent"
    elif score >= 40:
        return "Mediocre"
    elif score >= 20:
        return "Poor"
    else:
        return "Bad Deal"


def get_strategy_recommendations(deal_type, gross_yield, cash_on_cash, monthly_cashflow, postcode, article_4_area=False):
    """
    Get strategy recommendations based on deal metrics and area
    
    Returns dict with suitability scores and recommendations
    """
    recommendations = {
        'BTL': {'suitable': True, 'score': 0, 'note': ''},
        'HMO': {'suitable': False, 'score': 0, 'note': ''},
        'BRR': {'suitable': False, 'score': 0, 'note': ''},
        'FLIP': {'suitable': False, 'score': 0, 'note': ''},
        'SOCIAL_HOUSING': {'suitable': False, 'score': 0, 'note': ''}
    }
    
    # Base BTL score
    if gross_yield >= 6 and monthly_cashflow >= 200:
        recommendations['BTL']['score'] = 80
        recommendations['BTL']['note'] = 'Strong buy-to-let candidate'
    elif gross_yield >= 5 and monthly_cashflow >= 100:
        recommendations['BTL']['score'] = 60
        recommendations['BTL']['note'] = 'Acceptable BTL with decent cashflow'
    else:
        recommendations['BTL']['score'] = 40
        recommendations['BTL']['note'] = 'Marginal BTL - consider better areas'
    
    # HMO suitability
    if not article_4_area:
        if gross_yield >= 10 and monthly_cashflow >= 300:
            recommendations['HMO']['suitable'] = True
            recommendations['HMO']['score'] = 85
            recommendations['HMO']['note'] = 'Excellent HMO potential - high yield area'
        elif gross_yield >= 8:
            recommendations['HMO']['suitable'] = True
            recommendations['HMO']['score'] = 70
            recommendations['HMO']['note'] = 'Good for HMO - consider room layout'
        elif gross_yield >= 6:
            recommendations['HMO']['suitable'] = True
            recommendations['HMO']['score'] = 55
            recommendations['HMO']['note'] = 'Possible HMO - check local demand'
        else:
            recommendations['HMO']['note'] = 'Not suitable for HMO - yields too low'
    else:
        recommendations['HMO']['note'] = '⚠️ ARTICLE 4: HMO requires planning permission'
    
    # BRR suitability
    if cash_on_cash >= 8 and gross_yield >= 5:
        recommendations['BRR']['suitable'] = True
        recommendations['BRR']['score'] = 75
        recommendations['BRR']['note'] = 'Good BRR candidate - recycle capital potential'
    elif cash_on_cash >= 5:
        recommendations['BRR']['suitable'] = True
        recommendations['BRR']['score'] = 60
        recommendations['BRR']['note'] = 'Possible BRR with value-add opportunity'
    else:
        recommendations['BRR']['note'] = 'Poor BRR - low cash-on-cash return'
    
    # Flip suitability
    if cash_on_cash >= 15 and gross_yield < 6:
        recommendations['FLIP']['suitable'] = True
        recommendations['FLIP']['score'] = 70
        recommendations['FLIP']['note'] = 'Consider flip if below market value'
    else:
        recommendations['FLIP']['note'] = 'Not ideal for flipping - rental is better'
    
    # Social Housing (C3-C3b conversion)
    if article_4_area:
        recommendations['SOCIAL_HOUSING']['suitable'] = True
        recommendations['SOCIAL_HOUSING']['score'] = 65
        recommendations['SOCIAL_HOUSING']['note'] = 'Article 4 area - consider C3 to C3b (social housing) conversion'
    
    return recommendations


def check_article_4(postcode, use_ai=True):
    """
    Check if area is under Article 4 direction for HMO conversions (C3→C4).

    Uses Claude AI as the primary source to research Article 4 status for any postcode.
    Falls back to the built-in UK-wide database when AI is unavailable.
    use_ai=False skips the AI step (the licensing checker must not present an
    LLM answer as index data).
    Returns dict with article_4 status and details.
    """
    postcode_clean = postcode.strip().upper()
    area_code = postcode_clean.split()[0] if ' ' in postcode_clean else postcode_clean

    # ------------------------------------------------------------------ #
    # AI-powered Article 4 research (primary source)                      #
    # Claude researches current planning policy for the given postcode.   #
    # ------------------------------------------------------------------ #
    api_key = os.environ.get('ANTHROPIC_API_KEY', '').strip() if use_ai else ''
    if api_key:
        try:
            prompt = (
                f'You are a UK property and planning expert. Determine the Article 4 Direction status '
                f'for HMO (House in Multiple Occupation C3\u2192C4) conversions at UK postcode: {postcode_clean}\n\n'
                'Article 4 Directions remove permitted development rights and require full planning permission '
                'for C3\u2192C4 HMO conversions. Many UK councils have introduced these, especially in '
                'high-density rental or student areas.\n\n'
                'Based on your knowledge of UK local authority planning policy, return ONLY valid JSON:\n'
                '{\n'
                '  "is_article_4": true or false,\n'
                '  "known": true if you are reasonably confident, false if uncertain,\n'
                '  "council": "Full official council name",\n'
                '  "note": "Brief factual note about Article 4 status for this postcode area",\n'
                '  "advice": "One sentence of planning advice for an investor considering HMO here"\n'
                '}'
            )
            result = ai_gateway.complete(
                messages=[{'role': 'user', 'content': prompt}],
                max_tokens=300,
            )
            raw = result['content'].strip()
            if raw.startswith('```'):
                raw = re.sub(r'^```[a-z]*\n?', '', raw)
                raw = re.sub(r'\n?```$', '', raw)
            ai_data = json.loads(raw)
            return {
                'is_article_4': bool(ai_data.get('is_article_4', False)),
                'known': bool(ai_data.get('known', True)),
                'council': ai_data.get('council', 'Local Council'),
                'note': ai_data.get('note', ''),
                'area_code': area_code,
                'advice': ai_data.get('advice', ''),
                'source': 'ai'
            }
        except Exception as e:
            app.logger.error(f'[AI] Article 4 check error for {postcode}: {e}')

    # ------------------------------------------------------------------ #
    # Fallback: UK-WIDE Article 4 Direction Database                      #
    # Sources: Council planning portals, gov.uk planning records          #
    # Last updated: 2025. Always verify with local council for changes.   #
    # ------------------------------------------------------------------ #
    article_4_areas = {

        # ── GREATER MANCHESTER ──────────────────────────────────────────
        'M1':  {'active': True,  'council': 'Manchester City Council',  'note': 'City centre - Article 4 HMO restrictions in force'},
        'M2':  {'active': True,  'council': 'Manchester City Council',  'note': 'City centre - Article 4 HMO restrictions in force'},
        'M3':  {'active': True,  'council': 'Manchester City Council',  'note': 'Castlefield/Deansgate - Article 4 in force'},
        'M4':  {'active': True,  'council': 'Manchester City Council',  'note': 'Northern Quarter - Article 4 in force'},
        'M5':  {'active': True,  'council': 'Salford City Council',     'note': 'Ordsall/Salford - Article 4 in force'},
        'M6':  {'active': True,  'council': 'Salford City Council',     'note': 'Salford central - Article 4 in force'},
        'M7':  {'active': False, 'council': 'Salford City Council',     'note': 'No Article 4 currently'},
        'M13': {'active': True,  'council': 'Manchester City Council',  'note': 'Chorlton-on-Medlock/Victoria Park - Article 4 in force'},
        'M14': {'active': True,  'council': 'Manchester City Council',  'note': 'Fallowfield/Moss Side/Rusholme - Article 4 in force'},
        'M15': {'active': True,  'council': 'Manchester City Council',  'note': 'Hulme/Moss Side - Article 4 in force'},
        'M16': {'active': False, 'council': 'Trafford Council',         'note': 'Whalley Range/Firswood - No Article 4'},
        'M19': {'active': True,  'council': 'Manchester City Council',  'note': 'Levenshulme/Burnage - Article 4 in force'},
        'M20': {'active': True,  'council': 'Manchester City Council',  'note': 'Didsbury/Withington - Article 4 in force'},
        'M21': {'active': True,  'council': 'Manchester City Council',  'note': 'Chorlton-cum-Hardy - Article 4 in force'},
        'M24': {'active': False, 'council': 'Rochdale Council',         'note': 'Middleton - No Article 4 currently'},
        'M25': {'active': False, 'council': 'Bury Council',             'note': 'Prestwich - No Article 4 currently'},
        'M26': {'active': False, 'council': 'Bury Council',             'note': 'No Article 4 currently'},
        'M32': {'active': False, 'council': 'Trafford Council',         'note': 'No Article 4 currently'},
        'M33': {'active': False, 'council': 'Trafford Council',         'note': 'Sale - No Article 4 currently'},
        'M35': {'active': False, 'council': 'Oldham Council',           'note': 'No Article 4 currently'},
        'M43': {'active': False, 'council': 'Tameside Council',         'note': 'No Article 4 currently'},
        'M45': {'active': False, 'council': 'Bury Council',             'note': 'Whitefield - No Article 4 currently'},
        'SK1': {'active': False, 'council': 'Stockport Council',        'note': 'No Article 4 currently'},
        'SK2': {'active': False, 'council': 'Stockport Council',        'note': 'No Article 4 currently'},
        'SK3': {'active': False, 'council': 'Stockport Council',        'note': 'No Article 4 currently'},
        'SK4': {'active': False, 'council': 'Stockport Council',        'note': 'No Article 4 currently'},
        'SK5': {'active': False, 'council': 'Stockport Council',        'note': 'No Article 4 currently'},
        'SK6': {'active': False, 'council': 'Stockport Council',        'note': 'No Article 4 currently'},
        'SK7': {'active': False, 'council': 'Stockport Council',        'note': 'No Article 4 currently'},
        'SK8': {'active': True,  'council': 'Stockport Council',        'note': 'Cheadle/Gatley - selective licensing and Article 4 areas'},

        # ── NOTTINGHAM (extensive city-wide Article 4) ──────────────────
        'NG1': {'active': True,  'council': 'Nottingham City Council',  'note': 'City Centre - Article 4 in force across most of the city'},
        'NG2': {'active': True,  'council': 'Nottingham City Council',  'note': 'West Bridgford/Meadows - Article 4 in force'},
        'NG3': {'active': True,  'council': 'Nottingham City Council',  'note': 'Sneinton/St Ann\'s - Article 4 in force'},
        'NG5': {'active': True,  'council': 'Nottingham City Council',  'note': 'Sherwood/Carrington - Article 4 in force'},
        'NG6': {'active': True,  'council': 'Nottingham City Council',  'note': 'Basford/Bulwell - Article 4 in force'},
        'NG7': {'active': True,  'council': 'Nottingham City Council',  'note': 'Lenton/Dunkirk/Radford - Article 4 HMO restrictions (student area)'},
        'NG8': {'active': True,  'council': 'Nottingham City Council',  'note': 'Wollaton/Bilborough - Article 4 in force'},
        'NG9': {'active': True,  'council': 'Broxtowe Borough Council', 'note': 'Beeston - Article 4 in force (student area)'},
        'NG10': {'active': True, 'council': 'Erewash Borough Council',  'note': 'Long Eaton - Article 4 in force'},
        'NG11': {'active': True, 'council': 'Nottingham City Council',  'note': 'Clifton/Ruddington - Article 4 in force'},

        # ── OXFORD (extensive city-wide Article 4) ──────────────────────
        'OX1': {'active': True,  'council': 'Oxford City Council',      'note': 'City Centre/Cowley Road - Article 4 HMO restrictions across most of Oxford'},
        'OX2': {'active': True,  'council': 'Oxford City Council',      'note': 'Headington/Wolvercote - Article 4 in force'},
        'OX3': {'active': True,  'council': 'Oxford City Council',      'note': 'Marston/Barton - Article 4 in force'},
        'OX4': {'active': True,  'council': 'Oxford City Council',      'note': 'Littlemore/Blackbird Leys - Article 4 in force'},

        # ── LEEDS ────────────────────────────────────────────────────────
        'LS2': {'active': True,  'council': 'Leeds City Council',       'note': 'Burley/Hyde Park - Article 4 HMO restrictions (student area)'},
        'LS3': {'active': True,  'council': 'Leeds City Council',       'note': 'Burley/Hyde Park - Article 4 HMO restrictions (student area)'},
        'LS4': {'active': True,  'council': 'Leeds City Council',       'note': 'Kirkstall/Burley - Article 4 in force'},
        'LS5': {'active': True,  'council': 'Leeds City Council',       'note': 'Kirkstall - Article 4 in force'},
        'LS6': {'active': True,  'council': 'Leeds City Council',       'note': 'Headingley/Hyde Park - Article 4 HMO restrictions (student area)'},
        'LS7': {'active': True,  'council': 'Leeds City Council',       'note': 'Chapel Allerton/Scott Hall - Article 4 in force'},
        'LS8': {'active': False, 'council': 'Leeds City Council',       'note': 'Roundhay/Harehills - No Article 4 currently'},

        # ── SHEFFIELD ────────────────────────────────────────────────────
        'S1':  {'active': True,  'council': 'Sheffield City Council',   'note': 'City Centre - Article 4 HMO restrictions in force'},
        'S2':  {'active': True,  'council': 'Sheffield City Council',   'note': 'Heeley/Manor - Article 4 in force'},
        'S3':  {'active': True,  'council': 'Sheffield City Council',   'note': 'Burngreave/Walkley - Article 4 in force'},
        'S10': {'active': True,  'council': 'Sheffield City Council',   'note': 'Broomhill/Crookes - Article 4 HMO restrictions (student area)'},
        'S11': {'active': True,  'council': 'Sheffield City Council',   'note': 'Ecclesall/Nether Edge - Article 4 in force'},

        # ── BRISTOL ──────────────────────────────────────────────────────
        'BS1': {'active': True,  'council': 'Bristol City Council',     'note': 'City Centre/Clifton - Article 4 HMO restrictions in force'},
        'BS2': {'active': True,  'council': 'Bristol City Council',     'note': 'St Pauls/Easton - Article 4 in force'},
        'BS3': {'active': True,  'council': 'Bristol City Council',     'note': 'Bedminster/Southville - Article 4 in force'},
        'BS5': {'active': True,  'council': 'Bristol City Council',     'note': 'Easton/St George - Article 4 in force'},
        'BS6': {'active': True,  'council': 'Bristol City Council',     'note': 'Redland/Cotham - Article 4 HMO restrictions'},
        'BS7': {'active': True,  'council': 'Bristol City Council',     'note': 'Horfield/Bishopston - Article 4 in force'},
        'BS8': {'active': True,  'council': 'Bristol City Council',     'note': 'Clifton/Hotwells - Article 4 HMO restrictions'},

        # ── BIRMINGHAM ───────────────────────────────────────────────────
        'B5':  {'active': True,  'council': 'Birmingham City Council',  'note': 'Digbeth/Highgate - Article 4 HMO restrictions'},
        'B11': {'active': True,  'council': 'Birmingham City Council',  'note': 'Sparkhill/Tyseley - Article 4 in force'},
        'B12': {'active': True,  'council': 'Birmingham City Council',  'note': 'Balsall Heath/Sparkbrook - Article 4 in force'},
        'B15': {'active': True,  'council': 'Birmingham City Council',  'note': 'Edgbaston - Article 4 HMO restrictions (student/professional area)'},
        'B16': {'active': True,  'council': 'Birmingham City Council',  'note': 'Ladywood/Edgbaston - Article 4 in force'},
        'B17': {'active': True,  'council': 'Birmingham City Council',  'note': 'Harborne - Article 4 in force'},
        'B29': {'active': True,  'council': 'Birmingham City Council',  'note': 'Selly Oak/Bournbrook - Article 4 HMO restrictions (heavy student area)'},
        'B30': {'active': True,  'council': 'Birmingham City Council',  'note': 'Bournville/Stirchley - Article 4 in force'},

        # ── SOUTHAMPTON ──────────────────────────────────────────────────
        'SO14': {'active': True, 'council': 'Southampton City Council', 'note': 'City Centre/St Mary\'s - Article 4 HMO restrictions'},
        'SO15': {'active': True, 'council': 'Southampton City Council', 'note': 'Freemantle/Shirley - Article 4 in force'},
        'SO16': {'active': True, 'council': 'Southampton City Council', 'note': 'Bassett/Rownhams - Article 4 in force'},
        'SO17': {'active': True, 'council': 'Southampton City Council', 'note': 'Portswood/Highfield - Article 4 HMO restrictions (university area)'},

        # ── PORTSMOUTH ───────────────────────────────────────────────────
        'PO1': {'active': True,  'council': 'Portsmouth City Council',  'note': 'City Centre/Portsea - Article 4 HMO restrictions in force'},
        'PO2': {'active': True,  'council': 'Portsmouth City Council',  'note': 'Cosham/Hilsea - Article 4 in force'},
        'PO3': {'active': True,  'council': 'Portsmouth City Council',  'note': 'Copnor/Buckland - Article 4 in force'},
        'PO4': {'active': True,  'council': 'Portsmouth City Council',  'note': 'Southsea/Eastney - Article 4 HMO restrictions'},
        'PO5': {'active': True,  'council': 'Portsmouth City Council',  'note': 'Southsea - Article 4 in force'},
        'PO6': {'active': True,  'council': 'Portsmouth City Council',  'note': 'Cosham - Article 4 in force'},

        # ── LIVERPOOL ────────────────────────────────────────────────────
        'L1':  {'active': True,  'council': 'Liverpool City Council',   'note': 'City Centre - Article 4 HMO restrictions'},
        'L6':  {'active': True,  'council': 'Liverpool City Council',   'note': 'Everton/Kensington - Article 4 in force'},
        'L7':  {'active': True,  'council': 'Liverpool City Council',   'note': 'Edge Hill/Fairfield - Article 4 HMO restrictions'},
        'L8':  {'active': True,  'council': 'Liverpool City Council',   'note': 'Dingle/Toxteth - Article 4 in force'},
        'L15': {'active': True,  'council': 'Liverpool City Council',   'note': 'Wavertree/Picton - Article 4 HMO restrictions'},
        'L17': {'active': True,  'council': 'Liverpool City Council',   'note': 'Aigburth/Garston - Article 4 in force'},
        'L18': {'active': False, 'council': 'Liverpool City Council',   'note': 'Allerton/Mossley Hill - No Article 4 currently'},

        # ── NEWCASTLE UPON TYNE ──────────────────────────────────────────
        'NE1': {'active': True,  'council': 'Newcastle City Council',   'note': 'City Centre - Article 4 HMO restrictions in force'},
        'NE2': {'active': True,  'council': 'Newcastle City Council',   'note': 'Jesmond - Article 4 HMO restrictions (professional/student area)'},
        'NE4': {'active': True,  'council': 'Newcastle City Council',   'note': 'Fenham/Benwell - Article 4 in force'},
        'NE6': {'active': True,  'council': 'Newcastle City Council',   'note': 'Walker/Byker - Article 4 in force'},

        # ── BRIGHTON & HOVE ──────────────────────────────────────────────
        'BN1': {'active': True,  'council': 'Brighton & Hove City Council', 'note': 'City Centre/Kemptown - Article 4 HMO restrictions in force'},
        'BN2': {'active': True,  'council': 'Brighton & Hove City Council', 'note': 'Brighton/Rottingdean - Article 4 in force'},
        'BN3': {'active': True,  'council': 'Brighton & Hove City Council', 'note': 'Hove - Article 4 in force'},

        # ── COVENTRY ─────────────────────────────────────────────────────
        'CV1': {'active': True,  'council': 'Coventry City Council',    'note': 'City Centre - Article 4 HMO restrictions in force'},
        'CV2': {'active': True,  'council': 'Coventry City Council',    'note': 'Stoke/Wyken - Article 4 in force'},
        'CV5': {'active': True,  'council': 'Coventry City Council',    'note': 'Earlsdon/Canley - Article 4 in force (student area)'},
        'CV6': {'active': True,  'council': 'Coventry City Council',    'note': 'Radford/Holbrooks - Article 4 in force'},

        # ── LEICESTER ────────────────────────────────────────────────────
        'LE1': {'active': True,  'council': 'Leicester City Council',   'note': 'City Centre - Article 4 HMO restrictions in force'},
        'LE2': {'active': True,  'council': 'Leicester City Council',   'note': 'Aylestone/Knighton - Article 4 in force'},
        'LE3': {'active': True,  'council': 'Leicester City Council',   'note': 'Braunstone/Western Park - Article 4 in force'},
        'LE4': {'active': True,  'council': 'Leicester City Council',   'note': 'Belgrave/Beaumont Leys - Article 4 in force'},
        'LE5': {'active': True,  'council': 'Leicester City Council',   'note': 'Evington/Humberstone - Article 4 in force'},

        # ── CAMBRIDGE ────────────────────────────────────────────────────
        'CB1': {'active': True,  'council': 'Cambridge City Council',   'note': 'City Centre/Mill Road - Article 4 HMO restrictions in force'},
        'CB2': {'active': True,  'council': 'Cambridge City Council',   'note': 'Central Cambridge - Article 4 in force'},
        'CB3': {'active': True,  'council': 'Cambridge City Council',   'note': 'Newnham/Grantchester - Article 4 in force'},
        'CB4': {'active': True,  'council': 'Cambridge City Council',   'note': 'Chesterton/King\'s Hedges - Article 4 in force'},

        # ── YORK ─────────────────────────────────────────────────────────
        'YO1':  {'active': True, 'council': 'City of York Council',     'note': 'City Centre - Article 4 HMO restrictions in force'},
        'YO10': {'active': True, 'council': 'City of York Council',     'note': 'Fishergate/Fulford - Article 4 in force (student area)'},
        'YO24': {'active': True, 'council': 'City of York Council',     'note': 'Acomb/Dringhouses - Article 4 in force'},
        'YO30': {'active': True, 'council': 'City of York Council',     'note': 'Skelton/Rawcliffe - Article 4 in force'},
        'YO31': {'active': True, 'council': 'City of York Council',     'note': 'Heworth/Huntington - Article 4 in force'},

        # ── DERBY ────────────────────────────────────────────────────────
        'DE1':  {'active': True, 'council': 'Derby City Council',       'note': 'City Centre - Article 4 HMO restrictions in force'},
        'DE21': {'active': True, 'council': 'Derby City Council',       'note': 'Chaddesden/Oakwood - Article 4 in force'},
        'DE22': {'active': True, 'council': 'Derby City Council',       'note': 'Allestree/Darley Abbey - Article 4 in force'},
        'DE23': {'active': True, 'council': 'Derby City Council',       'note': 'Normanton/Sunny Hill - Article 4 in force'},

        # ── WOLVERHAMPTON ────────────────────────────────────────────────
        'WV1': {'active': True,  'council': 'City of Wolverhampton',    'note': 'City Centre - Article 4 HMO restrictions in force'},
        'WV2': {'active': True,  'council': 'City of Wolverhampton',    'note': 'Parkfields/Heath Town - Article 4 in force'},
        'WV3': {'active': True,  'council': 'City of Wolverhampton',    'note': 'Tettenhall/Newbridge - Article 4 in force'},

        # ── HULL ─────────────────────────────────────────────────────────
        'HU1': {'active': True,  'council': 'Kingston upon Hull Council', 'note': 'City Centre - Article 4 HMO restrictions in force'},
        'HU3': {'active': True,  'council': 'Kingston upon Hull Council', 'note': 'Hessle Road/Anlaby - Article 4 in force'},
        'HU5': {'active': True,  'council': 'Kingston upon Hull Council', 'note': 'Newland/Beverley Road - Article 4 in force (student area)'},

        # ── EXETER ───────────────────────────────────────────────────────
        'EX1': {'active': True,  'council': 'Exeter City Council',      'note': 'City Centre - Article 4 HMO restrictions in force'},
        'EX2': {'active': True,  'council': 'Exeter City Council',      'note': 'Heavitree/St Thomas - Article 4 in force'},
        'EX4': {'active': True,  'council': 'Exeter City Council',      'note': 'Pennsylvania/St David\'s - Article 4 in force (student area)'},

        # ── PLYMOUTH ─────────────────────────────────────────────────────
        'PL1': {'active': True,  'council': 'Plymouth City Council',    'note': 'City Centre/Stonehouse - Article 4 HMO restrictions in force'},
        'PL4': {'active': True,  'council': 'Plymouth City Council',    'note': 'Lipson/Prince Rock - Article 4 in force'},

        # ── BOURNEMOUTH ──────────────────────────────────────────────────
        'BH1': {'active': True,  'council': 'Bournemouth, Christchurch & Poole Council', 'note': 'Town Centre - Article 4 HMO restrictions in force'},
        'BH5': {'active': True,  'council': 'Bournemouth, Christchurch & Poole Council', 'note': 'Boscombe - Article 4 in force'},
        'BH8': {'active': True,  'council': 'Bournemouth, Christchurch & Poole Council', 'note': 'Charminster - Article 4 in force'},

        # ── READING ──────────────────────────────────────────────────────
        'RG1': {'active': True,  'council': 'Reading Borough Council',  'note': 'Town Centre - Article 4 HMO restrictions in force'},
        'RG2': {'active': True,  'council': 'Reading Borough Council',  'note': 'Whitley/Coley - Article 4 in force'},

        # ── LUTON ────────────────────────────────────────────────────────
        'LU1': {'active': True,  'council': 'Luton Borough Council',    'note': 'Town Centre - Article 4 HMO restrictions in force'},
        'LU2': {'active': True,  'council': 'Luton Borough Council',    'note': 'Bury Park/Leagrave - Article 4 in force'},
        'LU3': {'active': True,  'council': 'Luton Borough Council',    'note': 'Limbury/Sundon Park - Article 4 in force'},

        # ── SLOUGH ───────────────────────────────────────────────────────
        'SL1': {'active': True,  'council': 'Slough Borough Council',   'note': 'Town Centre - Article 4 HMO restrictions in force'},
        'SL2': {'active': True,  'council': 'Slough Borough Council',   'note': 'Farnham Royal/Slough - Article 4 in force'},

        # ── PETERBOROUGH ─────────────────────────────────────────────────
        'PE1': {'active': True,  'council': 'Peterborough City Council', 'note': 'City Centre - Article 4 HMO restrictions in force'},
        'PE2': {'active': True,  'council': 'Peterborough City Council', 'note': 'Dogsthorpe/Werrington - Article 4 in force'},

        # ── NORWICH ──────────────────────────────────────────────────────
        'NR1': {'active': True,  'council': 'Norwich City Council',     'note': 'City Centre - Article 4 HMO restrictions in force'},
        'NR2': {'active': True,  'council': 'Norwich City Council',     'note': 'Golden Triangle/Eaton - Article 4 in force'},
        'NR3': {'active': True,  'council': 'Norwich City Council',     'note': 'Dereham Road/Hellesdon - Article 4 in force'},

        # ── IPSWICH ──────────────────────────────────────────────────────
        'IP1': {'active': True,  'council': 'Ipswich Borough Council',  'note': 'Town Centre - Article 4 HMO restrictions in force'},
        'IP2': {'active': True,  'council': 'Ipswich Borough Council',  'note': 'Chantry/Belstead - Article 4 in force'},
        'IP4': {'active': True,  'council': 'Ipswich Borough Council',  'note': 'Rushmere/Whitton - Article 4 in force'},

        # ── SUNDERLAND ───────────────────────────────────────────────────
        'SR1': {'active': True,  'council': 'Sunderland City Council',  'note': 'City Centre - Article 4 HMO restrictions in force'},
        'SR2': {'active': True,  'council': 'Sunderland City Council',  'note': 'Hendon/Thornhill - Article 4 in force'},
        'SR4': {'active': True,  'council': 'Sunderland City Council',  'note': 'Millfield/Pallion - Article 4 in force'},

        # ── MIDDLESBROUGH ────────────────────────────────────────────────
        'TS1': {'active': True,  'council': 'Middlesbrough Council',    'note': 'Town Centre - Article 4 HMO restrictions in force'},
        'TS5': {'active': True,  'council': 'Middlesbrough Council',    'note': 'Acklam/Linthorpe - Article 4 in force'},

        # ── CHELTENHAM ───────────────────────────────────────────────────
        'GL50': {'active': True, 'council': 'Cheltenham Borough Council', 'note': 'Town Centre/Montpellier - Article 4 HMO restrictions in force'},
        'GL51': {'active': True, 'council': 'Cheltenham Borough Council', 'note': 'Hesters Way/Up Hatherley - Article 4 in force'},
        'GL52': {'active': True, 'council': 'Cheltenham Borough Council', 'note': 'Prestbury/Pittville - Article 4 in force'},

        # ── GLOUCESTER ───────────────────────────────────────────────────
        'GL1': {'active': True,  'council': 'Gloucester City Council',  'note': 'City Centre - Article 4 HMO restrictions in force'},
        'GL2': {'active': True,  'council': 'Gloucester City Council',  'note': 'Gloucester/Quedgeley - Article 4 in force'},

        # ── STOKE-ON-TRENT ───────────────────────────────────────────────
        'ST1': {'active': True,  'council': 'Stoke-on-Trent City Council', 'note': 'Hanley/Stoke Centre - Article 4 HMO restrictions in force'},
        'ST4': {'active': True,  'council': 'Stoke-on-Trent City Council', 'note': 'Stoke/Fenton - Article 4 in force'},

        # ── BEDFORD ──────────────────────────────────────────────────────
        'MK40': {'active': True, 'council': 'Bedford Borough Council',  'note': 'Bedford Town Centre - Article 4 HMO restrictions in force'},
        'MK41': {'active': True, 'council': 'Bedford Borough Council',  'note': 'Clapham/Goldington - Article 4 in force'},
        'MK42': {'active': True, 'council': 'Bedford Borough Council',  'note': 'Kempston - Article 4 in force'},

        # ── NORTHAMPTON ──────────────────────────────────────────────────
        'NN1': {'active': True,  'council': 'West Northamptonshire Council', 'note': 'Town Centre - Article 4 HMO restrictions in force'},
        'NN4': {'active': True,  'council': 'West Northamptonshire Council', 'note': 'Wootton/Hardingstone - Article 4 in force'},

        # ── WALES (Article 4 applies in Wales too) ───────────────────────
        'CF10': {'active': True, 'council': 'Cardiff Council',          'note': 'Cardiff City Centre - Article 4 HMO restrictions in force'},
        'CF24': {'active': True, 'council': 'Cardiff Council',          'note': 'Roath/Splott - Article 4 HMO restrictions (student area)'},
        'CF14': {'active': True, 'council': 'Cardiff Council',          'note': 'Whitchurch/Heath - Article 4 in force'},
        'SA1': {'active': True,  'council': 'Swansea Council',          'note': 'City Centre/SA1 Marina - Article 4 HMO restrictions in force'},
        'SA2': {'active': True,  'council': 'Swansea Council',          'note': 'Sketty/Uplands - Article 4 in force (student area)'},

        # ── LONDON – BARNET ──────────────────────────────────────────────
        'N2':  {'active': True,  'council': 'London Borough of Barnet', 'note': 'East Finchley - Article 4 HMO restrictions in force'},
        'N3':  {'active': True,  'council': 'London Borough of Barnet', 'note': 'Finchley Central - Article 4 in force'},
        'N12': {'active': True,  'council': 'London Borough of Barnet', 'note': 'North Finchley - Article 4 in force'},
        'NW4': {'active': True,  'council': 'London Borough of Barnet', 'note': 'Brent Cross/Hendon - Article 4 in force'},
        'NW7': {'active': True,  'council': 'London Borough of Barnet', 'note': 'Mill Hill - Article 4 in force'},

        # ── LONDON – BRENT ───────────────────────────────────────────────
        'HA0': {'active': True,  'council': 'London Borough of Brent',  'note': 'Wembley - Article 4 HMO restrictions in force'},
        'HA9': {'active': True,  'council': 'London Borough of Brent',  'note': 'Wembley Central - Article 4 in force'},
        'NW2': {'active': True,  'council': 'London Borough of Brent',  'note': 'Cricklewood - Article 4 in force'},
        'NW10': {'active': True, 'council': 'London Borough of Brent',  'note': 'Harlesden/Willesden - Article 4 HMO restrictions'},

        # ── LONDON – CAMDEN ──────────────────────────────────────────────
        'NW1': {'active': True,  'council': 'London Borough of Camden', 'note': 'Camden Town/Primrose Hill - Article 4 HMO restrictions'},
        'NW3': {'active': True,  'council': 'London Borough of Camden', 'note': 'Hampstead/Swiss Cottage - Article 4 in force'},
        'NW5': {'active': True,  'council': 'London Borough of Camden', 'note': 'Kentish Town/Gospel Oak - Article 4 in force'},
        'NW6': {'active': True,  'council': 'London Borough of Camden', 'note': 'West Hampstead/Kilburn - Article 4 in force'},

        # ── LONDON – EALING ──────────────────────────────────────────────
        'W3':  {'active': True,  'council': 'London Borough of Ealing', 'note': 'Acton - Article 4 HMO restrictions in force'},
        'W5':  {'active': True,  'council': 'London Borough of Ealing', 'note': 'Ealing - Article 4 in force'},
        'W7':  {'active': True,  'council': 'London Borough of Ealing', 'note': 'Hanwell - Article 4 in force'},
        'W13': {'active': True,  'council': 'London Borough of Ealing', 'note': 'West Ealing - Article 4 in force'},

        # ── LONDON – HACKNEY ─────────────────────────────────────────────
        'E2':  {'active': True,  'council': 'London Borough of Hackney','note': 'Bethnal Green/Hackney - Article 4 HMO restrictions'},
        'E5':  {'active': True,  'council': 'London Borough of Hackney','note': 'Clapton - Article 4 in force'},
        'E8':  {'active': True,  'council': 'London Borough of Hackney','note': 'Hackney/London Fields - Article 4 in force'},
        'E9':  {'active': True,  'council': 'London Borough of Hackney','note': 'Hackney Wick/Homerton - Article 4 in force'},
        'N16': {'active': True,  'council': 'London Borough of Hackney','note': 'Stoke Newington - Article 4 in force'},

        # ── LONDON – HARINGEY ────────────────────────────────────────────
        'N4':  {'active': True,  'council': 'London Borough of Haringey', 'note': 'Finsbury Park/Manor House - Article 4 HMO restrictions'},
        'N8':  {'active': True,  'council': 'London Borough of Haringey', 'note': 'Crouch End/Hornsey - Article 4 in force'},
        'N15': {'active': True,  'council': 'London Borough of Haringey', 'note': 'Seven Sisters/South Tottenham - Article 4 in force'},
        'N17': {'active': True,  'council': 'London Borough of Haringey', 'note': 'Tottenham - Article 4 in force'},
        'N22': {'active': True,  'council': 'London Borough of Haringey', 'note': 'Wood Green - Article 4 in force'},

        # ── LONDON – ISLINGTON ───────────────────────────────────────────
        'EC1': {'active': True,  'council': 'London Borough of Islington', 'note': 'Clerkenwell/Barbican - Article 4 HMO restrictions'},
        'N1':  {'active': True,  'council': 'London Borough of Islington', 'note': 'Islington/Angel - Article 4 HMO restrictions'},
        'N7':  {'active': True,  'council': 'London Borough of Islington', 'note': 'Holloway - Article 4 in force'},
        'N19': {'active': True,  'council': 'London Borough of Islington', 'note': 'Upper Holloway - Article 4 in force'},

        # ── LONDON – LAMBETH ─────────────────────────────────────────────
        'SE11': {'active': True, 'council': 'London Borough of Lambeth', 'note': 'Kennington/Vauxhall - Article 4 HMO restrictions'},
        'SE24': {'active': True, 'council': 'London Borough of Lambeth', 'note': 'Herne Hill/Tulse Hill - Article 4 in force'},
        'SW2': {'active': True,  'council': 'London Borough of Lambeth', 'note': 'Brixton Hill/Streatham Hill - Article 4 in force'},
        'SW4': {'active': True,  'council': 'London Borough of Lambeth', 'note': 'Clapham - Article 4 HMO restrictions'},
        'SW9': {'active': True,  'council': 'London Borough of Lambeth', 'note': 'Stockwell/Brixton - Article 4 in force'},

        # ── LONDON – LEWISHAM ────────────────────────────────────────────
        'SE4':  {'active': True, 'council': 'London Borough of Lewisham', 'note': 'Brockley/Crofton Park - Article 4 in force'},
        'SE6':  {'active': True, 'council': 'London Borough of Lewisham', 'note': 'Catford/Bellingham - Article 4 in force'},
        'SE8':  {'active': True, 'council': 'London Borough of Lewisham', 'note': 'Deptford - Article 4 in force'},
        'SE12': {'active': True, 'council': 'London Borough of Lewisham', 'note': 'Lee/Grove Park - Article 4 in force'},
        'SE13': {'active': True, 'council': 'London Borough of Lewisham', 'note': 'Lewisham/Hither Green - Article 4 in force'},
        'SE23': {'active': True, 'council': 'London Borough of Lewisham', 'note': 'Forest Hill - Article 4 in force'},

        # ── LONDON – NEWHAM ──────────────────────────────────────────────
        'E6':  {'active': True,  'council': 'London Borough of Newham', 'note': 'East Ham/Beckton - Article 4 HMO restrictions'},
        'E7':  {'active': True,  'council': 'London Borough of Newham', 'note': 'Forest Gate - Article 4 in force'},
        'E12': {'active': True,  'council': 'London Borough of Newham', 'note': 'Manor Park - Article 4 in force'},
        'E13': {'active': True,  'council': 'London Borough of Newham', 'note': 'Plaistow/West Ham - Article 4 in force'},
        'E15': {'active': True,  'council': 'London Borough of Newham', 'note': 'Stratford - Article 4 in force'},
        'E16': {'active': True,  'council': 'London Borough of Newham', 'note': 'Custom House/Canning Town - Article 4 in force'},

        # ── LONDON – REDBRIDGE ───────────────────────────────────────────
        'IG1': {'active': True,  'council': 'London Borough of Redbridge', 'note': 'Ilford - Article 4 HMO restrictions in force'},
        'IG2': {'active': True,  'council': 'London Borough of Redbridge', 'note': 'Gants Hill/Newbury Park - Article 4 in force'},
        'IG3': {'active': True,  'council': 'London Borough of Redbridge', 'note': 'Seven Kings - Article 4 in force'},
        'IG4': {'active': False, 'council': 'London Borough of Redbridge', 'note': 'Redbridge/Barkingside - No Article 4 currently'},

        # ── LONDON – SOUTHWARK ───────────────────────────────────────────
        'SE1':  {'active': True, 'council': 'London Borough of Southwark', 'note': 'London Bridge/Borough - Article 4 HMO restrictions'},
        'SE5':  {'active': True, 'council': 'London Borough of Southwark', 'note': 'Camberwell/Burgess Park - Article 4 in force'},
        'SE15': {'active': True, 'council': 'London Borough of Southwark', 'note': 'Peckham/Nunhead - Article 4 in force'},
        'SE16': {'active': True, 'council': 'London Borough of Southwark', 'note': 'Bermondsey/Rotherhithe - Article 4 in force'},
        'SE17': {'active': True, 'council': 'London Borough of Southwark', 'note': 'Walworth/Elephant - Article 4 in force'},
        'SE22': {'active': True, 'council': 'London Borough of Southwark', 'note': 'East Dulwich - Article 4 in force'},

        # ── LONDON – TOWER HAMLETS ───────────────────────────────────────
        'E1':  {'active': True,  'council': 'London Borough of Tower Hamlets', 'note': 'Whitechapel/Stepney - Article 4 HMO restrictions'},
        'E3':  {'active': True,  'council': 'London Borough of Tower Hamlets', 'note': 'Bow/Bromley-by-Bow - Article 4 in force'},
        'E14': {'active': True,  'council': 'London Borough of Tower Hamlets', 'note': 'Poplar/Isle of Dogs - Article 4 in force'},

        # ── LONDON – WALTHAM FOREST ──────────────────────────────────────
        'E4':  {'active': True,  'council': 'London Borough of Waltham Forest', 'note': 'Chingford - Article 4 HMO restrictions'},
        'E10': {'active': True,  'council': 'London Borough of Waltham Forest', 'note': 'Leyton - Article 4 in force'},
        'E11': {'active': True,  'council': 'London Borough of Waltham Forest', 'note': 'Leytonstone/Wanstead - Article 4 in force'},
        'E17': {'active': True,  'council': 'London Borough of Waltham Forest', 'note': 'Walthamstow - Article 4 HMO restrictions'},

        # ── LONDON – WANDSWORTH ──────────────────────────────────────────
        'SW11': {'active': True, 'council': 'London Borough of Wandsworth', 'note': 'Battersea/Clapham Junction - Article 4 HMO restrictions'},
        'SW12': {'active': True, 'council': 'London Borough of Wandsworth', 'note': 'Balham - Article 4 in force'},
        'SW15': {'active': True, 'council': 'London Borough of Wandsworth', 'note': 'Putney - Article 4 in force'},
        'SW17': {'active': True, 'council': 'London Borough of Wandsworth', 'note': 'Tooting - Article 4 in force'},
        'SW18': {'active': True, 'council': 'London Borough of Wandsworth', 'note': 'Earlsfield/Wandsworth - Article 4 in force'},
    }

    # ------------------------------------------------------------------ #
    # Extract outward code from postcode (e.g., 'M14' from 'M14 7EH')    #
    # ------------------------------------------------------------------ #
    # (postcode_clean and area_code already set above)

    # Try progressively shorter matches (e.g. SW11 → SW1 → SW)
    # to handle outward codes of different lengths
    for length in [5, 4, 3, 2]:
        candidate = area_code[:length]
        if candidate in article_4_areas:
            info = article_4_areas[candidate]
            return {
                'is_article_4': info['active'],
                'known': True,
                'council': info['council'],
                'note': info['note'],
                'area_code': candidate,
                'advice': (
                    'Planning permission required for C3→C4 (HMO) conversion in this area.'
                    if info['active'] else
                    'No Article 4 restrictions — permitted development applies for C3→C4 HMO conversion.'
                )
            }

    # Area not in database — be transparent, do not assume no Article 4
    return {
        'is_article_4': False,
        'known': False,
        'council': 'Local Council',
        'note': 'This postcode area is not in our Article 4 database — status unconfirmed.',
        'area_code': area_code,
        'advice': (
            'Article 4 status not confirmed for this area. '
            'Verify with the local planning authority before converting to HMO.'
        )
    }


def get_location_from_ai(postcode):
    """
    Use Claude AI + postcodes.io to get accurate location info (country, region, council).
    AI resolves the full official council name and metropolitan area from the postcode.
    Falls back to postcodes.io admin_district + static mapping if AI unavailable.
    """
    admin_district = None
    api_region = None
    try:
        resp = requests.get(
            f'https://api.postcodes.io/postcodes/{postcode.replace(" ", "")}',
            timeout=8
        )
        if resp.status_code == 200:
            geo = resp.json().get('result', {})
            admin_district = geo.get('admin_district', '')
            api_region = geo.get('region', '')
    except Exception:
        pass

    api_key = os.environ.get('ANTHROPIC_API_KEY', '').strip()
    if api_key:
        try:
            context = f' (postcodes.io admin_district: "{admin_district}")' if admin_district else ''
            prompt = (
                f'Given the UK postcode "{postcode}"{context}, provide the following in JSON:\n'
                '- country: England, Wales, Scotland, or Northern Ireland\n'
                '- region: The metropolitan county or well-known area name (e.g. "Greater Manchester", '
                '"West Yorkshire", "Greater London", "West Midlands", "Merseyside")\n'
                '- council: The full official local authority name '
                '(e.g. "Bury Metropolitan Borough Council", "Leeds City Council", '
                '"London Borough of Hackney")\n\n'
                'Return ONLY valid JSON, no markdown or explanation:\n'
                '{"country": "...", "region": "...", "council": "..."}'
            )
            result = ai_gateway.complete(
                messages=[{'role': 'user', 'content': prompt}],
                max_tokens=150,
            )
            raw = result['content'].strip()
            if raw.startswith('```'):
                raw = re.sub(r'^```[a-z]*\n?', '', raw)
                raw = re.sub(r'\n?```$', '', raw)
            loc = json.loads(raw)
            return {
                'country': loc.get('country', 'England'),
                'region': loc.get('region') or get_region_from_postcode(postcode),
                'council': loc.get('council') or admin_district or 'Local Council'
            }
        except Exception as e:
            app.logger.error(f'[AI] Location lookup error for {postcode}: {e}')

    # Fallback: postcodes.io + static region mapping
    return {
        'country': 'England',
        'region': get_region_from_postcode(postcode),
        'council': admin_district or 'Local Council'
    }


def get_refurb_estimate(postcode, property_type, bedrooms, internal_area=1000):
    """
    Get refurbishment cost estimate per square meter

    Based on typical UK refurbishment costs
    """
    # Base costs per sq ft (converted from sq m)
    base_costs = {
        'light': 50,      # £50 per sq m - cosmetic only
        'medium': 100,    # £100 per sq m - new kitchen, bathroom
        'heavy': 180,     # £180 per sq m - full refurb including electrics
        'structural': 250 # £250 per sq m - including structural work
    }
    
    # Property type multipliers
    type_multipliers = {
        'detached': 1.0,
        'semi': 0.9,
        'terraced': 0.85,
        'flat': 0.8,
        'bungalow': 1.1
    }
    
    # Area adjustment (London premium)
    area_adjustment = 1.0
    if postcode.startswith('SW') or postcode.startswith('W') or postcode.startswith('NW'):
        area_adjustment = 1.3  # 30% premium for London
    
    # Default internal area if not provided
    sqm = internal_area
    
    estimates = {}
    for level, base in base_costs.items():
        multiplier = type_multipliers.get(property_type.lower().replace('-detached', '').replace('semi-', 'semi'), 1.0)
        cost_per_sqm = base * multiplier * area_adjustment
        total = cost_per_sqm * sqm
        estimates[level] = {
            'per_sqm': round(cost_per_sqm, 2),
            'total': round(total, 0),
            'label': level.capitalize()
        }
    
    return estimates

def get_metric(frontend_metrics, key, default=0):
    """
    Read a metric from frontend-computed values (single source of truth).
    Logs a warning if the key is missing so calculation drift is visible.
    Returns the default when the frontend dict is empty (legacy callers).
    """
    if not frontend_metrics:
        return default
    value = frontend_metrics.get(key)
    if value is None:
        try:
            app.logger.warning(
                f'[SSOT] MISSING FRONTEND METRIC: {key} — falling back to {default}'
            )
        except Exception:
            pass
        return default
    return value


def validate_metric_alignment(frontend_metrics, flask_calculated):
    """
    DEV ONLY: Compare frontend and Flask values for headline metrics.
    Logs any difference >1%. Only runs when FLASK_ENV=development.
    Used to surface calculation drift between the two engines.
    """
    if os.environ.get('FLASK_ENV') != 'development':
        return
    if not frontend_metrics or not flask_calculated:
        return

    fields_to_check = [
        ('grossYield',          'gross_yield'),
        ('netYield',            'net_yield'),
        ('monthlyCashFlow',     'monthly_cashflow'),
        ('cashOnCashReturn',    'cash_on_cash'),
        ('sdltAmount',          'stamp_duty'),
        ('totalCapitalRequired','cash_invested'),
        ('monthlyMortgagePayment','monthly_mortgage'),
    ]
    for fe_key, fl_key in fields_to_check:
        fe_val = frontend_metrics.get(fe_key)
        fl_val = flask_calculated.get(fl_key)
        try:
            if fe_val is None or fl_val is None:
                continue
            fe_f, fl_f = float(fe_val), float(fl_val)
            denom = max(abs(fe_f), abs(fl_f), 1e-9)
            diff_pct = abs(fe_f - fl_f) / denom * 100
            if diff_pct > 1.0:
                app.logger.warning(
                    f'[SSOT] METRIC DRIFT: {fe_key} '
                    f'frontend={fe_f} flask={fl_f} diff={diff_pct:.2f}%'
                )
        except (TypeError, ValueError):
            continue


def analyze_deal(data):
    """Perform comprehensive deal analysis with input validation"""

    # ── Single Source of Truth ────────────────────────────────────────────
    # The dealcheck-uk Next.js engine is the authoritative calculation
    # engine. When it sends `_frontendMetrics`, Flask uses those values for
    # all headline numerics (yield, cashflow, SDLT, capital required, etc.).
    # Flask still computes its own values as a fallback for older clients
    # and for the sensitivity endpoint (which calls analyze_deal without
    # _frontendMetrics on each scenario).
    fe_metrics = data.get('_frontendMetrics') or {}

    # Security: Extract and sanitize inputs
    deal_type = sanitize_input(data.get('dealType', 'BTL'), 20)
    if deal_type not in ['BTL', 'BRR', 'HMO', 'FLIP', 'R2SA', 'DEV']:
        raise ValueError("Invalid deal type")
    
    # Security: Validate numeric inputs
    purchase_price_raw = data.get('purchasePrice', 0)
    if not validate_numeric(purchase_price_raw, 0, 50000000):
        raise ValueError("Invalid purchase price")
    purchase_price = float(purchase_price_raw)
    
    monthly_rent_raw = data.get('monthlyRent', 0)
    if not validate_numeric(monthly_rent_raw, 0, 100000):
        raise ValueError("Invalid monthly rent")
    monthly_rent = float(monthly_rent_raw)
    
    deposit_pct_raw = data.get('deposit', 25)
    if not validate_numeric(deposit_pct_raw, 0, 100):
        raise ValueError("Invalid deposit percentage")
    deposit_pct = float(deposit_pct_raw)
    
    interest_rate_raw = data.get('interestRate', 4.0)
    if not validate_numeric(interest_rate_raw, 0, 20):
        raise ValueError("Invalid interest rate")
    interest_rate = float(interest_rate_raw)
    
    # Security: Sanitize text inputs
    address = sanitize_input(data.get('address', ''), 200)
    postcode = sanitize_input(data.get('postcode', ''), 20)
    bedrooms = int(data.get('bedrooms', 3) or 3)
    
    # Security: Validate postcode format if provided
    if postcode and not validate_postcode(postcode):
        postcode = ""  # Clear invalid postcode rather than error
    
    # Purchase costs
    buyer_type = data.get('buyerType', 'additional')
    # Frontend sends "first-time" (hyphen) — normalise to match
    is_first_time = buyer_type in ('first-time', 'first_time', 'first-time-buyer')
    is_additional = buyer_type in ('additional', 'second_home', 'investor')
    # This endpoint analyses investments, not occupation as a main residence.
    # First purchase investors pay standard rates without FTB relief.
    stamp_duty = calculate_stamp_duty(purchase_price, second_property=is_additional, first_time_buyer=False)
    print(f"[SDLT] buyerType={buyer_type}, is_first_time={is_first_time}, is_additional={is_additional}, price={purchase_price}, sdlt={stamp_duty}")
    legal_fees = float(data.get('legalFees', 1500))
    valuation_fee = float(data.get('valuationFee', 500))
    arrangement_fee = float(data.get('arrangementFee', 1995))
    total_purchase_costs = purchase_price + stamp_duty + legal_fees + valuation_fee + arrangement_fee
    
    # Financing - handle different purchase types
    purchase_type = data.get('purchaseType', 'mortgage')
    # R2SA is a rent-not-buy strategy — no purchase financing
    if deal_type == 'R2SA':
        purchase_type = 'r2sa'

    bridging_loan_details = None

    if purchase_type == 'cash':
        # Cash purchase: no loan, no monthly mortgage
        deposit_amount = purchase_price
        loan_amount = 0
        monthly_mortgage = 0
        annual_mortgage = 0

    elif purchase_type == 'bridging-loan':
        deposit_amount = purchase_price * (deposit_pct / 100)
        loan_amount = purchase_price - deposit_amount
        # Bridging loan: typically 0.75%/month, 12 months, 1% arrangement, 0.5% exit
        bridging_monthly_rate = float(data.get('bridgingMonthlyRate', 0.75))
        bridging_term_months = int(data.get('bridgingTermMonths', 12))
        bridging_arrangement_fee_pct = float(data.get('bridgingArrangementFee', 1.0))
        bridging_exit_fee_pct = float(data.get('bridgingExitFee', 0.5))

        monthly_interest = loan_amount * (bridging_monthly_rate / 100)
        total_interest = monthly_interest * bridging_term_months
        arrangement_fee = loan_amount * (bridging_arrangement_fee_pct / 100)
        exit_fee = loan_amount * (bridging_exit_fee_pct / 100)
        total_bridging_cost = total_interest + arrangement_fee + exit_fee
        total_repayment = loan_amount + total_interest + exit_fee
        # True APR: compound monthly rate → effective annual + fee drag
        _monthly_r = bridging_monthly_rate / 100
        _effective_annual = ((1 + _monthly_r) ** 12 - 1) * 100
        _fee_drag = (bridging_arrangement_fee_pct + bridging_exit_fee_pct) / max(bridging_term_months / 12, 0.083)
        bridging_apr = round(_effective_annual + _fee_drag, 2)
        bridging_loan_details = {
            'loan_amount': round(loan_amount, 0),
            'monthly_rate': bridging_monthly_rate,
            'term_months': bridging_term_months,
            'monthly_interest': round(monthly_interest, 2),
            'total_interest': round(total_interest, 0),
            'arrangement_fee': round(arrangement_fee, 0),
            'exit_fee': round(exit_fee, 0),
            'total_cost': round(total_bridging_cost, 0),
            'total_repayment': round(total_repayment, 0),
            'apr': round(bridging_apr, 2)
        }
        # Interest rolled up — no monthly payments during term
        monthly_mortgage = 0
        annual_mortgage = 0

    elif purchase_type == 'r2sa':
        # Rent-to-SA: investor rents the property, not buys it
        deposit_amount = 0
        loan_amount = 0
        monthly_mortgage = 0
        annual_mortgage = 0

    else:
        # Standard mortgage (default)
        deposit_amount = purchase_price * (deposit_pct / 100)
        loan_amount = purchase_price - deposit_amount
        monthly_mortgage = (loan_amount * (interest_rate / 100)) / 12
        annual_mortgage = monthly_mortgage * 12

    # BRR/Flip specific
    refurb_costs = float(data.get('refurbCosts', 0)) if deal_type in ['BRR', 'FLIP'] else 0
    arv = float(data.get('arv', 0)) if deal_type in ['BRR', 'FLIP'] else 0

    # HMO specific — room count × avg rate overrides monthly_rent
    room_count = int(data.get('roomCount', 0)) if deal_type == 'HMO' else 0
    avg_room_rate = float(data.get('avgRoomRate', 0)) if deal_type == 'HMO' else 0
    if deal_type == 'HMO' and room_count > 0 and avg_room_rate > 0:
        monthly_rent = room_count * avg_room_rate

    # Serviced Accommodation — two modes per saOwnershipType:
    #  - "rent-to-sa" (default): investor RENTS the property and sublets as SA.
    #    No mortgage; revenue = SA bookings; cost = rent paid to landlord +
    #    granular SA op costs.
    #  - "own": investor OWNS the property and runs it as SA. Standard
    #    purchase costs apply (deposit + SDLT + mortgage); revenue = SA
    #    bookings; cost = mortgage + granular SA op costs (no rent paid).
    # Granular costs (mirrors dealcheck-uk lib/calculations.ts):
    #   saPlatformFeePercent, saCleaningCostPerStay, saAvgStaysPerMonth,
    #   saUtilitiesMonthly, saInsuranceAnnual, saManagementFeePercent,
    #   saMaintenancePercent
    r2sa_metrics = {}
    if deal_type == 'R2SA':
        sa_ownership = (data.get('saOwnershipType') or 'rent-to-sa').lower()
        sa_revenue = float(data.get('saMonthlySARevenue', 0) or 0)
        # Derive revenue from nightly × occupancy × ~30 nights if not given
        if sa_revenue <= 0:
            nightly = float(data.get('saNightlyRate', 0) or 0)
            occ_pct = float(data.get('saOccupancyRate', 65) or 65) / 100
            sa_revenue = nightly * 30 * occ_pct
        sa_setup_costs = float(data.get('saSetupCosts', 5000) or 5000)

        # Granular operating costs (preferred over the legacy 30%-of-revenue
        # heuristic when any SA-specific field is supplied).
        platform_pct = float(data.get('saPlatformFeePercent', 0) or 0) / 100
        cleaning_per_stay = float(data.get('saCleaningCostPerStay', 0) or 0)
        stays_per_month = float(data.get('saAvgStaysPerMonth', 0) or 0)
        utilities_monthly = float(data.get('saUtilitiesMonthly', 0) or 0)
        insurance_annual = float(data.get('saInsuranceAnnual', 0) or 0)
        sa_mgmt_pct = float(data.get('saManagementFeePercent', 0) or 0) / 100
        sa_maint_pct = float(data.get('saMaintenancePercent', 0) or 0) / 100

        granular_provided = any([
            platform_pct, cleaning_per_stay, stays_per_month,
            utilities_monthly, insurance_annual, sa_mgmt_pct, sa_maint_pct,
        ])
        if granular_provided:
            monthly_op_costs = (
                sa_revenue * platform_pct
                + cleaning_per_stay * stays_per_month
                + utilities_monthly
                + (insurance_annual / 12)
                + sa_revenue * sa_mgmt_pct
                + sa_revenue * sa_maint_pct
            )
        else:
            # Legacy fallback: blanket 30% of revenue
            monthly_op_costs = sa_revenue * 0.30

        if sa_ownership == 'own':
            # SA-OWNED: own the property, mortgage applies, no rent paid
            monthly_expenses = monthly_mortgage + monthly_op_costs
            monthly_profit = sa_revenue - monthly_expenses
            annual_profit = monthly_profit * 12
            annual_revenue = sa_revenue * 12
            cash_invested = (
                deposit_amount + stamp_duty + legal_fees
                + valuation_fee + arrangement_fee + refurb_costs + sa_setup_costs
            )
            r2sa_roi = (annual_profit / cash_invested) * 100 if cash_invested > 0 else 0
            r2sa_metrics = {
                'ownership_type': 'own',
                'sa_monthly_revenue': round(sa_revenue, 0),
                'monthly_op_costs': round(monthly_op_costs, 0),
                'monthly_mortgage': round(monthly_mortgage, 0),
                'monthly_profit': round(monthly_profit, 0),
                'annual_profit': round(annual_profit, 0),
                'setup_costs': round(sa_setup_costs, 0),
                'cash_invested': round(cash_invested, 0),
                'r2sa_roi': round(r2sa_roi, 1),
            }
            net_annual_income = annual_profit
            monthly_cashflow = monthly_profit
            annual_rent = annual_revenue
            total_annual_expenses = monthly_expenses * 12
            # SA-Owned IS a purchase, so yields are meaningful
            gross_yield = (annual_revenue / purchase_price) * 100 if purchase_price > 0 else 0
            net_yield = (annual_profit / purchase_price) * 100 if purchase_price > 0 else 0
            cash_on_cash = r2sa_roi
        else:
            # ── RENT-TO-SA REWRITE (S2 + S3) ────────────────────────────────
            # Investor rents the property and sublets as serviced accom.
            # Monthly P&L: SA revenue − lease rent − granular op costs.
            # Capital required: deposits + advance + furniture + initial
            # cleaning. The lease rent (monthlyRent) is THE key cost and
            # must always be present in the cost stack.

            # ── S2: ROBUST FIELD MAPPING ────────────────────────────────
            monthly_rent_paid = float(
                data.get('monthlyRent')
                or data.get('rentAmount')
                or data.get('leaseRent')
                or 0
            )
            nightly_rate = float(
                data.get('nightlyRate')
                or data.get('saNightlyRate')
                or data.get('nightlyPrice')
                or 0
            )
            occupancy_rate = float(
                data.get('occupancyRate')
                or data.get('saOccupancyRate')
                or data.get('occupancy')
                or 70
            ) / 100
            avg_stay = float(
                data.get('averageStayLength')
                or data.get('avgStay')
                or data.get('avgStayLength')
                or 3
            )
            platform_fee_pct = float(
                data.get('platformFee')
                or data.get('saPlatformFeePercent')
                or data.get('platformCommission')
                or 15
            ) / 100
            cleaning_per_stay_s = float(
                data.get('cleaningPerStay')
                or data.get('saCleaningCostPerStay')
                or data.get('cleaningCost')
                or 0
            )
            utilities_m = float(
                data.get('utilities')
                or data.get('saUtilitiesMonthly')
                or data.get('monthlyUtilities')
                or 0
            )
            insurance_a = float(
                data.get('insurance')
                or data.get('saInsuranceAnnual')
                or data.get('annualInsurance')
                or 0
            )
            mgmt_pct_s = float(
                data.get('managementFee')
                or data.get('saManagementFeePercent')
                or 20
            ) / 100
            maint_pct_s = float(
                data.get('maintenancePct')
                or data.get('saMaintenancePercent')
                or data.get('maintenance')
                or 5
            ) / 100
            furniture_setup = float(
                data.get('furnitureSetup')
                or data.get('saSetupCosts')
                or data.get('setupCost')
                or data.get('furnitureCost')
                or 5000
            )

            # ── S3: REWRITTEN R2SA CALCULATION ENGINE ──────────────────
            # Revenue
            monthly_revenue = nightly_rate * occupancy_rate * 30
            annual_revenue = monthly_revenue * 12
            avg_stays_per_month = round((30 * occupancy_rate) / avg_stay) if avg_stay > 0 else 0

            # Monthly cost stack
            platform_commission = monthly_revenue * platform_fee_pct
            monthly_cleaning = cleaning_per_stay_s * avg_stays_per_month
            monthly_mgmt = monthly_revenue * mgmt_pct_s
            monthly_maint = monthly_revenue * maint_pct_s
            monthly_insurance = insurance_a / 12
            monthly_utilities = utilities_m
            monthly_lease_cost = monthly_rent_paid  # THE key cost — always included

            total_monthly_costs = (
                platform_commission
                + monthly_cleaning
                + monthly_mgmt
                + monthly_maint
                + monthly_insurance
                + monthly_utilities
                + monthly_lease_cost
            )
            monthly_net_profit = monthly_revenue - total_monthly_costs
            annual_net_profit = monthly_net_profit * 12

            # Capital required (one-off upfront)
            rent_deposit = monthly_rent_paid * 2
            rent_advance = monthly_rent_paid * 1
            utilities_deposit = utilities_m * 2
            insurance_upfront = insurance_a
            initial_cleaning = cleaning_per_stay_s * 3
            total_capital = (
                rent_deposit + rent_advance + utilities_deposit
                + insurance_upfront + initial_cleaning + furniture_setup
            )

            # Occupancy warning
            occupancy_warning = None
            if occupancy_rate > 0.85:
                occupancy_warning = (
                    f"Occupancy above 85% is ambitious. Market average in this area "
                    f"is typically 55-70%. Consider a more conservative estimate."
                )

            # Break-even occupancy (S3 spec formula): occupancy at which
            # revenue at full nightly rate equals current total costs.
            # Approximation — costs scale with occupancy in reality, so the
            # true break-even is higher. The simple form matches the spec.
            if nightly_rate > 0:
                breakeven_occupancy = (
                    total_monthly_costs / (nightly_rate * 30) * 100
                )
            else:
                breakeven_occupancy = 0

            # Revenue : lease-rent ratio
            rev_to_rent_ratio = (
                monthly_revenue / monthly_rent_paid if monthly_rent_paid > 0 else 0
            )

            # ── R2SA DEAL SCORE (4 axes, 100 pts) ──────────────────────
            # 1. Profitability (40)
            if monthly_net_profit >= 500:
                score_profit = 40
            elif monthly_net_profit >= 300:
                score_profit = 30
            elif monthly_net_profit >= 100:
                score_profit = 20
            elif monthly_net_profit >= 0:
                score_profit = 10
            else:
                score_profit = 0

            # 2. Revenue vs Lease Cost (30)
            if rev_to_rent_ratio >= 2.5:
                score_ratio = 30
            elif rev_to_rent_ratio >= 2.0:
                score_ratio = 22
            elif rev_to_rent_ratio >= 1.5:
                score_ratio = 14
            elif rev_to_rent_ratio >= 1.2:
                score_ratio = 7
            else:
                score_ratio = 0

            # 3. Occupancy Realism (15)
            if occupancy_rate <= 0.70:
                score_occupancy = 15
            elif occupancy_rate <= 0.80:
                score_occupancy = 10
            elif occupancy_rate <= 0.85:
                score_occupancy = 5
            else:
                score_occupancy = 0

            # 4. Platform Cost Efficiency (15)
            platform_pct_of_rev = (
                platform_commission / monthly_revenue * 100
                if monthly_revenue > 0 else 0
            )
            if platform_pct_of_rev <= 15:
                score_platform = 15
            elif platform_pct_of_rev <= 20:
                score_platform = 10
            elif platform_pct_of_rev <= 25:
                score_platform = 5
            else:
                score_platform = 0

            r2sa_score = (
                score_profit + score_ratio + score_occupancy + score_platform
            )
            if r2sa_score >= 80:
                r2sa_verdict = "Strong SA Opportunity"
            elif r2sa_score >= 60:
                r2sa_verdict = "Viable SA Deal"
            elif r2sa_score >= 40:
                r2sa_verdict = "Marginal SA"
            else:
                r2sa_verdict = "SA Not Viable — Review"

            # Legacy ROI for verdict-gate compatibility (annual profit / setup)
            r2sa_roi_legacy = (
                (annual_net_profit / total_capital * 100)
                if total_capital > 0 else 0
            )

            r2sa_metrics = {
                # Legacy keys (downstream consumers)
                'ownership_type': 'rent-to-sa',
                'monthly_rent_paid': round(monthly_rent_paid, 0),
                'sa_monthly_revenue': round(monthly_revenue, 0),
                'monthly_op_costs': round(
                    total_monthly_costs - monthly_lease_cost, 0
                ),
                'monthly_profit': round(monthly_net_profit, 0),
                'annual_profit': round(annual_net_profit, 0),
                'setup_costs': round(furniture_setup, 0),
                'r2sa_roi': round(r2sa_roi_legacy, 1),

                # ── S3 spec keys ────────────────────────────────────
                'monthlyRevenue': round(monthly_revenue),
                'annualRevenue': round(annual_revenue),
                'avgStaysPerMonth': avg_stays_per_month,
                'platformCommission': round(platform_commission),
                'monthlyCleaningCost': round(monthly_cleaning),
                'monthlyLeaseCost': round(monthly_lease_cost),
                'monthlyManagement': round(monthly_mgmt),
                'monthlyMaintenance': round(monthly_maint),
                'monthlyInsurance': round(monthly_insurance),
                'monthlyUtilities': round(monthly_utilities),
                'totalMonthlyCosts': round(total_monthly_costs),
                'monthlyNetProfit': round(monthly_net_profit, 2),
                'annualNetProfit': round(annual_net_profit, 2),
                'rentDeposit': round(rent_deposit),
                'rentAdvance': round(rent_advance),
                'utilitiesDeposit': round(utilities_deposit),
                'insuranceUpfront': round(insurance_upfront),
                'furnitureSetup': round(furniture_setup),
                'initialCleaning': round(initial_cleaning),
                'totalCapitalRequired': round(total_capital),
                'breakevenOccupancy': round(breakeven_occupancy, 1),
                'revToRentRatio': round(rev_to_rent_ratio, 2),
                'occupancyWarning': occupancy_warning,
                'r2saScore': r2sa_score,
                'r2saVerdict': r2sa_verdict,
                'scoreBreakdown': {
                    'profitability': score_profit,
                    'revenueToRent': score_ratio,
                    'occupancyRealism': score_occupancy,
                    'platformEfficiency': score_platform,
                },
                # Echo inputs for the UI
                'nightlyRate': round(nightly_rate, 2),
                'occupancyRatePct': round(occupancy_rate * 100, 2),
                'avgStayNights': avg_stay,
                'platformFeePct': round(platform_fee_pct * 100, 2),
                'mgmtFeePct': round(mgmt_pct_s * 100, 2),
                'maintenancePct': round(maint_pct_s * 100, 2),
            }
            net_annual_income = annual_net_profit
            monthly_cashflow = monthly_net_profit
            annual_rent = annual_revenue
            total_annual_expenses = total_monthly_costs * 12
            gross_yield = 0  # N/A for rent-to-SA (no purchase)
            cash_invested = total_capital
            cash_on_cash = r2sa_roi_legacy
            net_yield = 0

    # Income and expenses (skipped for R2SA which calculates directly above).
    # Form-side units (must match dealcheck-uk/components/analyse/property-form.tsx):
    #   - insurance, maintenance, groundRent  → entered ANNUALLY
    #   - bills                                → entered MONTHLY
    #   - maintenancePercent (optional)        → % of annual rent (overrides flat
    #                                            maintenance amount when > 0)
    # Cost components used by the projection; set in the branch below.
    management_costs = 0.0
    void_costs = 0.0
    maintenance_costs = 0.0
    maintenance_pct = 0.0
    if deal_type != 'R2SA':
        annual_rent = monthly_rent * 12
        mgmt_fee_pct = float(data.get('managementFeePercent', 10)) / 100
        management_costs = annual_rent * mgmt_fee_pct
        user_void_weeks = float(data.get('voidWeeks', 4))
        # Annual values — used as-is. Previously these were × 12, which
        # 12× overstated the expenses line and tanked Flask's net cashflow
        # vs the frontend's preview.
        maintenance_flat_annual = float(data.get('maintenance', 0))
        maintenance_pct = float(data.get('maintenancePercent', 0))
        insurance = float(data.get('insurance', 0))
        ground_rent = float(data.get('groundRent', 0))
        # Bills: form labels this "Bills (Monthly)". Multiply by 12 → annual.
        bills = float(data.get('bills', 0)) * 12

        # Maintenance: prefer % of annual rent if set, else flat annual figure,
        # else fall back to industry default 8% of annual rent.
        if maintenance_pct > 0:
            maintenance_costs = annual_rent * (maintenance_pct / 100)
        elif maintenance_flat_annual > 0:
            maintenance_costs = maintenance_flat_annual
        else:
            maintenance_costs = annual_rent * 0.08

        # HMO licence: one-off council fee (£500-£1,500 typical), amortised
        # over the licence term (default 5 years). Mirrors lib/calculations.ts
        # in dealcheck-uk. Only applies when investmentType === 'hmo'.
        hmo_licence_annual = 0.0
        if deal_type == 'HMO':
            hmo_licence_cost = float(data.get('hmoLicenceCost', 0) or 0)
            hmo_licence_term = float(data.get('hmoLicenceTermYears', 5) or 5)
            if hmo_licence_cost > 0 and hmo_licence_term > 0:
                hmo_licence_annual = hmo_licence_cost / hmo_licence_term

        if deal_type == 'HMO' and room_count > 0 and avg_room_rate > 0:
            # HMO: voids modelled per-room (1 room empty at a time for
            # voidWeeks per year on average). Use hmoRoomVoidWeeks override
            # if the user supplied an HMO-specific figure.
            hmo_room_void_weeks = data.get('hmoRoomVoidWeeks')
            effective_void_weeks = (
                float(hmo_room_void_weeks) if hmo_room_void_weeks not in (None, '')
                else user_void_weeks
            )
            void_costs = avg_room_rate * effective_void_weeks * (12.0 / 52.0)
            print(f"[HMO Void] 1 room × £{avg_room_rate}/mo × {effective_void_weeks}wk/yr = £{void_costs:.0f}/yr "
                  f"(£{void_costs/12:.0f}/mo)")
        else:
            # BTL/BRRRR: whole property void for voidWeeks per year.
            void_costs = monthly_rent * user_void_weeks / 4.33

        total_annual_expenses = (management_costs + void_costs + maintenance_costs
                                 + insurance + bills + ground_rent + hmo_licence_annual
                                 + annual_mortgage)
        net_annual_income = annual_rent - total_annual_expenses
        monthly_cashflow = net_annual_income / 12

        # Key metrics. Gross yield uses contract rent (annual_rent, no void
        # adjustment) — UK industry convention. Net yield uses cashflow that's
        # already net of voids via void_costs.
        gross_yield = (annual_rent / purchase_price) * 100 if purchase_price > 0 else 0
        refurb_budget = float(data.get('refurbishmentBudget', 0) or data.get('refurbCosts', 0) or 0)
        cash_invested = deposit_amount + stamp_duty + legal_fees + valuation_fee + arrangement_fee + refurb_budget
        cash_on_cash = (net_annual_income / cash_invested) * 100 if cash_invested > 0 else 0
        net_yield = (net_annual_income / purchase_price) * 100 if purchase_price > 0 else 0

    # ── SSOT: prefer frontend-calculated values when supplied ─────────────
    # All downstream consumers (verdict gating, deal score, risk flags,
    # benchmark comparison, AI prompt, results dict) read these variables.
    # Apply overrides here, in one place, so the entire pipeline aligns
    # with the Next.js calculation engine. Flask's locally-computed values
    # are kept as fallback for legacy callers and the sensitivity endpoint.
    if fe_metrics:
        _flask_snapshot = {
            'gross_yield': gross_yield,
            'net_yield': net_yield,
            'monthly_cashflow': monthly_cashflow,
            'cash_on_cash': cash_on_cash,
            'stamp_duty': stamp_duty,
            'cash_invested': cash_invested,
            'monthly_mortgage': monthly_mortgage,
        }
        gross_yield      = float(get_metric(fe_metrics, 'grossYield',         gross_yield))
        net_yield        = float(get_metric(fe_metrics, 'netYield',           net_yield))
        monthly_cashflow = float(get_metric(fe_metrics, 'monthlyCashFlow',    monthly_cashflow))
        cash_on_cash     = float(get_metric(fe_metrics, 'cashOnCashReturn',   cash_on_cash))
        # Headline £ figures — only override when frontend supplies them
        if fe_metrics.get('sdltAmount') is not None:
            stamp_duty = float(fe_metrics['sdltAmount'])
        if fe_metrics.get('totalCapitalRequired') is not None:
            cash_invested = float(fe_metrics['totalCapitalRequired'])
        if fe_metrics.get('monthlyMortgagePayment') is not None:
            monthly_mortgage = float(fe_metrics['monthlyMortgagePayment'])
            annual_mortgage = monthly_mortgage * 12
        if fe_metrics.get('mortgageAmount') is not None:
            loan_amount = float(fe_metrics['mortgageAmount'])
        if fe_metrics.get('depositAmount') is not None:
            deposit_amount = float(fe_metrics['depositAmount'])
        if fe_metrics.get('annualCashFlow') is not None:
            net_annual_income = float(fe_metrics['annualCashFlow'])
        validate_metric_alignment(fe_metrics, _flask_snapshot)

    # BRR specific metrics.
    # Python computes a simple 75% LTV refinance assumption as a fallback;
    # the dealcheck-uk TS engine produces the rich 6-phase breakdown
    # (configurable refinance LTV, bridging, contingency, holding costs,
    # capital recycled %, refurb uplift ratio) and POSTs it as _brrrrContext.
    # We merge that on top so verdict + deal_score use the authoritative
    # numbers instead of Python's coarser estimate.
    brr_metrics = {}
    if deal_type == 'BRR' and arv > 0:
        total_investment = purchase_price + refurb_costs + stamp_duty + legal_fees + valuation_fee + arrangement_fee
        equity_created = arv - total_investment
        refinance_amount = arv * 0.75
        money_left_in = max(total_investment - refinance_amount, 0)
        # ROI on money left in deal = annual cashflow / money left in × 100
        brr_roi = (net_annual_income / money_left_in) * 100 if money_left_in > 0 else float('inf')

        brr_metrics = {
            'arv': round(arv, 0),
            'total_investment': round(total_investment, 0),
            'equity_created': round(equity_created, 0),
            'refinance_amount': round(refinance_amount, 0),
            'money_left_in': round(money_left_in, 0),
            'brr_roi': round(brr_roi, 2) if brr_roi != float('inf') else 999.99,
        }

        # Merge frontend BRRRR context if present. camelCase → snake_case.
        # Frontend numbers are authoritative because TS models bridging,
        # configurable refinance LTV/rate, contingency, and holding costs.
        fe_brr = data.get('_brrrrContext') or {}
        if isinstance(fe_brr, dict) and fe_brr:
            def _num(v):
                try:
                    return float(v) if v is not None else None
                except (TypeError, ValueError):
                    return None

            mle = _num(fe_brr.get('moneyLeftInDeal'))
            if mle is not None:
                brr_metrics['money_left_in'] = round(mle, 0)
                # Recompute brr_roi against frontend's money-left
                # (post-refinance cashflow ROI on remaining capital).
                brr_metrics['brr_roi'] = (
                    round((net_annual_income / mle) * 100, 2) if mle > 0 else 999.99
                )

            for fe_key, py_key in (
                ('equityGained', 'equity_created'),
                ('refinancedMortgage', 'refinance_amount'),
                ('totalCashInvested', 'total_investment'),
            ):
                v = _num(fe_brr.get(fe_key))
                if v is not None:
                    brr_metrics[py_key] = round(v, 0)

            # New BRRRR-specific fields the verdict gate now factors in.
            crp = _num(fe_brr.get('capitalRecycledPct'))
            if crp is not None:
                brr_metrics['capital_recycled_pct'] = round(crp, 2)
            rur = _num(fe_brr.get('refurbUpliftRatio'))
            if rur is not None:
                brr_metrics['refurb_uplift_ratio'] = round(rur, 2)
    
    # Flip specific metrics
    flip_metrics = {}
    if deal_type == 'FLIP':
        # ── F2: ROBUST FIELD MAPPING (defensive fallback chains) ───────────
        # Mirrors the dealcheck-uk frontend's flexible field names so the
        # backend behaves correctly regardless of which key the form sends.

        # ARV
        arv = float(
            data.get('arv')
            or data.get('arvValue')
            or data.get('afterRepairValue')
            or 0
        )

        # Refurb categories — sum the breakdown if supplied, fall back to flat
        refurb_cat = data.get('refurbCategories') or {}
        if not isinstance(refurb_cat, dict):
            refurb_cat = {}
        kitchen      = float(refurb_cat.get('kitchen', 0) or 0)
        bathroom     = float(refurb_cat.get('bathroom', 0) or 0)
        decoration   = float(refurb_cat.get('decoration', 0) or 0)
        flooring     = float(refurb_cat.get('flooring', 0) or 0)
        electrics    = float(refurb_cat.get('electrics', 0) or 0)
        structural   = float(refurb_cat.get('structural', 0) or 0)
        other_refurb = float(refurb_cat.get('other', 0) or 0)

        base_refurb = (kitchen + bathroom + decoration + flooring
                       + electrics + structural + other_refurb)

        if base_refurb == 0:
            base_refurb = float(
                data.get('totalRefurb')
                or data.get('refurbBudget')
                or data.get('refurb')
                or data.get('refurbCosts')
                or 0
            )

        contingency_pct = float(data.get('contingency', 15) or 15) / 100
        contingency_amt = base_refurb * contingency_pct
        total_refurb = base_refurb + contingency_amt
        # Keep legacy alias for downstream consumers / BRR shared path
        refurb_costs = total_refurb

        # Bridging
        bridging_ltv = float(
            data.get('bridgingLtv')
            or data.get('bridgeLtv')
            or 70
        ) / 100
        bridging_rate = float(
            data.get('bridgingMonthlyRate')
            or data.get('bridgingRate')
            or 0.75
        ) / 100
        bridging_term = float(data.get('bridgingTerm') or data.get('flipHoldingMonths') or 6)
        arrangement_pct = float(data.get('arrangementFee') or 2) / 100
        exit_pct = float(data.get('exitFee') or 1) / 100

        # Exit costs
        agent_fee_pct = float(
            data.get('agentFee')
            or data.get('sellingAgentFee')
            or data.get('flipAgentFeePercent')
            or 1.5
        ) / 100
        legal_sale = float(
            data.get('legalSale')
            or data.get('legalFeesSale')
            or data.get('flipSaleLegalFees')
            or 1500
        )
        legal_purchase = float(
            data.get('legalFees')
            or data.get('legalPurchase')
            or 1500
        )
        survey = float(data.get('survey', 500) or 500)
        epc = float(data.get('epcCost', 100) or 100)
        marketing = float(data.get('marketing') or data.get('flipMarketingCosts') or 0)
        warranty = float(data.get('warranty', 0) or 0)

        # CGT
        cgt_enabled = bool(data.get('cgtEnabled') or False)
        cgt_rate = float(data.get('cgtRate') or 24) / 100
        cgt_allowance = float(
            data.get('cgtAllowance')
            or data.get('flipCGTAllowanceRemaining')
            or 3000
        )

        # ── F3: REWRITTEN FLIP CALCULATION ENGINE ──────────────────────────
        # Full bridging-financed flip model: acquisition + refurb + holding +
        # exit, with CGT, 70% rule, break-even, and 4-axis deal score.

        # ── ACQUISITION ──────────────────
        bridging_loan = purchase_price * bridging_ltv
        own_cash_purchase = purchase_price - bridging_loan
        arrangement_fee_amt = bridging_loan * arrangement_pct
        exit_fee_amt = bridging_loan * exit_pct

        total_acquisition = (
            purchase_price + stamp_duty
            + legal_purchase + survey
            + arrangement_fee_amt
        )

        # ── HOLDING COSTS ────────────────
        bridging_interest = bridging_loan * bridging_rate * bridging_term
        total_holding = bridging_interest + exit_fee_amt

        # ── EXIT COSTS ───────────────────
        agent_fee_amt = arv * agent_fee_pct
        total_exit = agent_fee_amt + legal_sale + epc + marketing + warranty

        # ── TOTAL PROJECT COST ───────────
        total_project_cost = (
            total_acquisition + total_refurb
            + total_holding + total_exit
        )

        # ── PROFIT ───────────────────────
        gross_profit = arv - total_project_cost

        # Own cash (not borrowed)
        own_cash_in = (
            own_cash_purchase + stamp_duty
            + legal_purchase + survey
            + arrangement_fee_amt
            + total_refurb + total_holding
        )

        # CGT
        if cgt_enabled and gross_profit > 0:
            taxable_gain = max(0, gross_profit - cgt_allowance)
            cgt_amount = taxable_gain * cgt_rate
        else:
            cgt_amount = 0

        net_profit = gross_profit - cgt_amount
        net_roi = (net_profit / own_cash_in * 100) if own_cash_in > 0 else 0
        annualised_roi = (
            net_roi / (bridging_term / 12)
            if bridging_term > 0 else 0
        )
        monthly_holding_burn = (
            total_holding / bridging_term if bridging_term > 0 else 0
        )

        # 70% Rule
        mao_70 = (arv * 0.70) - total_refurb
        rule_passes = purchase_price <= mao_70
        break_even = total_project_cost

        # ── FLIP DEAL SCORE ──────────────
        # Net ROI (35 pts)
        if net_roi >= 25:
            score_roi = 35
        elif net_roi >= 15:
            score_roi = 25
        elif net_roi >= 10:
            score_roi = 15
        elif net_roi >= 5:
            score_roi = 8
        else:
            score_roi = 0

        # Profit Margin % of ARV (25 pts)
        profit_margin = (net_profit / arv * 100) if arv > 0 else 0
        if profit_margin >= 15:
            score_margin = 25
        elif profit_margin >= 10:
            score_margin = 18
        elif profit_margin >= 7:
            score_margin = 10
        elif profit_margin >= 4:
            score_margin = 5
        else:
            score_margin = 0

        # Cash Efficiency (20 pts)
        if net_roi >= 30:
            score_efficiency = 20
        elif net_roi >= 20:
            score_efficiency = 14
        elif net_roi >= 10:
            score_efficiency = 8
        else:
            score_efficiency = 0

        # Timeline (20 pts)
        if bridging_term <= 3:
            score_timeline = 20
        elif bridging_term <= 6:
            score_timeline = 14
        elif bridging_term <= 9:
            score_timeline = 8
        else:
            score_timeline = 4

        flip_score = (score_roi + score_margin
                      + score_efficiency + score_timeline)

        if flip_score >= 90:
            flip_verdict = "Exceptional Flip"
        elif flip_score >= 75:
            flip_verdict = "Strong Flip"
        elif flip_score >= 60:
            flip_verdict = "Good Flip"
        elif flip_score >= 45:
            flip_verdict = "Marginal Flip"
        else:
            flip_verdict = "Weak Flip — Renegotiate"

        flip_metrics = {
            # ── New F3 spec keys ─────────────────
            'purchasePrice': round(purchase_price),
            'sdlt': round(stamp_duty),
            'bridgingLoan': round(bridging_loan),
            'ownCashPurchase': round(own_cash_purchase),
            'arrangementFeeAmt': round(arrangement_fee_amt),
            'exitFeeAmt': round(exit_fee_amt),
            'baseRefurb': round(base_refurb),
            'contingencyAmt': round(contingency_amt),
            'totalRefurb': round(total_refurb),
            'bridgingInterest': round(bridging_interest),
            'totalHolding': round(total_holding),
            'agentFeeAmt': round(agent_fee_amt),
            'totalExit': round(total_exit),
            'totalAcquisition': round(total_acquisition),
            'totalProjectCost': round(total_project_cost),
            'arv': round(arv),
            'grossProfit': round(gross_profit),
            'cgtAmount': round(cgt_amount),
            'netProfit': round(net_profit),
            'ownCashIn': round(own_cash_in),
            'netRoi': round(net_roi, 2),
            'annualisedRoi': round(annualised_roi, 2),
            'profitMarginPct': round(profit_margin, 2),
            'monthlyHoldingBurn': round(monthly_holding_burn, 2),
            'mao70Rule': round(mao_70),
            'rule70Passes': rule_passes,
            'breakEvenPrice': round(break_even),
            'flipScore': flip_score,
            'flipVerdict': flip_verdict,
            'scoreBreakdown': {
                'netRoi': score_roi,
                'profitMargin': score_margin,
                'cashEfficiency': score_efficiency,
                'timeline': score_timeline,
            },
            # Inputs echoed back for the results UI
            'bridgingLtvPct': round(bridging_ltv * 100, 2),
            'bridgingRatePct': round(bridging_rate * 100, 4),
            'bridgingTermMonths': bridging_term,
            'arrangementPct': round(arrangement_pct * 100, 2),
            'exitPct': round(exit_pct * 100, 2),
            'agentFeePct': round(agent_fee_pct * 100, 2),
            'contingencyPct': round(contingency_pct * 100, 2),
            'cgtEnabled': cgt_enabled,
            'cgtRatePct': round(cgt_rate * 100, 2),
            'cgtAllowance': round(cgt_allowance),
            'refurbCategories': {
                'kitchen': round(kitchen),
                'bathroom': round(bathroom),
                'decoration': round(decoration),
                'flooring': round(flooring),
                'electrics': round(electrics),
                'structural': round(structural),
                'other': round(other_refurb),
            },
            'legalPurchase': round(legal_purchase),
            'legalSale': round(legal_sale),
            'survey': round(survey),
            'epc': round(epc),
            'marketing': round(marketing),
            'warranty': round(warranty),

            # ── Legacy aliases (downstream AI prompt, verdict, deal_score) ──
            'total_costs': round(total_project_cost),
            'profit': round(net_profit),
            'flip_roi': round(net_roi, 2),
            'selling_costs': round(total_exit),
            'refurb_cost': round(total_refurb),
            'flip_profit': round(net_profit),
            'holding_months': int(bridging_term),
            'holding_finance': round(total_holding),
            'preTaxProfit': round(gross_profit),
            'postTaxProfit': round(net_profit),
            'postTaxROI': round(net_roi, 2),
            'taxType': 'cgt' if cgt_enabled else 'none',
            'taxLiability': round(cgt_amount),
            'taxRateUsed': round(cgt_rate * 100, 2) if cgt_enabled else 0,
            'dealScore': flip_score,
            'dealScoreLabel': flip_verdict,
            'passesStrict70': rule_passes,
            'passesSimple70': rule_passes,
            'simpleMAO': round(mao_70),
            'strictMAO': round(mao_70),
            'percentOfARV': round((purchase_price / arv * 100) if arv > 0 else 0, 2),
            'totalCapitalInvested': round(own_cash_in),
            'holdingCostsTotal': round(total_holding),
            'exitCostsTotal': round(total_exit),
            'financeTotal': round(arrangement_fee_amt + bridging_interest + exit_fee_amt),
            'refurbTotal': round(total_refurb),
            'holdingMonths': int(bridging_term),
        }

        # If the Next.js engine sent its richer CalculationResults via
        # flipComputed, merge it on top — SSOT pattern: frontend remains
        # authoritative for any field it supplies.
        fe_flip = data.get('flipComputed') or {}
        if isinstance(fe_flip, dict) and fe_flip:
            flip_metrics.update({k: v for k, v in fe_flip.items() if v is not None})

    # ── Development metrics (D2 + D3) ──────────────────────────────────
    # Full property-development feasibility appraisal.
    # SSOT: when Next.js sends _devContext, those values override; this
    # block is the Python fallback / independent verifier for API consumers
    # that don't send _devContext.
    dev_metrics = {}
    if deal_type == 'DEV':
        # ── D2: ROBUST FIELD MAPPING ────────────────────────────────────
        land_price = float(
            data.get('landPrice')
            or data.get('purchasePrice')
            or 0
        )
        units = data.get('units') or data.get('unitMix') or []
        if not isinstance(units, list):
            units = []

        build_cost_per_m2 = float(
            data.get('buildCostPerM2')
            or data.get('buildCost')
            or data.get('constructionCostM2')
            or 0
        )
        total_gia = float(
            data.get('totalGia')
            or data.get('grossInternalArea')
            or data.get('giaM2')
            or 0
        )
        if total_gia == 0 and units:
            total_gia = sum(
                float(u.get('count', 0) or 0) * float(u.get('sizeM2', 0) or 0)
                for u in units
            )

        contingency_pct_d = float(data.get('contingency', 10) or 10) / 100
        prof_fees_pct = float(
            data.get('professionalFees')
            or data.get('profFees')
            or 12
        ) / 100
        cil = float(data.get('cil', 0) or 0)
        s106 = float(data.get('s106', 0) or 0)
        building_regs = float(data.get('buildingRegs', 3000) or 3000)

        ltc_pct = float(
            data.get('financeLtc')
            or data.get('loanToCost')
            or data.get('ltc')
            or 70
        ) / 100
        finance_rate = float(
            data.get('financeRate')
            or data.get('developmentRate')
            or 8
        ) / 100
        duration_months = float(
            data.get('projectDuration')
            or data.get('duration')
            or 18
        )
        arrangement_pct_d = float(data.get('arrangementFee', 2) or 2) / 100
        exit_pct_d = float(data.get('exitFee', 1) or 1) / 100
        monitoring = float(data.get('monitoringSurveyor', 5000) or 5000)

        agent_fee_pct_d = float(data.get('agentFee', 1.5) or 1.5) / 100
        legal_per_unit = float(data.get('legalPerUnit', 1500) or 1500)
        marketing_d = float(data.get('marketing', 15000) or 15000)
        warranty_per_unit = float(data.get('warranty', 1000) or 1000)
        legal_purchase_d = float(data.get('legalPurchase', 3000) or 3000)
        survey_d = float(data.get('survey', 5000) or 5000)

        # New (May 2026) cost-stack additions — mirror frontend engine.
        # Read from either the dev* form-field names (Next.js POSTs these via
        # `...propertyData` spread) or the unprefixed shorthand for direct
        # API consumers.
        sap_epc_per_unit_d   = float(data.get('devSapEpcCostPerUnit')   or data.get('sapEpcPerUnit')        or 0)
        party_wall_d         = float(data.get('devPartyWallCost')       or data.get('partyWallCost')        or 0)
        planning_app_fee_d   = float(data.get('devPlanningAppFee')      or data.get('planningAppFee')       or 0)
        lender_valuation_d   = float(data.get('devLenderValuationFee')  or data.get('lenderValuationFee')   or 0)
        show_home_cost_d     = float(data.get('devShowHomeCost')        or data.get('showHomeCost')         or 0)
        sales_period_mo_d    = float(data.get('devSalesPeriodMonths')   or data.get('salesPeriodMonths')    or 0)
        absorption_rate_d    = float(data.get('devAbsorptionRatePerMonth') or data.get('absorptionRatePerMonth') or 0)
        vat_applicable_d     = bool(data.get('devVATApplicable')        or data.get('vatApplicable')        or False)

        gdv = float(
            data.get('gdv')
            or data.get('totalGdv')
            or data.get('estimatedGdv')
            or 0
        )
        if gdv == 0 and units:
            gdv = sum(
                float(u.get('count', 0) or 0) * float(u.get('salePricePerUnit', 0) or 0)
                for u in units
            )

        # ── D3: REWRITTEN DEVELOPMENT CALCULATION ENGINE ────────────────
        total_units = sum(int(u.get('count', 0) or 0) for u in units) if units else 0

        base_build = build_cost_per_m2 * total_gia
        contingency_amt_d = base_build * contingency_pct_d
        total_construction = base_build + contingency_amt_d
        # Professional fees: % of construction PLUS new fixed items
        sap_epc_total_d = sap_epc_per_unit_d * total_units
        prof_fees_amt = (
            total_construction * prof_fees_pct
            + sap_epc_total_d
            + party_wall_d
        )

        sdlt_d = calculate_stamp_duty(
            land_price,
            second_property=is_additional,
            first_time_buyer=False,
        )
        total_acquisition_d = (
            land_price + sdlt_d + legal_purchase_d + survey_d
        )

        # Planning obligations now include statutory LPA application fee
        planning_obligations = cil + s106 + building_regs + planning_app_fee_d

        total_dev_costs = (
            total_acquisition_d
            + total_construction
            + prof_fees_amt
            + planning_obligations
        )

        # Finance — lender valuation fee + sales overrun interest
        dev_loan = total_dev_costs * ltc_pct
        dev_equity = total_dev_costs - dev_loan
        rolled_interest = dev_loan * finance_rate * (duration_months / 12)
        arrangement_fee_amt_d = dev_loan * arrangement_pct_d
        exit_fee_amt_d = dev_loan * exit_pct_d
        # If sales period exceeds the facility's implicit 6mo marketing
        # window, charge extra rolled-up interest on the peak balance.
        sales_overrun_months_d = max(0.0, sales_period_mo_d - 6.0) if sales_period_mo_d > 0 else 0.0
        sales_overrun_interest_d = dev_loan * finance_rate * (sales_overrun_months_d / 12)
        total_finance = (
            rolled_interest + arrangement_fee_amt_d
            + exit_fee_amt_d + monitoring
            + lender_valuation_d + sales_overrun_interest_d
        )

        # Exit costs — show home as separate capex line in marketing
        agent_fee_amt_d = gdv * agent_fee_pct_d
        sales_legal = legal_per_unit * total_units
        warranty_total = warranty_per_unit * total_units
        marketing_with_show_home_d = marketing_d + show_home_cost_d
        total_exit_d = (
            agent_fee_amt_d + sales_legal + marketing_with_show_home_d + warranty_total
        )

        total_project_cost_d = total_dev_costs + total_finance + total_exit_d

        # Profit metrics
        gross_profit_d = gdv - total_project_cost_d
        profit_on_gdv = (gross_profit_d / gdv * 100) if gdv > 0 else 0
        profit_on_cost = (
            (gross_profit_d / total_project_cost_d * 100)
            if total_project_cost_d > 0 else 0
        )

        # Lender metrics
        ltgdv = (dev_loan / gdv * 100) if gdv > 0 else 0
        roe = (gross_profit_d / dev_equity * 100) if dev_equity > 0 else 0

        # Residual land value (back-solve at 20% target profit-on-GDV)
        target_profit_pct = 0.20
        target_profit = gdv * target_profit_pct
        rlv = gdv - (total_project_cost_d - land_price) - target_profit
        land_premium = rlv - land_price

        # Simple IRR — geometric ratio of GDV/cost annualised over duration
        if total_project_cost_d > 0 and duration_months > 0:
            try:
                irr_d = (
                    (gdv / total_project_cost_d) ** (12 / duration_months) - 1
                ) * 100
            except (ValueError, ZeroDivisionError):
                irr_d = 0
        else:
            irr_d = 0

        # Viability flags
        profit_gdv_flag = (
            'green' if profit_on_gdv >= 20 else
            'amber' if profit_on_gdv >= 15 else 'red'
        )
        profit_cost_flag = (
            'green' if profit_on_cost >= 25 else
            'amber' if profit_on_cost >= 18 else 'red'
        )
        ltgdv_flag = (
            'green' if ltgdv <= 65 else
            'amber' if ltgdv <= 70 else 'red'
        )

        # ── DEVELOPMENT DEAL SCORE (4 axes, 100 pts) ───────────────────
        if profit_on_gdv >= 25:
            score_gdv = 35
        elif profit_on_gdv >= 20:
            score_gdv = 28
        elif profit_on_gdv >= 15:
            score_gdv = 18
        elif profit_on_gdv >= 10:
            score_gdv = 8
        else:
            score_gdv = 0

        if profit_on_cost >= 30:
            score_cost = 25
        elif profit_on_cost >= 25:
            score_cost = 20
        elif profit_on_cost >= 18:
            score_cost = 12
        else:
            score_cost = 0

        if roe >= 40:
            score_roe = 20
        elif roe >= 25:
            score_roe = 14
        elif roe >= 15:
            score_roe = 8
        else:
            score_roe = 0

        if ltgdv <= 60:
            score_ltgdv = 20
        elif ltgdv <= 65:
            score_ltgdv = 14
        elif ltgdv <= 70:
            score_ltgdv = 8
        else:
            score_ltgdv = 0

        dev_score = score_gdv + score_cost + score_roe + score_ltgdv

        if dev_score >= 90:
            dev_verdict_label = "Exceptional Development"
        elif dev_score >= 75:
            dev_verdict_label = "Strong Viability"
        elif dev_score >= 60:
            dev_verdict_label = "Viable Scheme"
        elif dev_score >= 45:
            dev_verdict_label = "Marginal — Review Costs"
        else:
            dev_verdict_label = "Not Viable"

        dev_metrics = {
            'totalUnits': total_units,
            'totalGia': total_gia,
            'landPrice': round(land_price),
            'sdlt': round(sdlt_d),
            'legalPurchase': round(legal_purchase_d),
            'survey': round(survey_d),
            'totalAcquisition': round(total_acquisition_d),
            'baseBuildCost': round(base_build),
            'contingencyAmt': round(contingency_amt_d),
            'totalConstruction': round(total_construction),
            'professionalFees': round(prof_fees_amt),
            'cil': round(cil),
            's106': round(s106),
            'buildingRegs': round(building_regs),
            'planningObligations': round(planning_obligations),
            'totalDevCosts': round(total_dev_costs),
            'devLoan': round(dev_loan),
            'devEquity': round(dev_equity),
            'rolledInterest': round(rolled_interest),
            'arrangementFeeAmt': round(arrangement_fee_amt_d),
            'exitFeeAmt': round(exit_fee_amt_d),
            'monitoringSurveyor': round(monitoring),
            'totalFinance': round(total_finance),
            'sapEpcTotal': round(sap_epc_total_d),
            'partyWallCost': round(party_wall_d),
            'planningAppFee': round(planning_app_fee_d),
            'lenderValuationFee': round(lender_valuation_d),
            'salesOverrunInterest': round(sales_overrun_interest_d),
            'salesPeriodMonths': round(sales_period_mo_d, 1),
            'absorptionRatePerMonth': round(absorption_rate_d, 2),
            'vatApplicable': vat_applicable_d,
            'agentFeeAmt': round(agent_fee_amt_d),
            'salesLegal': round(sales_legal),
            'warrantyTotal': round(warranty_total),
            'marketing': round(marketing_with_show_home_d),
            'showHomeCost': round(show_home_cost_d),
            'totalExit': round(total_exit_d),
            'totalProjectCost': round(total_project_cost_d),
            'gdv': round(gdv),
            'grossProfit': round(gross_profit_d),
            'profitOnGdv': round(profit_on_gdv, 2),
            'profitOnCost': round(profit_on_cost, 2),
            'ltgdv': round(ltgdv, 2),
            'roe': round(roe, 2),
            'irr': round(irr_d, 2),
            'residualLandValue': round(rlv),
            'landPremium': round(land_premium),
            'profitGdvFlag': profit_gdv_flag,
            'profitCostFlag': profit_cost_flag,
            'ltgdvFlag': ltgdv_flag,
            'devScore': dev_score,
            'devVerdict': dev_verdict_label,
            'scoreBreakdown': {
                'profitOnGdv': score_gdv,
                'profitOnCost': score_cost,
                'returnOnEquity': score_roe,
                'ltgdv': score_ltgdv,
            },
            # Inputs echoed back for UI
            'buildCostPerM2': round(build_cost_per_m2, 2),
            'contingencyPct': round(contingency_pct_d * 100, 2),
            'profFeesPct': round(prof_fees_pct * 100, 2),
            'ltcPct': round(ltc_pct * 100, 2),
            'financeRatePct': round(finance_rate * 100, 2),
            'durationMonths': duration_months,
            'arrangementPct': round(arrangement_pct_d * 100, 2),
            'exitPct': round(exit_pct_d * 100, 2),
            'agentFeePct': round(agent_fee_pct_d * 100, 2),
        }

        # Merge frontend _devContext on top — SSOT: frontend authoritative.
        fe_dev = data.get('_devContext') or {}
        if isinstance(fe_dev, dict) and fe_dev:
            for k, v in fe_dev.items():
                if v is not None and k not in dev_metrics:
                    dev_metrics[k] = v

    # Determine verdict
    if deal_type == 'BTL':
        if gross_yield >= 6 and monthly_cashflow >= 200 and cash_on_cash >= 8:
            verdict = "PROCEED"
            risk_level = "LOW"
        elif gross_yield >= 5 and monthly_cashflow >= 100:
            verdict = "REVIEW"
            risk_level = "MEDIUM"
        else:
            verdict = "AVOID"
            risk_level = "HIGH"
    elif deal_type == 'HMO':
        if gross_yield >= 10 and monthly_cashflow >= 500:
            verdict = "PROCEED"
            risk_level = "MEDIUM"
        elif gross_yield >= 8:
            verdict = "REVIEW"
            risk_level = "MEDIUM"
        else:
            verdict = "AVOID"
            risk_level = "HIGH"
    elif deal_type == 'BRR':
        # BRRRR verdict factors:
        #   - brr_roi: post-refinance cashflow ROI on money left in deal
        #   - capital_recycled_pct: % of capital pulled out at refinance
        #     (frontend-authoritative; >=80% is the BRRRR gold standard)
        #   - money_left_in vs cash_invested: lower means more recyclable
        _brr_roi = brr_metrics.get('brr_roi', 0)
        _crp = brr_metrics.get('capital_recycled_pct', 0)
        _mle = brr_metrics.get('money_left_in', 999999)
        if (_brr_roi >= 20 and _mle <= cash_invested * 0.5) or _crp >= 80:
            verdict = "PROCEED"
            risk_level = "MEDIUM"
        elif _brr_roi >= 15 or _crp >= 50:
            verdict = "REVIEW"
            risk_level = "MEDIUM"
        else:
            verdict = "AVOID"
            risk_level = "HIGH"
    elif deal_type == 'FLIP':
        # Prefer the frontend's post-tax ROI / profit / strict-70 pass if the
        # Next.js engine supplied them (via flipComputed). Fall back to the
        # legacy pre-tax flip_roi gate for older clients.
        _post_roi = flip_metrics.get('postTaxROI', flip_metrics.get('flip_roi', 0))
        _post_profit = flip_metrics.get('postTaxProfit', flip_metrics.get('profit', 0))
        _strict70 = bool(flip_metrics.get('passesStrict70', False))
        if _post_roi >= 15 and _post_profit >= 15000 and _strict70:
            verdict = "PROCEED"
            risk_level = "LOW"
        elif _post_roi >= 10 and _post_profit >= 8000:
            verdict = "REVIEW"
            risk_level = "MEDIUM"
        else:
            verdict = "AVOID"
            risk_level = "HIGH"
    elif deal_type == 'R2SA':
        mp = r2sa_metrics.get('monthly_profit', 0)
        roi = r2sa_metrics.get('r2sa_roi', 0)
        ownership = r2sa_metrics.get('ownership_type', 'rent-to-sa')
        if ownership == 'own':
            # SA-Owned: ROI is against full cash invested (deposit + costs +
            # setup), so realistic targets are 8-15%, not 50%. Use cashflow
            # and ROI gates calibrated to ownership.
            if mp >= 800 and roi >= 12:
                verdict = "PROCEED"
                risk_level = "MEDIUM"  # SA carries seasonality + void risk
            elif mp >= 400 and roi >= 8:
                verdict = "REVIEW"
                risk_level = "MEDIUM"
            else:
                verdict = "AVOID"
                risk_level = "HIGH"
        else:
            # Rent-to-SA: ROI is against small setup costs (~£5k), so 50%+ is
            # the normal expectation; below 30% suggests the spread isn't there.
            if mp >= 500 and roi >= 50:
                verdict = "PROCEED"
                risk_level = "MEDIUM"  # subletting/void risk
            elif mp >= 200:
                verdict = "REVIEW"
                risk_level = "MEDIUM"
            else:
                verdict = "AVOID"
                risk_level = "HIGH"
    elif deal_type == 'DEV':
        # Development verdict — anchored on RICS profit-on-cost benchmarks
        # and lender LTGDV ceilings. Prefer Python dev_metrics; the merged
        # _devContext keeps Frontend authoritative when supplied.
        d_pog = dev_metrics.get('profitOnGdv', 0) or 0
        d_poc = dev_metrics.get('profitOnCost', 0) or 0
        d_ltgdv = dev_metrics.get('ltgdv', 100) or 100
        if d_poc >= 20 and d_pog >= 15 and d_ltgdv <= 70:
            verdict = "PROCEED"
            risk_level = "MEDIUM"  # development always carries delivery risk
        elif d_poc >= 15 and d_ltgdv <= 75:
            verdict = "REVIEW"
            risk_level = "MEDIUM"
        else:
            verdict = "AVOID"
            risk_level = "HIGH"
    else:
        verdict = "REVIEW"
        risk_level = "MEDIUM"
    
    # Generate analysis text
    strengths = []
    weaknesses = []
    
    if gross_yield >= 6:
        strengths.append(f"Strong gross yield of {gross_yield:.2f}% exceeds 6% target")
    else:
        weaknesses.append(f"Gross yield of {gross_yield:.2f}% is below 6% target")
    
    if monthly_cashflow >= 200:
        strengths.append(f"Healthy monthly cashflow of £{monthly_cashflow:.0f} provides good buffer")
    else:
        weaknesses.append(f"Monthly cashflow of £{monthly_cashflow:.0f} is below £200 target")
    
    if cash_on_cash >= 8:
        strengths.append(f"Cash-on-cash return of {cash_on_cash:.2f}% meets investment criteria")
    else:
        weaknesses.append(f"Cash-on-cash return of {cash_on_cash:.2f}% is below 8% target")
    
    # Calculate AI Deal Score (0-100).
    # For FLIP, the dealcheck-uk TS engine produces a 5-axis post-tax-aware
    # deal score (factors in CGT/CT, 70% MAO, post-tax ROI) and POSTs it as
    # flipComputed.dealScore. Prefer that — it's calibrated for FLIP-specific
    # metrics that calculate_deal_score's BTL-leaning rubric can't capture.
    fe_flip_score = flip_metrics.get('dealScore') if deal_type == 'FLIP' else None
    if fe_flip_score is not None:
        try:
            deal_score = max(0, min(100, int(round(float(fe_flip_score)))))
        except (TypeError, ValueError):
            deal_score = calculate_deal_score(
                deal_type, gross_yield, net_yield, monthly_cashflow,
                cash_on_cash, risk_level, brr_metrics, flip_metrics
            )
    else:
        deal_score = calculate_deal_score(
            deal_type, gross_yield, net_yield, monthly_cashflow,
            cash_on_cash, risk_level, brr_metrics, flip_metrics
        )
    
    # Generate 5-year projection
    # Inputs come from the request; defaults only when a field is absent.
    capital_growth_pct = max(0.0, min(_float_or(data.get('capitalGrowthRate'), DEFAULT_CAPITAL_GROWTH_PCT), 30.0))
    _rent_growth = _float_or(data.get('annualRentIncrease'), DEFAULT_RENT_GROWTH_PCT)
    _cost_growth = _float_or(data.get('annualCostGrowth'), DEFAULT_COST_GROWTH_PCT)
    _mortgage_type = 'repayment' if data.get('mortgageType') == 'repayment' else 'interest-only'
    _term_years = _float_or(data.get('mortgageTerm'), 25)
    _proj_value0 = purchase_price
    _proj_loan = loan_amount
    _proj_rate = interest_rate
    _proj_capital = cash_invested
    if deal_type == 'BRR' and arv > 0 and brr_metrics:
        # Project from the refinance: ARV, refinanced loan, refinance rate/term.
        _proj_value0 = arv
        _proj_loan = float(brr_metrics.get('refinance_amount', loan_amount) or 0)
        _proj_rate = _float_or(data.get('refinanceRate'), interest_rate)
        _term_years = _float_or(data.get('refinanceTermYears'), 25)
        _proj_capital = float(brr_metrics.get('money_left_in', cash_invested) or 0)
    # Year-1 income after voids; %-of-rent costs grow with rent, the rest
    # (the remainder of Flask's own year-1 costs) with cost inflation.
    _income_1 = annual_rent - void_costs
    _rent_linked = management_costs + (maintenance_costs if maintenance_pct > 0 else 0.0)
    _other_costs = max(0.0, _income_1 - net_annual_income - annual_mortgage - _rent_linked)
    # Payment: the front end's figure when it sent one (authoritative, and
    # already post-refinance for BRRRR); otherwise from the request's loan,
    # rate, term and mortgage type.
    if fe_metrics and fe_metrics.get('monthlyMortgagePayment') is not None:
        _proj_payment = float(fe_metrics['monthlyMortgagePayment'])
    else:
        _proj_payment = monthly_mortgage_payment(_proj_loan, _proj_rate, _term_years, _mortgage_type)
    _fixed_balance = None
    if purchase_type == 'bridging-loan' and bridging_loan_details:
        # A bridge with no refinance modelled: carry what is owed at exit.
        _fixed_balance = float(bridging_loan_details.get('total_repayment', loan_amount) or 0)
    five_year_projection = generate_5_year_projection(
        value0=_proj_value0,
        annual_income=_income_1,
        rent_linked_costs=_rent_linked,
        other_costs=_other_costs,
        loan=_proj_loan,
        annual_rate=_proj_rate,
        term_years=_term_years,
        mortgage_type=_mortgage_type,
        monthly_payment=_proj_payment,
        rent_growth_pct=_rent_growth,
        cost_growth_pct=_cost_growth,
        capital_growth_pct=capital_growth_pct,
        capital_invested=_proj_capital,
        fixed_balance=_fixed_balance,
    )
    
    # Get Article 4 info (AI-powered research as primary source)
    article_4_info = check_article_4(postcode)

    # Get accurate location info (AI-powered: country, region, full council name)
    location_info = get_location_from_ai(postcode)

    # Add deal-type-specific Article 4 guidance
    _a4_active = article_4_info.get('is_article_4', False)
    _a4_known  = article_4_info.get('known', True)
    _council   = article_4_info.get('council', 'your local council')

    if deal_type == 'HMO':
        if _a4_active:
            article_4_info['hmo_guidance'] = (
                'Planning Permission required to convert C3\u2192C4 (HMO). '
                'Full PP application fee: \u00a3234. '
                'Architect drawings + solicitor: typically \u00a31,500\u20133,000 total. '
                'Many councils in Article 4 zones refuse HMO applications \u2014 success is not guaranteed.'
            )
            article_4_info['social_housing_suggestion'] = (
                'C3\u2192C3b Social/Supported Housing: lease the property to a housing association or council '
                'instead of converting to HMO. No planning permission needed (stays within C3 class). '
                'Guaranteed rent: \u00a3500\u2013900/room/month from LA, 3\u20137-year lease terms, '
                'minimal voids, low management burden. Strong alternative in Article 4 areas.'
            )
        elif not _a4_known:
            article_4_info['hmo_guidance'] = (
                f'Article 4 status unconfirmed for this area \u2014 verify with {_council} before converting. '
                'If confirmed no Article 4: Mandatory HMO Licence required for 5+ occupants '
                '(\u00a3500\u20131,500 fee, 5-year term). If Article 4 applies: planning permission needed.'
            )
        else:
            article_4_info['hmo_guidance'] = (
                'No Article 4 \u2014 Permitted Development applies for C3\u2192C4 HMO (up to 6 unrelated people). '
                'Mandatory HMO Licence (5+ occupants): apply to local council, fee \u00a3500\u20131,500 (varies), '
                'valid 5 years. Property must meet HMO standards: fire doors (FD30s), interconnected smoke alarms, '
                'min room size 6.51 m\u00b2 per person, adequate kitchen/bathroom facilities. '
                'Check if Additional or Selective Licensing also applies in this ward.'
            )
    else:
        if _a4_active:
            article_4_info['advice'] = (
                'Article 4 in force \u2014 HMO conversion requires Planning Permission. '
                'Your chosen strategy (BTL/BRR/Flip/R2SA) is unaffected. '
                'If you later consider HMO: obtain planning permission first, or explore '
                'C3\u2192C3b social/supported housing as a high-yield alternative with no planning requirement.'
            )
        elif not _a4_known:
            article_4_info['advice'] = (
                f'Article 4 status unconfirmed \u2014 verify with {_council} if considering HMO in future.'
            )

    # Get strategy recommendations
    strategy_recommendations = get_strategy_recommendations(
        deal_type, gross_yield, cash_on_cash, monthly_cashflow, postcode,
        article_4_area=article_4_info['is_article_4']
    )
    
    # Property type detail (e.g. terraced, semi-detached, flat) for benchmark lookup
    property_type_detail = data.get('property_type', '')

    # Get refurb estimates
    property_type_for_refurb = data.get('property_type', 'terraced').lower()
    internal_area_raw = data.get('internal_area')
    internal_area = float(internal_area_raw) if internal_area_raw and validate_numeric(internal_area_raw, 10, 2000) else None
    refurb_estimates = get_refurb_estimate(postcode, property_type_for_refurb, bedrooms, internal_area or 85)

    # Determine which refurb level was selected by the user (condition-based)
    property_condition = sanitize_input(data.get('property_condition', ''), 30)
    condition_level_map = {
        'needs-works': 'heavy',
        'fair':        'medium',
        'good':        'light',
        'excellent':   'light',
    }
    selected_refurb_level = condition_level_map.get(property_condition, None)
    
    # Score visualization data
    score_breakdown = {
        'total': deal_score,
        'yield_score': min(30, max(0, (gross_yield / 8) * 30)) if gross_yield >= 6 else max(0, (gross_yield / 6) * 10),
        'cashflow_score': 25 if monthly_cashflow >= 300 else (20 if monthly_cashflow >= 200 else (15 if monthly_cashflow >= 100 else 5)),
        'coc_score': 25 if cash_on_cash >= 12 else (20 if cash_on_cash >= 10 else (15 if cash_on_cash >= 8 else (5 if cash_on_cash >= 4 else 0))),
        'net_yield_score': 15 if net_yield >= 5 else (10 if net_yield >= 4 else (5 if net_yield >= 2 else 0)),
        'risk_score': 5 if risk_level == 'LOW' else 0
    }

    # ── Regional benchmark comparison ─────────────────────────────────────────
    # gross_yield + monthly_cashflow now reflect the SSOT (frontend values
    # when supplied, Flask fallback otherwise) — no further override needed.
    print(f"[Benchmark] yield={gross_yield:.2f}% cashflow=£{monthly_cashflow:.0f}/mo "
          f"(source={'frontend' if fe_metrics else 'backend'})")
    regional_benchmark = compare_to_regional_benchmark(
        postcode, deal_type, gross_yield, monthly_cashflow
    )

    # ── Risk flag dashboard ───────────────────────────────────────────────────
    _ltv = (loan_amount / purchase_price * 100) if purchase_price > 0 else 0
    risk_flags = generate_risk_flags(
        deal_type=deal_type,
        gross_yield=gross_yield,
        net_yield=net_yield,
        monthly_cashflow=monthly_cashflow,
        cash_on_cash=cash_on_cash,
        risk_level=risk_level,
        loan_to_value=_ltv,
        interest_rate=interest_rate,
        monthly_rent=monthly_rent,
        monthly_mortgage=monthly_mortgage,
        purchase_price=purchase_price,
        loan_amount=loan_amount,
        mortgage_term_years=_term_years if deal_type != 'BRR' else _float_or(data.get('mortgageTerm'), 25),
        mortgage_type=_mortgage_type,
        brr_metrics=brr_metrics,
        flip_metrics=flip_metrics,
        r2sa_metrics=r2sa_metrics,
        article_4_active=article_4_info.get('is_article_4', False),
    )

    # Financial Breakdown (spreadsheet-style summary)
    _fb_total_money_in = purchase_price + stamp_duty + legal_fees + refurb_costs
    _fb_arv = arv if deal_type in ['BRR', 'FLIP'] else 0
    _fb_new_btl_mortgage = round(_fb_arv * 0.75, 0) if _fb_arv > 0 else 0
    _fb_new_monthly_mortgage = round((_fb_new_btl_mortgage * interest_rate / 100) / 12, 2) if _fb_new_btl_mortgage > 0 else round(monthly_mortgage, 2)
    _fb_monthly_mm = round(monthly_rent * 0.20, 2)
    _fb_monthly_cashflow = round(monthly_rent - _fb_new_monthly_mortgage - _fb_monthly_mm, 2)
    _fb_annual_cashflow = round(_fb_monthly_cashflow * 12, 0)
    _fb_money_left_in = round(_fb_total_money_in - _fb_new_btl_mortgage, 0) if _fb_arv > 0 else round(deposit_amount + stamp_duty + legal_fees + refurb_costs, 0)
    _fb_profit = round(_fb_arv - _fb_total_money_in, 0) if _fb_arv > 0 else 0
    _fb_roi = round((_fb_annual_cashflow / _fb_money_left_in * 100), 2) if _fb_money_left_in > 0 else 0
    _fb_flip_net_pct = round((_fb_profit / _fb_arv * 100), 2) if _fb_arv > 0 else 0
    _fb_ltv_pct = round((loan_amount / purchase_price * 100), 2) if purchase_price > 0 else 0

    financial_breakdown = {
        'price_offered': round(purchase_price, 0),
        'mortgage_pct': _fb_ltv_pct,
        'mortgage_amount': round(loan_amount, 0),
        'deposit': round(deposit_amount, 0),
        'stamp_duty': round(stamp_duty, 0),
        'legals': round(legal_fees, 0),
        'refurb_costs': round(refurb_costs, 0),
        'total_money_in': round(_fb_total_money_in, 0),
        'end_value': round(_fb_arv, 0),
        'new_mortgage_amount': _fb_new_btl_mortgage,
        'money_pulled_out': round(_fb_arv - _fb_new_btl_mortgage, 0) if _fb_arv > 0 else 0,
        'profit': _fb_profit,
        'money_left_in': _fb_money_left_in,
        'monthly_rent': round(monthly_rent, 2),
        'monthly_mortgage_new': _fb_new_monthly_mortgage,
        'monthly_mm': _fb_monthly_mm,
        'monthly_cashflow': _fb_monthly_cashflow,
        'annual_cashflow': _fb_annual_cashflow,
        'roi': _fb_roi,
        'flip_net_profit_pct': _fb_flip_net_pct,
        'interest_rate': interest_rate,
    }

    # Compile results
    results = {
        'deal_type': deal_type,
        'address': address,
        'postcode': postcode,
        'location': {
            'country': location_info.get('country', 'England'),
            'region': location_info.get('region', get_region_from_postcode(postcode)),
            'council': location_info.get('council', article_4_info.get('council', 'Local Council'))
        },
        'purchase_price': f"{purchase_price:,.0f}",
        'stamp_duty': f"{stamp_duty:,.0f}",
        'total_purchase_costs': f"{total_purchase_costs:,.0f}",
        'deposit_amount': f"{deposit_amount:,.0f}",
        'deposit_pct': f"{deposit_pct:.0f}",
        'loan_amount': f"{loan_amount:,.0f}",
        'interest_rate': f"{interest_rate:.1f}",
        'monthly_mortgage': f"{monthly_mortgage:.0f}",
        'monthly_rent': f"{monthly_rent:,.0f}",
        'annual_rent': f"{annual_rent:,.0f}",
        'total_annual_expenses': f"{total_annual_expenses:,.0f}",
        'net_annual_income': f"{net_annual_income:,.0f}",
        'monthly_cashflow': round(monthly_cashflow, 0),
        'gross_yield': f"{gross_yield:.2f}",
        'net_yield': f"{net_yield:.2f}",
        'cash_on_cash': f"{cash_on_cash:.2f}",
        'verdict': verdict,
        'risk_level': risk_level,
        'strengths': strengths,
        'weaknesses': weaknesses,
        'brr_metrics': brr_metrics,
        'flip_metrics': flip_metrics,
        'r2sa_metrics': r2sa_metrics,
        'dev_metrics': dev_metrics,
        'bridging_loan_details': bridging_loan_details,
        'purchase_type': purchase_type,
        'deal_score': deal_score,
        'deal_score_label': get_score_label(deal_score),
        'score_breakdown': score_breakdown,
        'five_year_projection': five_year_projection,
        'article_4': article_4_info,
        'strategy_recommendations': strategy_recommendations,
        'refurb_estimates': refurb_estimates,
        'selected_refurb_level': selected_refurb_level,
        'internal_area': internal_area,
        'analysis_date': datetime.now().strftime('%Y-%m-%d'),
        'regional_benchmark': regional_benchmark,
        'postcode_benchmark': get_benchmark_for_postcode(
            postcode, property_type_detail or 'all', bedrooms
        ),
        'risk_flags': risk_flags,
        'next_steps': [
            "Verify rental comparables in the area",
            "Get RICS survey (£400-600)",
            "Confirm mortgage availability",
            "Instruct solicitor for preliminary checks",
            "Arrange property viewing"
        ] if verdict == "PROCEED" else [
            "Review comparable sales in area",
            "Investigate why yield/cashflow is below target",
            "Consider negotiating purchase price",
            "Explore alternative strategies (HMO, BRR)",
            "Get professional opinion on achievable rent"
        ],
        'financial_breakdown': financial_breakdown,
        'refurb_costs': f"{refurb_costs:,.0f}",
        'legal_fees': f"{legal_fees:,.0f}",
    }
    
    return results


def get_region_from_postcode(postcode):
    """Get region name from postcode area"""
    area = postcode.split()[0] if ' ' in postcode else postcode[:3]
    area = area.upper()
    
    regions = {
        'M': 'Greater Manchester',
        'S': 'South Yorkshire',
        'L': 'Liverpool/Merseyside',
        'WA': 'Warrington/Cheshire',
        'WN': 'Wigan',
        'BL': 'Bolton',
        'OL': 'Oldham',
        'SK': 'Stockport',
        'BB': 'Blackburn',
        'PR': 'Preston',
        'CH': 'Chester',
        'CW': 'Crewe',
        'DE': 'Derbyshire',
        'ST': 'Stoke-on-Trent',
        'TF': 'Telford',
        'WR': 'Worcester',
        'B': 'Birmingham',
        'CV': 'Coventry',
        'LE': 'Leicester',
        'NG': 'Nottingham',
        'NG': 'Nottingham',
        'LS': 'Leeds',
        'BD': 'Bradford',
        'HD': 'Huddersfield',
        'HX': 'Halifax',
        'WF': 'Wakefield',
        'YO': 'York',
        'HG': 'Harrogate',
        'DL': 'Darlington',
        'TS': 'Teesside',
        'NE': 'Newcastle',
        'DH': 'Durham',
        'SR': 'Sunderland',
        'CA': 'Carlisle',
        'LA': 'Lancaster',
        'FY': 'Blackpool',
        'PR': 'Preston',
        'WN': 'Wigan',
        'CW': 'Crewe',
        'ST': 'Stoke',
        'DE': 'Derby',
        'LE': 'Leicester',
        'NG': 'Nottingham',
        'LN': 'Lincoln',
        'PE': 'Peterborough',
        'CB': 'Cambridge',
        'IP': 'Ipswich',
        'NR': 'Norwich',
        'CO': 'Colchester',
        'CM': 'Chelmsford',
        'SS': 'Southend',
        'RM': 'Romford',
        'IG': 'Ilford',
        'E': 'East London',
        'EC': 'City of London',
        'N': 'North London',
        'NW': 'North West London',
        'SE': 'South East London',
        'SW': 'South West London',
        'W': 'West London',
        'WC': 'Central London',
        'BR': 'Bromley',
        'CR': 'Croydon',
        'DA': 'Dartford',
        'EN': 'Enfield',
        'HA': 'Harrow',
        'HP': 'Hemel Hempstead',
        'KT': 'Kingston',
        'LU': 'Luton',
        'MK': 'Milton Keynes',
        'OX': 'Oxford',
        'RG': 'Reading',
        'RH': 'Redhill',
        'SL': 'Slough',
        'SM': 'Sutton',
        'TN': 'Tunbridge Wells',
        'TW': 'Twickenham',
        'UB': 'Uxbridge',
        'WD': 'Watford',
        'PO': 'Portsmouth',
        'SO': 'Southampton',
        'GU': 'Guildford',
        'BN': 'Brighton',
        'CT': 'Canterbury',
        'ME': 'Medway',
        'TN': 'Tunbridge Wells',
        'TR': 'Truro',
        'PL': 'Plymouth',
        'EX': 'Exeter',
        'TQ': 'Torquay',
        'TA': 'Taunton',
        'BA': 'Bath',
        'BS': 'Bristol',
        'CF': 'Cardiff',
        'NP': 'Newport',
        'GL': 'Gloucester',
        'SN': 'Swindon',
        'SP': 'Salisbury',
        'DT': 'Dorchester',
        'BH': 'Bournemouth',
    }
    
    return regions.get(area, 'England')


# ============================================================
# REGIONAL BENCHMARK DATABASE
# Median yields & cashflow by UK postcode area, sourced from
# Land Registry, Zoopla & Rightmove market reports (2024-25).
# Covers BTL, HMO and general investment benchmarks.
# ============================================================

REGIONAL_BENCHMARKS = {
    # --- Greater London ---
    'EC': {'region': 'City of London',       'btl_median_yield': 3.8, 'hmo_median_yield': 6.2, 'median_cashflow': -120, 'avg_price': 820000, 'rental_growth_pa': 4.5},
    'WC': {'region': 'Central London',       'btl_median_yield': 3.5, 'hmo_median_yield': 5.9, 'median_cashflow': -180, 'avg_price': 950000, 'rental_growth_pa': 4.2},
    'W':  {'region': 'West London',          'btl_median_yield': 3.6, 'hmo_median_yield': 6.0, 'median_cashflow': -150, 'avg_price': 880000, 'rental_growth_pa': 4.0},
    'SW': {'region': 'South West London',    'btl_median_yield': 3.7, 'hmo_median_yield': 6.1, 'median_cashflow': -100, 'avg_price': 750000, 'rental_growth_pa': 4.3},
    'SE': {'region': 'South East London',    'btl_median_yield': 4.2, 'hmo_median_yield': 6.8, 'median_cashflow':   50, 'avg_price': 560000, 'rental_growth_pa': 4.8},
    'E':  {'region': 'East London',          'btl_median_yield': 4.5, 'hmo_median_yield': 7.2, 'median_cashflow':   80, 'avg_price': 490000, 'rental_growth_pa': 5.0},
    'N':  {'region': 'North London',         'btl_median_yield': 3.9, 'hmo_median_yield': 6.3, 'median_cashflow':  -60, 'avg_price': 680000, 'rental_growth_pa': 4.1},
    'NW': {'region': 'North West London',    'btl_median_yield': 4.0, 'hmo_median_yield': 6.5, 'median_cashflow':  -30, 'avg_price': 650000, 'rental_growth_pa': 4.2},
    'BR': {'region': 'Bromley',              'btl_median_yield': 4.1, 'hmo_median_yield': 6.6, 'median_cashflow':   20, 'avg_price': 520000, 'rental_growth_pa': 4.0},
    'CR': {'region': 'Croydon',              'btl_median_yield': 4.4, 'hmo_median_yield': 7.0, 'median_cashflow':   90, 'avg_price': 440000, 'rental_growth_pa': 4.5},
    'DA': {'region': 'Dartford',             'btl_median_yield': 4.6, 'hmo_median_yield': 7.3, 'median_cashflow':  120, 'avg_price': 400000, 'rental_growth_pa': 4.2},
    'EN': {'region': 'Enfield',              'btl_median_yield': 4.1, 'hmo_median_yield': 6.7, 'median_cashflow':   30, 'avg_price': 490000, 'rental_growth_pa': 4.0},
    'HA': {'region': 'Harrow',               'btl_median_yield': 4.0, 'hmo_median_yield': 6.5, 'median_cashflow':   10, 'avg_price': 510000, 'rental_growth_pa': 4.0},
    'IG': {'region': 'Ilford',               'btl_median_yield': 4.6, 'hmo_median_yield': 7.4, 'median_cashflow':  130, 'avg_price': 430000, 'rental_growth_pa': 4.8},
    'KT': {'region': 'Kingston',             'btl_median_yield': 3.8, 'hmo_median_yield': 6.2, 'median_cashflow':  -80, 'avg_price': 600000, 'rental_growth_pa': 3.8},
    'RM': {'region': 'Romford',              'btl_median_yield': 4.7, 'hmo_median_yield': 7.5, 'median_cashflow':  150, 'avg_price': 400000, 'rental_growth_pa': 4.7},
    'SM': {'region': 'Sutton',               'btl_median_yield': 4.1, 'hmo_median_yield': 6.6, 'median_cashflow':   40, 'avg_price': 490000, 'rental_growth_pa': 4.0},
    'TW': {'region': 'Twickenham',           'btl_median_yield': 3.7, 'hmo_median_yield': 6.0, 'median_cashflow': -110, 'avg_price': 640000, 'rental_growth_pa': 3.8},
    'UB': {'region': 'Uxbridge',             'btl_median_yield': 4.2, 'hmo_median_yield': 6.8, 'median_cashflow':   60, 'avg_price': 470000, 'rental_growth_pa': 4.2},
    'WD': {'region': 'Watford',              'btl_median_yield': 4.3, 'hmo_median_yield': 7.0, 'median_cashflow':   80, 'avg_price': 450000, 'rental_growth_pa': 4.0},
    # --- Home Counties ---
    'AL': {'region': 'St Albans',            'btl_median_yield': 3.9, 'hmo_median_yield': 6.3, 'median_cashflow':  -50, 'avg_price': 580000, 'rental_growth_pa': 3.8},
    'CM': {'region': 'Chelmsford',           'btl_median_yield': 4.4, 'hmo_median_yield': 7.0, 'median_cashflow':  100, 'avg_price': 420000, 'rental_growth_pa': 4.2},
    'CO': {'region': 'Colchester',           'btl_median_yield': 4.6, 'hmo_median_yield': 7.3, 'median_cashflow':  130, 'avg_price': 390000, 'rental_growth_pa': 4.0},
    'CT': {'region': 'Canterbury',           'btl_median_yield': 5.0, 'hmo_median_yield': 7.8, 'median_cashflow':  180, 'avg_price': 360000, 'rental_growth_pa': 4.2},
    'GU': {'region': 'Guildford',            'btl_median_yield': 3.7, 'hmo_median_yield': 6.0, 'median_cashflow': -100, 'avg_price': 620000, 'rental_growth_pa': 3.5},
    'HP': {'region': 'Hemel Hempstead',      'btl_median_yield': 4.1, 'hmo_median_yield': 6.6, 'median_cashflow':   40, 'avg_price': 490000, 'rental_growth_pa': 3.8},
    'LU': {'region': 'Luton',                'btl_median_yield': 5.2, 'hmo_median_yield': 8.2, 'median_cashflow':  220, 'avg_price': 320000, 'rental_growth_pa': 4.5},
    'ME': {'region': 'Medway',               'btl_median_yield': 5.1, 'hmo_median_yield': 8.0, 'median_cashflow':  200, 'avg_price': 330000, 'rental_growth_pa': 4.3},
    'MK': {'region': 'Milton Keynes',        'btl_median_yield': 4.8, 'hmo_median_yield': 7.6, 'median_cashflow':  160, 'avg_price': 370000, 'rental_growth_pa': 4.0},
    'OX': {'region': 'Oxford',               'btl_median_yield': 4.2, 'hmo_median_yield': 7.2, 'median_cashflow':   50, 'avg_price': 510000, 'rental_growth_pa': 4.0},
    'RG': {'region': 'Reading',              'btl_median_yield': 4.3, 'hmo_median_yield': 7.0, 'median_cashflow':   80, 'avg_price': 450000, 'rental_growth_pa': 4.0},
    'RH': {'region': 'Redhill',              'btl_median_yield': 4.0, 'hmo_median_yield': 6.5, 'median_cashflow':   10, 'avg_price': 510000, 'rental_growth_pa': 3.8},
    'SL': {'region': 'Slough',               'btl_median_yield': 4.5, 'hmo_median_yield': 7.2, 'median_cashflow':  110, 'avg_price': 410000, 'rental_growth_pa': 4.5},
    'SS': {'region': 'Southend',             'btl_median_yield': 4.9, 'hmo_median_yield': 7.7, 'median_cashflow':  170, 'avg_price': 340000, 'rental_growth_pa': 4.3},
    'TN': {'region': 'Tunbridge Wells',      'btl_median_yield': 4.0, 'hmo_median_yield': 6.5, 'median_cashflow':   20, 'avg_price': 500000, 'rental_growth_pa': 3.8},
    # --- South East / South ---
    'BN': {'region': 'Brighton',             'btl_median_yield': 4.5, 'hmo_median_yield': 7.3, 'median_cashflow':  110, 'avg_price': 420000, 'rental_growth_pa': 4.5},
    'PO': {'region': 'Portsmouth',           'btl_median_yield': 5.0, 'hmo_median_yield': 8.0, 'median_cashflow':  190, 'avg_price': 310000, 'rental_growth_pa': 4.2},
    'SO': {'region': 'Southampton',          'btl_median_yield': 5.2, 'hmo_median_yield': 8.3, 'median_cashflow':  220, 'avg_price': 300000, 'rental_growth_pa': 4.3},
    'SP': {'region': 'Salisbury',            'btl_median_yield': 4.2, 'hmo_median_yield': 6.8, 'median_cashflow':   60, 'avg_price': 460000, 'rental_growth_pa': 3.8},
    'BH': {'region': 'Bournemouth',          'btl_median_yield': 4.6, 'hmo_median_yield': 7.4, 'median_cashflow':  130, 'avg_price': 380000, 'rental_growth_pa': 4.2},
    'DT': {'region': 'Dorchester',           'btl_median_yield': 4.4, 'hmo_median_yield': 7.0, 'median_cashflow':   90, 'avg_price': 380000, 'rental_growth_pa': 3.5},
    # --- South West ---
    'BA': {'region': 'Bath',                 'btl_median_yield': 4.5, 'hmo_median_yield': 7.5, 'median_cashflow':  110, 'avg_price': 430000, 'rental_growth_pa': 4.0},
    'BS': {'region': 'Bristol',              'btl_median_yield': 4.8, 'hmo_median_yield': 7.8, 'median_cashflow':  160, 'avg_price': 390000, 'rental_growth_pa': 4.5},
    'EX': {'region': 'Exeter',               'btl_median_yield': 4.9, 'hmo_median_yield': 7.8, 'median_cashflow':  170, 'avg_price': 360000, 'rental_growth_pa': 4.2},
    'PL': {'region': 'Plymouth',             'btl_median_yield': 5.5, 'hmo_median_yield': 8.8, 'median_cashflow':  260, 'avg_price': 270000, 'rental_growth_pa': 4.5},
    'TA': {'region': 'Taunton',              'btl_median_yield': 4.7, 'hmo_median_yield': 7.5, 'median_cashflow':  140, 'avg_price': 350000, 'rental_growth_pa': 3.8},
    'TQ': {'region': 'Torquay',              'btl_median_yield': 5.2, 'hmo_median_yield': 8.2, 'median_cashflow':  210, 'avg_price': 300000, 'rental_growth_pa': 4.0},
    'TR': {'region': 'Truro',                'btl_median_yield': 4.8, 'hmo_median_yield': 7.6, 'median_cashflow':  150, 'avg_price': 340000, 'rental_growth_pa': 3.8},
    # --- Midlands ---
    'B':  {'region': 'Birmingham',           'btl_median_yield': 5.8, 'hmo_median_yield': 9.5, 'median_cashflow':  290, 'avg_price': 260000, 'rental_growth_pa': 5.2},
    'CV': {'region': 'Coventry',             'btl_median_yield': 5.5, 'hmo_median_yield': 9.0, 'median_cashflow':  250, 'avg_price': 270000, 'rental_growth_pa': 5.0},
    'DE': {'region': 'Derby',                'btl_median_yield': 5.8, 'hmo_median_yield': 9.3, 'median_cashflow':  280, 'avg_price': 230000, 'rental_growth_pa': 4.8},
    'GL': {'region': 'Gloucester',           'btl_median_yield': 5.0, 'hmo_median_yield': 8.0, 'median_cashflow':  190, 'avg_price': 310000, 'rental_growth_pa': 4.2},
    'LE': {'region': 'Leicester',            'btl_median_yield': 6.0, 'hmo_median_yield': 9.8, 'median_cashflow':  310, 'avg_price': 225000, 'rental_growth_pa': 5.5},
    'LN': {'region': 'Lincoln',              'btl_median_yield': 6.2, 'hmo_median_yield': 9.8, 'median_cashflow':  320, 'avg_price': 195000, 'rental_growth_pa': 4.5},
    'NG': {'region': 'Nottingham',           'btl_median_yield': 6.5, 'hmo_median_yield': 10.5,'median_cashflow':  360, 'avg_price': 210000, 'rental_growth_pa': 5.8},
    'NN': {'region': 'Northampton',          'btl_median_yield': 5.5, 'hmo_median_yield': 8.8, 'median_cashflow':  250, 'avg_price': 265000, 'rental_growth_pa': 4.8},
    'SN': {'region': 'Swindon',              'btl_median_yield': 4.8, 'hmo_median_yield': 7.6, 'median_cashflow':  160, 'avg_price': 310000, 'rental_growth_pa': 4.0},
    'ST': {'region': 'Stoke-on-Trent',       'btl_median_yield': 7.0, 'hmo_median_yield': 11.0,'median_cashflow':  400, 'avg_price': 165000, 'rental_growth_pa': 5.0},
    'TF': {'region': 'Telford',              'btl_median_yield': 5.8, 'hmo_median_yield': 9.2, 'median_cashflow':  270, 'avg_price': 230000, 'rental_growth_pa': 4.5},
    'WR': {'region': 'Worcester',            'btl_median_yield': 5.2, 'hmo_median_yield': 8.5, 'median_cashflow':  220, 'avg_price': 280000, 'rental_growth_pa': 4.2},
    'WS': {'region': 'Walsall',              'btl_median_yield': 6.2, 'hmo_median_yield': 9.8, 'median_cashflow':  330, 'avg_price': 200000, 'rental_growth_pa': 5.2},
    'WV': {'region': 'Wolverhampton',        'btl_median_yield': 6.5, 'hmo_median_yield': 10.2,'median_cashflow':  360, 'avg_price': 190000, 'rental_growth_pa': 5.0},
    # --- Yorkshire ---
    'BD': {'region': 'Bradford',             'btl_median_yield': 7.2, 'hmo_median_yield': 11.5,'median_cashflow':  410, 'avg_price': 155000, 'rental_growth_pa': 5.5},
    'DN': {'region': 'Doncaster',            'btl_median_yield': 6.8, 'hmo_median_yield': 10.8,'median_cashflow':  370, 'avg_price': 170000, 'rental_growth_pa': 5.2},
    'HD': {'region': 'Huddersfield',         'btl_median_yield': 6.8, 'hmo_median_yield': 10.8,'median_cashflow':  370, 'avg_price': 185000, 'rental_growth_pa': 5.2},
    'HG': {'region': 'Harrogate',            'btl_median_yield': 4.5, 'hmo_median_yield': 7.2, 'median_cashflow':  100, 'avg_price': 440000, 'rental_growth_pa': 4.0},
    'HU': {'region': 'Hull',                 'btl_median_yield': 7.5, 'hmo_median_yield': 12.0,'median_cashflow':  440, 'avg_price': 145000, 'rental_growth_pa': 5.0},
    'HX': {'region': 'Halifax',              'btl_median_yield': 6.9, 'hmo_median_yield': 11.0,'median_cashflow':  380, 'avg_price': 175000, 'rental_growth_pa': 5.2},
    'LS': {'region': 'Leeds',                'btl_median_yield': 6.2, 'hmo_median_yield': 10.0,'median_cashflow':  320, 'avg_price': 225000, 'rental_growth_pa': 5.8},
    'S':  {'region': 'Sheffield',            'btl_median_yield': 6.5, 'hmo_median_yield': 10.5,'median_cashflow':  350, 'avg_price': 200000, 'rental_growth_pa': 5.5},
    'WF': {'region': 'Wakefield',            'btl_median_yield': 6.5, 'hmo_median_yield': 10.5,'median_cashflow':  350, 'avg_price': 190000, 'rental_growth_pa': 5.2},
    'YO': {'region': 'York',                 'btl_median_yield': 5.0, 'hmo_median_yield': 8.0, 'median_cashflow':  190, 'avg_price': 340000, 'rental_growth_pa': 4.5},
    # --- North West ---
    'BB': {'region': 'Blackburn',            'btl_median_yield': 7.0, 'hmo_median_yield': 11.2,'median_cashflow':  390, 'avg_price': 160000, 'rental_growth_pa': 5.0},
    'BL': {'region': 'Bolton',               'btl_median_yield': 6.5, 'hmo_median_yield': 10.5,'median_cashflow':  340, 'avg_price': 190000, 'rental_growth_pa': 5.2},
    'CH': {'region': 'Chester',              'btl_median_yield': 5.2, 'hmo_median_yield': 8.3, 'median_cashflow':  220, 'avg_price': 310000, 'rental_growth_pa': 4.5},
    'CW': {'region': 'Crewe',                'btl_median_yield': 5.8, 'hmo_median_yield': 9.3, 'median_cashflow':  270, 'avg_price': 235000, 'rental_growth_pa': 4.5},
    'FY': {'region': 'Blackpool',            'btl_median_yield': 7.5, 'hmo_median_yield': 12.0,'median_cashflow':  430, 'avg_price': 140000, 'rental_growth_pa': 4.8},
    'L':  {'region': 'Liverpool',            'btl_median_yield': 7.0, 'hmo_median_yield': 11.2,'median_cashflow':  390, 'avg_price': 180000, 'rental_growth_pa': 5.5},
    'LA': {'region': 'Lancaster',            'btl_median_yield': 5.8, 'hmo_median_yield': 9.5, 'median_cashflow':  270, 'avg_price': 235000, 'rental_growth_pa': 4.5},
    'M':  {'region': 'Manchester',           'btl_median_yield': 6.8, 'hmo_median_yield': 11.0,'median_cashflow':  370, 'avg_price': 220000, 'rental_growth_pa': 6.0},
    'OL': {'region': 'Oldham',               'btl_median_yield': 7.0, 'hmo_median_yield': 11.2,'median_cashflow':  390, 'avg_price': 165000, 'rental_growth_pa': 5.5},
    'PR': {'region': 'Preston',              'btl_median_yield': 6.5, 'hmo_median_yield': 10.5,'median_cashflow':  340, 'avg_price': 185000, 'rental_growth_pa': 5.0},
    'SK': {'region': 'Stockport',            'btl_median_yield': 5.5, 'hmo_median_yield': 8.8, 'median_cashflow':  240, 'avg_price': 285000, 'rental_growth_pa': 4.8},
    'WA': {'region': 'Warrington',           'btl_median_yield': 5.8, 'hmo_median_yield': 9.3, 'median_cashflow':  270, 'avg_price': 235000, 'rental_growth_pa': 4.8},
    'WN': {'region': 'Wigan',                'btl_median_yield': 6.5, 'hmo_median_yield': 10.5,'median_cashflow':  340, 'avg_price': 185000, 'rental_growth_pa': 5.0},
    # --- North East ---
    'CA': {'region': 'Carlisle',             'btl_median_yield': 6.5, 'hmo_median_yield': 10.2,'median_cashflow':  330, 'avg_price': 180000, 'rental_growth_pa': 4.5},
    'DH': {'region': 'Durham',               'btl_median_yield': 6.8, 'hmo_median_yield': 10.8,'median_cashflow':  360, 'avg_price': 175000, 'rental_growth_pa': 4.8},
    'DL': {'region': 'Darlington',           'btl_median_yield': 6.5, 'hmo_median_yield': 10.5,'median_cashflow':  340, 'avg_price': 180000, 'rental_growth_pa': 4.5},
    'NE': {'region': 'Newcastle',            'btl_median_yield': 7.0, 'hmo_median_yield': 11.2,'median_cashflow':  390, 'avg_price': 180000, 'rental_growth_pa': 5.2},
    'SR': {'region': 'Sunderland',           'btl_median_yield': 7.5, 'hmo_median_yield': 12.0,'median_cashflow':  430, 'avg_price': 155000, 'rental_growth_pa': 5.0},
    'TS': {'region': 'Teesside',             'btl_median_yield': 7.2, 'hmo_median_yield': 11.5,'median_cashflow':  410, 'avg_price': 155000, 'rental_growth_pa': 5.0},
    # --- East / East Midlands ---
    'CB': {'region': 'Cambridge',            'btl_median_yield': 4.5, 'hmo_median_yield': 7.5, 'median_cashflow':  110, 'avg_price': 490000, 'rental_growth_pa': 4.5},
    'IP': {'region': 'Ipswich',              'btl_median_yield': 5.0, 'hmo_median_yield': 8.0, 'median_cashflow':  180, 'avg_price': 320000, 'rental_growth_pa': 4.2},
    'NR': {'region': 'Norwich',              'btl_median_yield': 5.2, 'hmo_median_yield': 8.3, 'median_cashflow':  210, 'avg_price': 300000, 'rental_growth_pa': 4.2},
    'PE': {'region': 'Peterborough',         'btl_median_yield': 5.5, 'hmo_median_yield': 8.8, 'median_cashflow':  250, 'avg_price': 270000, 'rental_growth_pa': 4.8},
    # --- Wales ---
    'CF': {'region': 'Cardiff',              'btl_median_yield': 5.5, 'hmo_median_yield': 9.0, 'median_cashflow':  250, 'avg_price': 280000, 'rental_growth_pa': 4.8},
    'LD': {'region': 'Llandrindod Wells',    'btl_median_yield': 5.8, 'hmo_median_yield': 9.3, 'median_cashflow':  270, 'avg_price': 220000, 'rental_growth_pa': 3.8},
    'LL': {'region': 'North Wales',          'btl_median_yield': 5.5, 'hmo_median_yield': 9.0, 'median_cashflow':  240, 'avg_price': 230000, 'rental_growth_pa': 4.0},
    'NP': {'region': 'Newport',              'btl_median_yield': 5.8, 'hmo_median_yield': 9.3, 'median_cashflow':  270, 'avg_price': 240000, 'rental_growth_pa': 4.5},
    'SA': {'region': 'Swansea',              'btl_median_yield': 5.8, 'hmo_median_yield': 9.3, 'median_cashflow':  270, 'avg_price': 225000, 'rental_growth_pa': 4.5},
    'SY': {'region': 'Shrewsbury/Mid Wales', 'btl_median_yield': 5.5, 'hmo_median_yield': 8.8, 'median_cashflow':  240, 'avg_price': 240000, 'rental_growth_pa': 4.0},
    # --- Scotland ---
    'AB': {'region': 'Aberdeen',             'btl_median_yield': 7.2, 'hmo_median_yield': 11.5,'median_cashflow':  400, 'avg_price': 190000, 'rental_growth_pa': 4.5},
    'DD': {'region': 'Dundee',               'btl_median_yield': 7.5, 'hmo_median_yield': 12.0,'median_cashflow':  420, 'avg_price': 165000, 'rental_growth_pa': 5.0},
    'EH': {'region': 'Edinburgh',            'btl_median_yield': 5.5, 'hmo_median_yield': 9.0, 'median_cashflow':  250, 'avg_price': 320000, 'rental_growth_pa': 5.5},
    'FK': {'region': 'Falkirk/Stirling',     'btl_median_yield': 6.8, 'hmo_median_yield': 10.8,'median_cashflow':  360, 'avg_price': 185000, 'rental_growth_pa': 4.8},
    'G':  {'region': 'Glasgow',              'btl_median_yield': 6.5, 'hmo_median_yield': 10.5,'median_cashflow':  340, 'avg_price': 195000, 'rental_growth_pa': 5.5},
    'KA': {'region': 'Kilmarnock/Ayrshire',  'btl_median_yield': 7.2, 'hmo_median_yield': 11.5,'median_cashflow':  400, 'avg_price': 155000, 'rental_growth_pa': 4.5},
    'KY': {'region': 'Kirkcaldy/Fife',       'btl_median_yield': 7.0, 'hmo_median_yield': 11.2,'median_cashflow':  380, 'avg_price': 165000, 'rental_growth_pa': 4.8},
    'ML': {'region': 'Motherwell/Lanark',    'btl_median_yield': 7.2, 'hmo_median_yield': 11.5,'median_cashflow':  400, 'avg_price': 155000, 'rental_growth_pa': 4.8},
    'PA': {'region': 'Paisley',              'btl_median_yield': 7.0, 'hmo_median_yield': 11.2,'median_cashflow':  380, 'avg_price': 160000, 'rental_growth_pa': 5.0},
    'PH': {'region': 'Perth',                'btl_median_yield': 6.5, 'hmo_median_yield': 10.5,'median_cashflow':  340, 'avg_price': 190000, 'rental_growth_pa': 4.5},
}

# National fallback benchmark
_NATIONAL_FALLBACK = {
    'region': 'England & Wales',
    'btl_median_yield': 5.5,
    'hmo_median_yield': 9.0,
    'median_cashflow': 240,
    'avg_price': 310000,
    'rental_growth_pa': 4.5
}


def get_regional_benchmark(postcode: str, deal_type: str = 'BTL') -> dict:
    """
    Return regional benchmark metrics for a given postcode and deal type.
    Looks up the postcode prefix (e.g. 'M', 'LS', 'SW') in REGIONAL_BENCHMARKS.
    Falls back to national averages if postcode area is not found.

    Returns a dict with:
        region, median_yield, median_cashflow, avg_price,
        rental_growth_pa, data_source
    """
    if not postcode:
        bench = _NATIONAL_FALLBACK.copy()
        bench['data_source'] = 'National average (no postcode)'
        bench['median_yield'] = bench['btl_median_yield']
        return bench

    area = postcode.strip().upper().split()[0] if ' ' in postcode else postcode.strip().upper()

    # Try exact match first (e.g. 'LS', 'SW', 'NW', 'M1')
    bench = REGIONAL_BENCHMARKS.get(area)

    # Try two-character alpha prefix (e.g. 'LS' from 'LS1', 'SW' from 'SW1A')
    if not bench:
        alpha_prefix_2 = ''.join(c for c in area if c.isalpha())[:2]
        bench = REGIONAL_BENCHMARKS.get(alpha_prefix_2)

    # Try single-character alpha prefix (e.g. 'M', 'L', 'B', 'S')
    if not bench:
        alpha_prefix_1 = ''.join(c for c in area if c.isalpha())[:1]
        bench = REGIONAL_BENCHMARKS.get(alpha_prefix_1)

    # National fallback
    if not bench:
        bench = _NATIONAL_FALLBACK.copy()
        bench['data_source'] = 'National average (postcode area not in database)'
    else:
        bench = bench.copy()
        bench['data_source'] = 'Metusa Proprietary Regional Database'

    # Select yield metric based on deal type
    if deal_type == 'HMO':
        bench['median_yield'] = bench['hmo_median_yield']
        bench['yield_label'] = 'HMO Median Gross Yield'
    else:
        bench['median_yield'] = bench['btl_median_yield']
        bench['yield_label'] = 'BTL Median Gross Yield'

    return bench


def compare_to_regional_benchmark(postcode: str, deal_type: str,
                                   deal_gross_yield: float,
                                   deal_monthly_cashflow: float) -> dict:
    """
    Compare deal metrics against the regional benchmark database.
    First tries real data from postcode_benchmarks (Supabase), then
    falls back to the hardcoded REGIONAL_BENCHMARKS dictionary.
    """
    bench = get_regional_benchmark(postcode, deal_type)

    median_yield = bench['median_yield']
    median_cashflow = bench['median_cashflow']
    data_source = bench['data_source']

    # Try to override with real database data from postcode_benchmarks
    try:
        db_bench = get_benchmark_for_postcode(postcode, 'all', None)
        if db_bench:
            # Use gross_yield_median if available
            db_yield = None
            if db_bench.get('gross_yield_median'):
                db_yield = float(db_bench['gross_yield_median'])
            elif db_bench.get('median_monthly_rent') and db_bench.get('median_sold_price'):
                rent = float(db_bench['median_monthly_rent'])
                price = float(db_bench['median_sold_price'])
                if price > 0:
                    db_yield = round((rent * 12) / price * 100, 2)

            if db_yield is not None:
                median_yield = db_yield
                data_source = 'Government data: Land Registry + VOA'
    except Exception:
        pass  # Fall back to hardcoded

    yield_diff = round(deal_gross_yield - median_yield, 2)
    cashflow_diff = round(deal_monthly_cashflow - median_cashflow, 0)

    # Percentile estimation: assume normal-ish distribution around the median
    # Yield std dev ~1.5pp for most UK areas, cashflow std dev ~£150/mo
    import math

    def _normal_cdf(x, mean, std):
        """Approximate normal CDF using error function."""
        if std <= 0:
            return 50.0
        z = (x - mean) / (std * math.sqrt(2))
        return round(50.0 * (1.0 + math.erf(z)), 1)

    yield_percentile = _normal_cdf(deal_gross_yield, median_yield, 1.5)
    cashflow_percentile = _normal_cdf(deal_monthly_cashflow, median_cashflow, 160)

    # Clamp percentiles to 1-99
    yield_percentile = max(1.0, min(99.0, yield_percentile))
    cashflow_percentile = max(1.0, min(99.0, cashflow_percentile))

    def _label(diff, unit='%'):
        if abs(diff) < 0.05 and unit == '%':
            return 'In line with regional median'
        if abs(diff) < 5 and unit == '£':
            return 'In line with regional average'
        direction = 'above' if diff > 0 else 'below'
        return f"{abs(diff)}{unit} {direction} regional {'median' if unit == '%' else 'average'}"

    return {
        'region_name': bench['region'],
        'postcode_area': postcode.strip().upper().split()[0] if postcode else 'N/A',
        'data_source': data_source,
        # Yield comparison
        'regional_median_yield': median_yield,
        'your_yield': round(deal_gross_yield, 2),
        'yield_difference': yield_diff,
        'yield_vs_median_label': _label(yield_diff, '%'),
        'yield_percentile': yield_percentile,
        # Cashflow comparison
        'regional_avg_cashflow': median_cashflow,
        'your_cashflow': round(deal_monthly_cashflow, 0),
        'cashflow_difference': cashflow_diff,
        'cashflow_vs_avg_label': _label(cashflow_diff, '£'),
        'cashflow_percentile': cashflow_percentile,
        # Summary
        'summary': (
            f"This deal's {deal_gross_yield:.1f}% yield ranks in the "
            f"top {100 - yield_percentile:.0f}% of {bench['region']} deals "
            f"and its £{deal_monthly_cashflow:,.0f}/mo cashflow beats "
            f"{cashflow_percentile:.0f}% of comparable properties in this area."
            if yield_diff >= 0 and cashflow_diff >= 0
            else f"This deal's yield and cashflow are "
                 f"{'above' if yield_diff >= 0 else 'below'} and "
                 f"{'above' if cashflow_diff >= 0 else 'below'} "
                 f"the {bench['region']} regional benchmarks respectively."
        )
    }


# ── Supabase Benchmark Database Lookup ────────────────────────────────────

def get_benchmark_for_postcode(postcode: str, property_type: str = 'all', bedrooms: int = None):
    """
    Look up postcode-district-level benchmarks from the Metalyzi Benchmark Database
    (postcode_benchmarks table in Supabase).

    Fallback chain:
      1. Exact match: district + property_type + bedrooms
      2. Same district + property_type + bedrooms=null (all beds)
      3. Same district + property_type='all' + bedrooms=null
      4. Nearest matching district (same first 1-2 letters)
      5. None (no data available)

    Returns a dict with benchmark fields, or None if no data found.
    """
    if not _SUPABASE_URL or not _SUPABASE_KEY or not postcode:
        return None

    district = postcode.strip().upper().split()[0] if ' ' in postcode else postcode.strip().upper()
    if not district:
        return None

    # Normalize property type
    pt = (property_type or 'all').lower().strip()
    if pt not in ('terraced', 'semi-detached', 'detached', 'flat', 'all'):
        pt = 'all'

    headers = {k: v for k, v in _sb_headers().items() if k != 'Prefer'}

    def _query_benchmark(dist, ptype, beds):
        """Query Supabase for a specific benchmark record."""
        params = {
            'postcode_district': f'eq.{dist}',
            'property_type': f'eq.{ptype}',
            'select': '*',
            'limit': '1',
            'order': 'last_updated.desc',
        }
        if beds is not None:
            params['bedrooms'] = f'eq.{beds}'
        else:
            params['bedrooms'] = 'is.null'

        try:
            resp = requests.get(
                f'{_SUPABASE_URL}/rest/v1/postcode_benchmarks',
                params=params,
                headers=headers,
                timeout=5,
            )
            if resp.status_code == 200:
                rows = resp.json()
                if rows:
                    return rows[0]
        except Exception as e:
            app.logger.warning(f'[Benchmark] query error: {e}')
        return None

    # Attempt 1: exact match
    result = _query_benchmark(district, pt, bedrooms)
    if result:
        result['_match'] = 'exact'
        return result

    # Attempt 2: same district + type, all bedrooms
    if bedrooms is not None:
        result = _query_benchmark(district, pt, None)
        if result:
            result['_match'] = 'district+type'
            return result

    # Attempt 3: same district, all types, all bedrooms
    if pt != 'all':
        result = _query_benchmark(district, 'all', None)
        if result:
            result['_match'] = 'district-only'
            return result

    # Attempt 4: neighbouring district (same letter prefix)
    alpha_prefix = ''.join(c for c in district if c.isalpha())
    if alpha_prefix:
        try:
            resp = requests.get(
                f'{_SUPABASE_URL}/rest/v1/postcode_benchmarks',
                params={
                    'postcode_district': f'like.{alpha_prefix}%',
                    'property_type': 'eq.all',
                    'bedrooms': 'is.null',
                    'select': '*',
                    'limit': '1',
                    'order': 'transaction_count_12m.desc.nullslast',
                },
                headers=headers,
                timeout=5,
            )
            if resp.status_code == 200:
                rows = resp.json()
                if rows:
                    rows[0]['_match'] = f'nearest-{rows[0]["postcode_district"]}'
                    return rows[0]
        except Exception:
            pass

    return None


def format_benchmark_context(benchmark: dict, deal_gross_yield: float = None, purchase_price: float = None) -> str:
    """
    Format benchmark data into a text block for the AI prompt.
    Returns a string ready to insert into the prompt.
    """
    if not benchmark:
        return "\nBENCHMARK DATA: Not available for this postcode district. Provide analysis based on deal figures only without benchmark comparison."

    district = benchmark.get('postcode_district', '?')
    match_type = benchmark.get('_match', 'unknown')

    lines = [f"\nBENCHMARK DATA FOR {district} (source: Metalyzi Benchmark Database, match: {match_type}):"]

    med_yield = benchmark.get('gross_yield_median')
    if med_yield:
        lines.append(f"- Median gross yield in {district}: {med_yield}%")
        if deal_gross_yield is not None:
            if deal_gross_yield > float(med_yield) * 1.1:
                lines.append(f"  → This deal's yield ({deal_gross_yield:.1f}%) is ABOVE the district median — attractive")
            elif deal_gross_yield < float(med_yield) * 0.9:
                lines.append(f"  → This deal's yield ({deal_gross_yield:.1f}%) is BELOW the district median — needs justification")
            else:
                lines.append(f"  → This deal's yield ({deal_gross_yield:.1f}%) is IN LINE with the district median")

    med_price = benchmark.get('median_sold_price')
    if med_price:
        lines.append(f"- Median sold price in {district}: £{float(med_price):,.0f}")
        if purchase_price:
            diff_pct = ((purchase_price - float(med_price)) / float(med_price)) * 100
            lines.append(f"  → Purchase price is {diff_pct:+.1f}% vs district median")

    med_rent = benchmark.get('median_monthly_rent')
    if med_rent:
        lines.append(f"- Median monthly rent: £{float(med_rent):,.0f} pcm")

    lq_rent = benchmark.get('lower_quartile_rent')
    uq_rent = benchmark.get('upper_quartile_rent')
    if lq_rent and uq_rent:
        lines.append(f"- Rent range (LQ–UQ): £{float(lq_rent):,.0f}–£{float(uq_rent):,.0f} pcm")

    void = benchmark.get('void_rate_pct')
    if void:
        lines.append(f"- Typical void rate: {void}%")

    growth = benchmark.get('price_growth_5yr_pct')
    if growth:
        lines.append(f"- 5-year price growth: {growth}% per annum")

    txn_count = benchmark.get('transaction_count_12m')
    if txn_count:
        lines.append(f"- Transaction volume (12 months): {txn_count} sales")
        if int(txn_count) < 20:
            lines.append("  → Low transaction volume — limited data confidence")

    return '\n'.join(lines)


def generate_risk_flags(deal_type: str, gross_yield: float, net_yield: float,
                        monthly_cashflow: float, cash_on_cash: float,
                        risk_level: str, loan_to_value: float,
                        interest_rate: float, monthly_rent: float,
                        monthly_mortgage: float, purchase_price: float,
                        brr_metrics: dict = None, flip_metrics: dict = None,
                        r2sa_metrics: dict = None,
                        article_4_active: bool = False,
                        loan_amount: float = None,
                        mortgage_term_years: float = 25,
                        mortgage_type: str = 'interest-only') -> list:
    """
    Generate colour-coded risk flag cards with severity levels.
    Each flag is a dict with:
        id, name, severity ('HIGH'|'MEDIUM'|'LOW'), color ('red'|'amber'|'green'),
        description, mitigation
    Flags are sorted highest severity first.
    """
    flags = []

    # ── 1. Leverage Risk ──────────────────────────────────────────────────────
    if loan_to_value >= 80:
        flags.append({
            'id': 'leverage_risk',
            'name': 'Leverage Risk',
            'severity': 'HIGH',
            'color': 'red',
            'icon': 'alert-triangle',
            'description': (
                f"LTV of {loan_to_value:.0f}% means a modest 15-20% fall in property value "
                "would put you in negative equity. High leverage amplifies both gains and losses."
            ),
            'mitigation': 'Consider increasing deposit to reduce LTV below 75%, or build an equity buffer via refurb before refinancing.',
        })
    elif loan_to_value >= 70:
        flags.append({
            'id': 'leverage_risk',
            'name': 'Leverage Risk',
            'severity': 'MEDIUM',
            'color': 'amber',
            'icon': 'alert-triangle',
            'description': (
                f"LTV of {loan_to_value:.0f}% is manageable but leaves limited equity buffer. "
                "A 25% correction in prices could erode equity significantly."
            ),
            'mitigation': 'Stress-test your numbers at a 20% price fall. Ensure rent covers mortgage at rates 3% higher than current.',
        })

    # ── 2. Interest Rate / Stress Test Risk ───────────────────────────────────
    # Until the lender stress module (P2-03) lands: the user's ENTERED rate
    # plus 3 percentage points, re-pricing the actual loan and mortgage type.
    stressed_rate = interest_rate + 3.0
    if monthly_mortgage > 0:
        if loan_amount and loan_amount > 0:
            # Price both rates the same way so the difference is the rate rise only.
            payment_now = monthly_mortgage_payment(
                loan_amount, interest_rate, mortgage_term_years, mortgage_type)
            payment_stressed = monthly_mortgage_payment(
                loan_amount, stressed_rate, mortgage_term_years, mortgage_type)
            stressed_cashflow = monthly_cashflow - (payment_stressed - payment_now)
        else:
            stressed_mortgage = monthly_mortgage * (stressed_rate / interest_rate) if interest_rate > 0 else monthly_mortgage * 1.5
            stressed_cashflow = monthly_cashflow - (stressed_mortgage - monthly_mortgage)
    else:
        stressed_cashflow = monthly_cashflow

    if stressed_cashflow < -200:
        flags.append({
            'id': 'rate_risk',
            'name': 'Interest Rate Risk',
            'severity': 'HIGH',
            'color': 'red',
            'icon': 'trending-up',
            'description': (
                f"At your entered rate plus 3 percentage points ({stressed_rate:.1f}%), monthly cashflow would fall to "
                f"£{stressed_cashflow:,.0f} — significantly negative. "
                "This deal is highly sensitive to rising mortgage rates."
            ),
            'mitigation': 'Consider a 5-year fixed rate product to lock in current rates. Ensure rent can absorb at least a 2% rate rise.',
        })
    elif stressed_cashflow < 0:
        flags.append({
            'id': 'rate_risk',
            'name': 'Interest Rate Risk',
            'severity': 'MEDIUM',
            'color': 'amber',
            'icon': 'trending-up',
            'description': (
                f"At your entered rate plus 3 percentage points ({stressed_rate:.1f}%), cashflow turns negative (£{stressed_cashflow:,.0f}/mo). "
                "Lenders typically stress-test at current rate +3%."
            ),
            'mitigation': 'Fix the mortgage rate for 2-5 years. Negotiate a higher rent or reduce purchase price to create headroom.',
        })

    # ── 3. Yield Compression Risk ─────────────────────────────────────────────
    if gross_yield < 4.5:
        flags.append({
            'id': 'yield_compression',
            'name': 'Yield Compression',
            'severity': 'HIGH',
            'color': 'red',
            'icon': 'trending-down',
            'description': (
                f"Gross yield of {gross_yield:.1f}% is well below the 5%+ minimum investors typically require. "
                "In a rising-rate environment, low-yield property is the first to see demand fall."
            ),
            'mitigation': 'Renegotiate the purchase price, explore HMO/R2SA conversion, or target higher-yielding areas.',
        })
    elif gross_yield < 5.5:
        flags.append({
            'id': 'yield_compression',
            'name': 'Yield Compression',
            'severity': 'MEDIUM',
            'color': 'amber',
            'icon': 'trending-down',
            'description': (
                f"Gross yield of {gross_yield:.1f}% is below the preferred 6% threshold. "
                "Any drop in rent or rise in costs will quickly erode profitability."
            ),
            'mitigation': 'Achieve maximum achievable rent. Consider furnished lettings to justify a premium.',
        })

    # ── 4. Cash Flow Cliff ────────────────────────────────────────────────────
    if monthly_cashflow < 0:
        flags.append({
            'id': 'cashflow_cliff',
            'name': 'Cash Flow Cliff',
            'severity': 'HIGH',
            'color': 'red',
            'icon': 'dollar-sign',
            'description': (
                f"Monthly cashflow is negative (£{monthly_cashflow:,.0f}/mo). "
                "You will be topping up from personal income every month. "
                "Any void period or unexpected repair will compound this loss."
            ),
            'mitigation': 'Do not proceed without a minimum 6-month cash reserve (£5,000+). Re-examine the purchase price and financing structure.',
        })
    elif monthly_cashflow < 100:
        flags.append({
            'id': 'cashflow_cliff',
            'name': 'Cash Flow Cliff',
            'severity': 'HIGH',
            'color': 'red',
            'icon': 'dollar-sign',
            'description': (
                f"Cashflow of £{monthly_cashflow:,.0f}/mo provides virtually no buffer. "
                "A single void month or boiler replacement will wipe out 6+ months of profit."
            ),
            'mitigation': 'Target at least £200/mo cashflow. Consider interest-only mortgage if not already used, or negotiate a lower purchase price.',
        })
    elif monthly_cashflow < 200:
        flags.append({
            'id': 'cashflow_cliff',
            'name': 'Cash Flow Cliff',
            'severity': 'MEDIUM',
            'color': 'amber',
            'icon': 'dollar-sign',
            'description': (
                f"Cashflow of £{monthly_cashflow:,.0f}/mo is thin. "
                "Void periods, rent arrears, or maintenance could make this deal loss-making."
            ),
            'mitigation': 'Maintain a £3,000 cash reserve per property. Review management fee and maintenance budget assumptions.',
        })

    # ── 5. Void / Vacancy Risk ────────────────────────────────────────────────
    if monthly_rent > 0:
        void_break_even_weeks = (monthly_cashflow / (monthly_rent / 4.33)) if monthly_cashflow > 0 else 0
    else:
        void_break_even_weeks = 0

    if monthly_cashflow > 0 and void_break_even_weeks < 3:
        flags.append({
            'id': 'void_risk',
            'name': 'Void Period Vulnerability',
            'severity': 'HIGH',
            'color': 'red',
            'icon': 'home',
            'description': (
                f"Just {void_break_even_weeks:.1f} weeks of void will wipe out a full month's profit. "
                "National average void period is 3-4 weeks per year."
            ),
            'mitigation': 'Price rent competitively to minimise voids. Use a tenant find agent to fill quickly. Hold a maintenance float.',
        })

    # ── 6. Article 4 / Planning Risk ─────────────────────────────────────────
    if article_4_active and deal_type == 'HMO':
        flags.append({
            'id': 'planning_risk',
            'name': 'Article 4 Planning Risk',
            'severity': 'HIGH',
            'color': 'red',
            'icon': 'file-text',
            'description': (
                "This area has an Article 4 Direction — converting to HMO requires Full Planning Permission. "
                "Many councils in Article 4 zones routinely refuse HMO applications. "
                "There is no guarantee of approval."
            ),
            'mitigation': 'Consult the local planning authority before purchasing. Consider C3→C3b social/supported housing as a compliant alternative.',
        })

    # ── 7. BRR Equity Risk ────────────────────────────────────────────────────
    if deal_type == 'BRR' and brr_metrics:
        money_left_in = brr_metrics.get('money_left_in', 0)
        brr_roi = brr_metrics.get('brr_roi', 0)
        if money_left_in > 50000:
            flags.append({
                'id': 'brr_equity_risk',
                'name': 'BRR Capital Trap',
                'severity': 'HIGH',
                'color': 'red',
                'icon': 'lock',
                'description': (
                    f"£{money_left_in:,.0f} remains trapped in the property post-refinance. "
                    "The BRR model requires recycling most of your capital to work effectively."
                ),
                'mitigation': 'Negotiate a lower purchase price, increase the refurb scope to lift GDV, or refinance to a higher LTV product.',
            })
        elif money_left_in > 20000:
            flags.append({
                'id': 'brr_equity_risk',
                'name': 'BRR Capital Trap',
                'severity': 'MEDIUM',
                'color': 'amber',
                'icon': 'lock',
                'description': (
                    f"£{money_left_in:,.0f} will remain in the deal post-refinance, limiting your ability to recycle capital quickly."
                ),
                'mitigation': 'Target a GDV that enables a 75% LTV refinance to fully recycle your investment.',
            })

    # ── 8. Flip Profit Margin Risk ────────────────────────────────────────────
    if deal_type == 'FLIP' and flip_metrics:
        profit = flip_metrics.get('profit', 0)
        flip_roi = flip_metrics.get('flip_roi', 0)
        if profit < 15000:
            flags.append({
                'id': 'flip_margin_risk',
                'name': 'Thin Flip Margin',
                'severity': 'HIGH',
                'color': 'red',
                'icon': 'scissors',
                'description': (
                    f"Projected flip profit of £{profit:,.0f} ({flip_roi:.1f}% ROI) is dangerously thin. "
                    "Any refurb overrun, extended holding period, or price negotiation from buyer will erode this."
                ),
                'mitigation': 'Require minimum 20% ROI and £20,000 profit before committing. Renegotiate purchase price or walk away.',
            })
        elif profit < 25000:
            flags.append({
                'id': 'flip_margin_risk',
                'name': 'Flip Margin Pressure',
                'severity': 'MEDIUM',
                'color': 'amber',
                'icon': 'scissors',
                'description': (
                    f"Flip profit of £{profit:,.0f} ({flip_roi:.1f}% ROI) is below the recommended 20%+ threshold. "
                    "Factor in a 10-15% refurb contingency."
                ),
                'mitigation': 'Add a 15% contingency to all refurb estimates. Consider selling off-market to avoid agent fees.',
            })

    # ── 9. R2SA Subletting Consent Risk ──────────────────────────────────────
    if deal_type == 'R2SA':
        flags.append({
            'id': 'r2sa_consent_risk',
            'name': 'Subletting Consent Risk',
            'severity': 'HIGH',
            'color': 'red',
            'icon': 'key',
            'description': (
                "R2SA requires explicit written consent from the freeholder/landlord AND the mortgage lender "
                "to sublet as short-term accommodation. Many standard AST contracts and BTL mortgages prohibit this."
            ),
            'mitigation': 'Obtain written consent from landlord and lender before signing. Use a specialist R2SA lease clause and check local council short-term let regulations.',
        })

    # ── 10. Low Cash-on-Cash Return ───────────────────────────────────────────
    if cash_on_cash < 4 and deal_type not in ('FLIP', 'R2SA', 'BRR'):
        flags.append({
            'id': 'low_coc',
            'name': 'Low Cash-on-Cash Return',
            'severity': 'MEDIUM' if cash_on_cash >= 2 else 'HIGH',
            'color': 'amber' if cash_on_cash >= 2 else 'red',
            'icon': 'percent',
            'description': (
                f"Cash-on-cash return of {cash_on_cash:.1f}% is below the 8% investor benchmark. "
                "Your capital is earning less than it could in a savings account or REIT."
            ),
            'mitigation': 'Compare against alternative investments. A 6-8% cash-on-cash return is typically the minimum to justify the illiquidity of property.',
        })

    # ── Sort: HIGH first, then MEDIUM, then LOW ───────────────────────────────
    severity_order = {'HIGH': 0, 'MEDIUM': 1, 'LOW': 2}
    flags.sort(key=lambda f: severity_order.get(f['severity'], 3))

    return flags


def generate_pdf_report(results):
    """Generate professional PDF report"""
    
    html_template = """
    <!DOCTYPE html>
    <html>
    <head>
        <meta charset="UTF-8">
        <style>
            body {
                font-family: Arial, sans-serif;
                margin: 40px;
                color: #333;
                line-height: 1.6;
            }
            .header {
                background: #1B1F3B;
                color: white;
                padding: 30px;
                text-align: center;
                margin-bottom: 30px;
            }
            .header h1 {
                margin: 0;
                font-size: 28px;
            }
            .header p {
                margin: 10px 0 0 0;
                opacity: 0.9;
            }
            .gold-line {
                background: #D4AF37;
                height: 5px;
                margin-bottom: 30px;
            }
            .verdict-box {
                padding: 30px;
                text-align: center;
                margin-bottom: 30px;
                border-radius: 10px;
            }
            .verdict-proceed { background: #d4edda; border: 3px solid #28a745; }
            .verdict-review { background: #fff3cd; border: 3px solid #ffc107; }
            .verdict-avoid { background: #f8d7da; border: 3px solid #dc3545; }
            .verdict-title {
                font-size: 36px;
                font-weight: bold;
                margin-bottom: 10px;
            }
            .metrics {
                display: flex;
                justify-content: space-between;
                margin-bottom: 30px;
            }
            .metric-card {
                border: 2px solid #D4AF37;
                padding: 20px;
                text-align: center;
                width: 22%;
                border-radius: 8px;
            }
            .metric-label {
                font-size: 11px;
                color: #666;
                text-transform: uppercase;
                margin-bottom: 8px;
            }
            .metric-value {
                font-size: 24px;
                font-weight: bold;
                color: #1B1F3B;
            }
            .section {
                margin-bottom: 30px;
            }
            .section h2 {
                color: #1B1F3B;
                border-bottom: 2px solid #D4AF37;
                padding-bottom: 10px;
                margin-bottom: 20px;
            }
            table {
                width: 100%;
                border-collapse: collapse;
                margin-bottom: 20px;
            }
            th, td {
                padding: 10px;
                text-align: left;
                border-bottom: 1px solid #ddd;
            }
            th {
                background: #f5f5f5;
                font-weight: bold;
            }
            .total-row {
                font-weight: bold;
                background: #f0f0f0;
            }
            ul {
                padding-left: 20px;
            }
            li {
                margin-bottom: 8px;
            }
            .footer {
                background: #1B1F3B;
                color: white;
                text-align: center;
                padding: 15px;
                margin-top: 40px;
                font-size: 12px;
            }
        </style>
    </head>
    <body>
        <div class="header">
            <h1>{{ deal_type }} Investment Analysis</h1>
            <p>{{ address }}</p>
        </div>
        <div class="gold-line"></div>
        
        <div class="verdict-box verdict-{{ verdict_class }}">
            <div class="verdict-title" style="color: {{ verdict_color }}">{{ verdict }}</div>
            <p>Investment Recommendation</p>
        </div>
        
        <div class="metrics">
            <div class="metric-card">
                <div class="metric-label">Gross Yield</div>
                <div class="metric-value">{{ gross_yield }}%</div>
            </div>
            <div class="metric-card">
                <div class="metric-label">Monthly Cashflow</div>
                <div class="metric-value">£{{ monthly_cashflow }}</div>
            </div>
            <div class="metric-card">
                <div class="metric-label">Cash-on-Cash</div>
                <div class="metric-value">{{ cash_on_cash }}%</div>
            </div>
            <div class="metric-card">
                <div class="metric-label">Risk Level</div>
                <div class="metric-value">{{ risk_level }}</div>
            </div>
        </div>
        
        <div class="section">
            <h2>AI Deal Score</h2>
            <div style="text-align: center; padding: 20px; background: #f8f9fa; border-radius: 10px; margin-bottom: 20px;">
                <div style="font-size: 72px; font-weight: bold; color: {{ score_color }};">{{ deal_score }}</div>
                <div style="font-size: 24px; color: #666;">out of 100</div>
                <div style="font-size: 18px; color: {{ score_color }}; margin-top: 10px;">{{ deal_score_label }}</div>
            </div>
        </div>
        
        <div class="section">
            <h2>5-Year Projection</h2>
            <table>
                <tr>
                    <th>Year</th>
                    <th>Annual Rent</th>
                    <th>Annual Net</th>
                    <th>Cumulative Cashflow</th>
                    <th>Property Value</th>
                    <th>Total Return</th>
                </tr>
                {% for year_data in five_year_projection %}
                <tr>
                    <td>Year {{ year_data.year }}</td>
                    <td>£{{ "{:,.0f}".format(year_data.annual_rent) }}</td>
                    <td>£{{ "{:,.0f}".format(year_data.annual_net) }}</td>
                    <td>£{{ "{:,.0f}".format(year_data.cumulative_cashflow) }}</td>
                    <td>£{{ "{:,.0f}".format(year_data.property_value) }}</td>
                    <td>£{{ "{:,.0f}".format(year_data.total_return) }}</td>
                </tr>
                {% endfor %}
            </table>
            <p style="font-size: 12px; color: #666; margin-top: 10px;">
                <strong>Assumptions:</strong> 3% annual rent growth, 4% annual capital growth. 
                Projections are estimates only and not guaranteed.
            </p>
        </div>
        
        <div class="section">
            <h2>Financial Summary</h2>
            <table>
                <tr>
                    <td>Purchase Price</td>
                    <td>£{{ purchase_price }}</td>
                </tr>
                <tr>
                    <td>Stamp Duty</td>
                    <td>£{{ stamp_duty }}</td>
                </tr>
                <tr>
                    <td>Legal Fees</td>
                    <td>£1,500</td>
                </tr>
                <tr>
                    <td>Valuation Fee</td>
                    <td>£500</td>
                </tr>
                <tr>
                    <td>Arrangement Fee</td>
                    <td>£1,995</td>
                </tr>
                <tr class="total-row">
                    <td>Total Purchase Costs</td>
                    <td>£{{ total_purchase_costs }}</td>
                </tr>
            </table>
            
            <h3>Financing</h3>
            <table>
                <tr>
                    <td>Deposit ({{ deposit_pct }}%)</td>
                    <td>£{{ deposit_amount }}</td>
                </tr>
                <tr>
                    <td>Loan Amount</td>
                    <td>£{{ loan_amount }}</td>
                </tr>
                <tr>
                    <td>Interest Rate</td>
                    <td>{{ interest_rate }}%</td>
                </tr>
                <tr>
                    <td>Monthly Mortgage</td>
                    <td>£{{ monthly_mortgage }}</td>
                </tr>
            </table>
            
            <h3>Annual Returns</h3>
            <table>
                <tr>
                    <td>Annual Rent</td>
                    <td>£{{ annual_rent }}</td>
                </tr>
                <tr>
                    <td>Total Expenses</td>
                    <td>£{{ total_annual_expenses }}</td>
                </tr>
                <tr class="total-row">
                    <td>Net Annual Income</td>
                    <td>£{{ net_annual_income }}</td>
                </tr>
            </table>
        </div>
        
        <div class="section">
            <h2>Investment Analysis</h2>
            
            <h3>Strengths</h3>
            <ul>
                {% for strength in strengths %}
                <li>{{ strength }}</li>
                {% endfor %}
            </ul>
            
            <h3>Weaknesses</h3>
            <ul>
                {% for weakness in weaknesses %}
                <li>{{ weakness }}</li>
                {% endfor %}
            </ul>
        </div>
        
        <div class="section">
            <h2>Recommended Next Steps</h2>
            <ul>
                {% for step in next_steps %}
                <li>{{ step }}</li>
                {% endfor %}
            </ul>
        </div>
        
        <div class="footer">
            Metusa Property | Deal Analysis Report | Generated: {{ analysis_date }}
        </div>
    </body>
    </html>
    """
    
    template = Template(html_template)
    
    # Determine verdict styling
    verdict_colors = {
        'PROCEED': '#28a745',
        'REVIEW': '#ffc107',
        'AVOID': '#dc3545'
    }
    verdict_classes = {
        'PROCEED': 'proceed',
        'REVIEW': 'review',
        'AVOID': 'avoid'
    }
    
    # Determine score color
    score = results.get('deal_score', 50)
    if score >= 80:
        score_color = '#28a745'  # Green
    elif score >= 65:
        score_color = '#17a2b8'  # Blue
    elif score >= 50:
        score_color = '#ffc107'  # Yellow
    else:
        score_color = '#dc3545'  # Red
    
    html_content = template.render(
        **results,
        verdict_color=verdict_colors.get(results['verdict'], '#333'),
        verdict_class=verdict_classes.get(results['verdict'], 'review'),
        score_color=score_color
    )
    
    # Generate PDF
    try:
        pdf = pdfkit.from_string(html_content, False, options=PDF_CONFIG)
        return pdf
    except Exception as e:
        print(f"PDF generation error: {e}")
        return None

@app.route('/')
def index():
    """Serve the main page"""
    return render_template('index.html')

@app.route('/analyze', methods=['GET'])
def analyze_page():
    """Serve the deal analysis page"""
    return render_template('analyze.html')

@app.route('/analyze', methods=['POST'])
@limiter.limit("10 per minute")  # Security: Rate limit analysis requests
def analyze():
    """API endpoint for deal analysis"""
    try:
        # Security: Check content type
        if not request.is_json:
            return jsonify({'success': False, 'message': 'Content-Type must be application/json'}), 400
        
        data = request.get_json(silent=True)
        if not data:
            return jsonify({'success': False, 'message': 'Invalid JSON data'}), 400
        
        # Security: Validate required fields
        required = ['address', 'postcode', 'dealType', 'purchasePrice']
        for field in required:
            if field not in data:
                return jsonify({'success': False, 'message': f'Missing required field: {field}'}), 400
        
        # Estimate monthly rent if not provided (based on purchase price as proxy)
        if not data.get('monthlyRent') or data['monthlyRent'] == 0:
            # Rough estimate: 0.5% of purchase price per month
            data['monthlyRent'] = int(data['purchasePrice'] * 0.005)
            app.logger.info(f"Estimated monthly rent: £{data['monthlyRent']} for price £{data['purchasePrice']}")
        
        # Security: Check payload size
        if len(str(data)) > 10000:  # Max 10KB
            return jsonify({'success': False, 'message': 'Request too large'}), 413
        
        # Perform analysis
        results = analyze_deal(data)
        
        return jsonify({
            'success': True,
            'results': results
        })
    
    except ValueError as e:
        # Validation errors
        return jsonify({
            'success': False,
            'message': f'Validation error: {str(e)}'
        }), 400
    
    except Exception as e:
        # Log error but don't expose details to client
        app.logger.error(f'Analysis error: {str(e)}')
        return jsonify({
            'success': False,
            'message': 'An error occurred during analysis. Please try again.'
        }), 500

@app.route('/download-pdf', methods=['POST'])
@limiter.limit("5 per minute")  # Security: Stricter rate limit for PDF generation
def download_pdf():
    """Generate and download PDF report"""
    try:
        # Security: Check content type
        if not request.is_json:
            return jsonify({'success': False, 'message': 'Content-Type must be application/json'}), 400
        
        data = request.get_json(silent=True)
        if not data:
            return jsonify({'success': False, 'message': 'Invalid JSON data'}), 400
        
        # Security: Check payload size
        if len(str(data)) > 10000:
            return jsonify({'success': False, 'message': 'Request too large'}), 413
        
        results = analyze_deal(data)
        
        pdf = generate_pdf_report(results)
        if pdf:
            # Security: Set secure headers for PDF download
            response = send_file(
                io.BytesIO(pdf),
                mimetype='application/pdf',
                as_attachment=True,
                download_name=f"deal_analysis_{datetime.now().strftime('%Y%m%d_%H%M%S')}.pdf"
            )
            response.headers['X-Content-Type-Options'] = 'nosniff'
            return response
        else:
            return jsonify({'success': False, 'message': 'PDF generation failed'}), 500
    
    except ValueError as e:
        return jsonify({
            'success': False,
            'message': f'Validation error: {str(e)}'
        }), 400
    
    except Exception as e:
        app.logger.error(f'PDF generation error: {str(e)}')
        return jsonify({
            'success': False,
            'message': 'An error occurred generating the PDF. Please try again.'
        }), 500

@app.route('/api/analyse/pdf-upload', methods=['POST'])
@limiter.limit("5 per minute")
def pdf_upload():
    """Extract property details from an uploaded deal PDF using Claude vision.
    Expects JSON: { pdfBase64: string, filename: string }
    Returns extracted property fields for form pre-filling.
    """
    try:
        if not request.is_json:
            return jsonify({'success': False, 'message': 'Content-Type must be application/json'}), 400

        data = request.get_json(silent=True) or {}
        pdf_base64 = data.get('pdfBase64', '')
        filename = data.get('filename', 'document.pdf')

        if not pdf_base64:
            return jsonify({'success': False, 'message': 'pdfBase64 is required'}), 400

        # Check size (~10MB base64 ≈ ~13.3MB string)
        if len(pdf_base64) > 15_000_000:
            return jsonify({'success': False, 'message': 'PDF exceeds 10MB limit'}), 400

        api_key = os.environ.get('ANTHROPIC_API_KEY', '').strip()
        if not api_key:
            return jsonify({'success': False, 'message': 'AI service not configured'}), 500

        print(f"[PDF-UPLOAD] Processing {filename} ({len(pdf_base64)//1024}KB base64)")

        result = ai_gateway.complete(
            max_tokens=1000,
            messages=[{
                "role": "user",
                "content": [
                    {
                        "type": "document",
                        "source": {
                            "type": "base64",
                            "media_type": "application/pdf",
                            "data": pdf_base64,
                        },
                    },
                    {
                        "type": "text",
                        "text": (
                            "Extract property details from this deal document and return ONLY "
                            "a JSON object with these fields:\n"
                            "{\n"
                            '  "address": "",\n'
                            '  "postcode": "",\n'
                            '  "purchasePrice": 0,\n'
                            '  "bedrooms": 0,\n'
                            '  "propertyType": "",\n'
                            '  "tenureType": "",\n'
                            '  "monthlyRent": 0,\n'
                            '  "floorSizeSqft": 0,\n'
                            '  "condition": "",\n'
                            '  "strategy": "",\n'
                            '  "refurbBudget": 0,\n'
                            '  "leaseYearsRemaining": 0\n'
                            "}\n"
                            "For propertyType use one of: house, flat, commercial.\n"
                            "For tenureType use one of: freehold, leasehold.\n"
                            "For condition use one of: excellent, good, cosmetic, full-refurb, structural.\n"
                            "For strategy use one of: btl, brr, hmo, flip, r2sa, development.\n"
                            "Use null for any field not found in the document. "
                            "Return only the JSON object, no other text."
                        ),
                    },
                ],
            }],
        )

        # Parse Claude's response
        response_text = result['content'].strip()
        print(f"[PDF-UPLOAD] Claude response: {response_text[:500]}")

        # Extract JSON from response (handle markdown code blocks)
        json_str = response_text
        if '```' in json_str:
            import re
            json_match = re.search(r'```(?:json)?\s*([\s\S]*?)```', json_str)
            if json_match:
                json_str = json_match.group(1).strip()

        extracted = json.loads(json_str)

        # Track which fields were found
        fields_found = [k for k, v in extracted.items() if v is not None and v != 0 and v != ""]
        fields_missing = [k for k, v in extracted.items() if v is None or v == 0 or v == ""]

        print(f"[PDF-UPLOAD] Fields found: {fields_found}")
        print(f"[PDF-UPLOAD] Fields missing: {fields_missing}")

        return jsonify({
            'success': True,
            'extracted': extracted,
            'fieldsFound': fields_found,
            'fieldsMissing': fields_missing,
            'filename': filename,
        })

    except json.JSONDecodeError as e:
        print(f"[PDF-UPLOAD] JSON parse error: {e}")
        return jsonify({'success': False, 'message': 'Failed to parse AI response as JSON'}), 500
    except Exception as e:
        print(f"[PDF-UPLOAD] Error: {e}")
        app.logger.error(f'PDF upload error: {e}')
        return jsonify({'success': False, 'message': 'Error processing PDF'}), 500


@app.route('/api/health')
def health_check():
    """Health check endpoint — kept public for uptime monitoring, returns minimal info only."""
    return jsonify({'status': 'ok'})


@app.route('/v1/licensing/check', methods=['POST'])
@limiter.limit("30 per minute")
def v1_licensing_check():
    """Metalyzi Licensing Checker P0–P2: postcode → England HMO / Article 4 / schemes.

    Must not use HMO_LICENSING_LOOKUP / get_hmo_licensing_info (those include
    Wales/Scotland rows and are legacy area-analysis context only).
    """
    from licensing.api import handle_check

    def _article4_district_only(postcode: str) -> dict:
        # Static in-repo list only. The engine checks the verified register
        # first and labels this list as unverified.
        info = check_article_4(postcode, use_ai=False) or {}
        return {
            "is_article_4": bool(info.get("is_article_4")),
            "known": bool(info.get("known")),
            "council": info.get("council"),
            "note": info.get("note") or info.get("advice"),
        }

    return handle_check(district_fallback=_article4_district_only)


@app.route('/v1/licensing/schemes', methods=['GET'])
@limiter.limit("30 per minute")
def v1_licensing_schemes():
    """Curator inventory of seeded additional/selective schemes (not a spatial API)."""
    from licensing.api import handle_seed_inventory
    return handle_seed_inventory()

@app.route('/api/test-apify')
@admin_required
def test_apify():
    """Test Apify connectivity (admin only)."""
    if not APIFY_API_TOKEN:
        return jsonify({'status': 'not configured', 'service': 'Apify', 'api_key_present': False,
                        'timestamp': datetime.now().isoformat()})
    try:
        resp = requests.get(
            f'https://api.apify.com/v2/users/me?token={APIFY_API_TOKEN}',
            timeout=10,
        )
        reachable = resp.status_code == 200
    except Exception:
        reachable = False
    return jsonify({
        'status': 'reachable' if reachable else 'unreachable',
        'service': 'Apify',
        'api_key_present': bool(APIFY_API_TOKEN),
        'actors': {
            'rightmove':   APIFY_RIGHTMOVE_ACTOR_ID,
            'onthemarket': APIFY_ONTHEMARKET_ACTOR_ID,
            'spareroom':   APIFY_SPAREROOM_ACTOR_ID,
        },
        'timestamp': datetime.now().isoformat()
    })

@app.route('/api/test-propertydata')
@admin_required
def test_propertydata():
    """Test PropertyData API configuration (admin only)."""
    env_key = os.environ.get('PROPERTY_DATA_API_KEY', '')
    module_key = property_data.api_key if hasattr(property_data, 'api_key') else 'N/A'
    
    # Detailed diagnostics (never expose full keys in responses)
    diagnostics = {
        'env_key_present': 'PROPERTY_DATA_API_KEY' in os.environ,
        'env_key_length': len(env_key),
        'env_key_preview': (env_key[:4] + '...' + env_key[-4:]) if len(env_key) > 8 else ('set' if env_key else 'not set'),
        'module_key_length': len(module_key) if module_key else 0,
        'keys_match': env_key == module_key,
    }
    
    # Quick test of the API
    test_result = None
    if env_key and len(env_key) > 20:
        try:
            import requests
            test_response = requests.get(
                'https://api.propertydata.co.uk/prices?postcode=M1+1AA&key=' + env_key,
                timeout=10
            )
            test_result = {
                'status': test_response.status_code,
                'ok': test_response.ok
            }
        except Exception as e:
            test_result = {'error': str(e)}
    else:
        test_result = {'skipped': 'Key too short or missing'}
    
    return jsonify({
        'diagnostics': diagnostics,
        'test_result': test_result,
        'timestamp': datetime.now().isoformat()
    })

# ── Admin Routes ──────────────────────────────────────────────────────────────

@app.route('/admin/login', methods=['GET', 'POST'])
def admin_login():
    """Admin login page. Credentials set via ADMIN_USERNAME / ADMIN_PASSWORD env vars."""
    if session.get('admin_logged_in'):
        return redirect(url_for('admin_dashboard'))

    error = None
    timeout = request.args.get('timeout') == '1'

    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '')

        if not ADMIN_PASSWORD_HASH:
            error = 'Admin not configured. Set ADMIN_USERNAME and ADMIN_PASSWORD environment variables.'
        elif username == ADMIN_USERNAME and check_password_hash(ADMIN_PASSWORD_HASH, password):
            session.clear()
            session['admin_logged_in'] = True
            session['admin_last_activity'] = datetime.utcnow().isoformat()
            session.permanent = True
            return redirect(url_for('admin_dashboard'))
        else:
            error = 'Invalid username or password.'

    return render_template('admin_login.html', error=error, timeout=timeout,
                           configured=bool(ADMIN_PASSWORD_HASH))


@app.route('/admin/logout')
def admin_logout():
    """Clear admin session."""
    session.clear()
    return redirect(url_for('admin_login'))


@app.route('/admin')
@app.route('/admin/dashboard')
@admin_required
def admin_dashboard():
    """Admin dashboard — visit analytics, error log, system status."""
    return render_template('admin_dashboard.html',
                           username=ADMIN_USERNAME,
                           timeout_minutes=ADMIN_SESSION_TIMEOUT_MINUTES)


@app.route('/admin/api/stats')
@admin_required
def admin_stats():
    """JSON stats endpoint for dashboard live refresh."""
    now = datetime.utcnow()
    today = now.strftime('%Y-%m-%d')
    week_dates = [(now - timedelta(days=i)).strftime('%Y-%m-%d') for i in range(6, -1, -1)]

    with _analytics_lock:
        daily = dict(_analytics['daily_visits'])
        page_counts = dict(_analytics['page_counts'])
        api_counts = dict(_analytics['api_counts'])
        error_log = list(reversed(_analytics['error_log']))  # newest first
        recent = list(reversed(_analytics['recent_requests']))  # newest first
        total = _analytics['total_visits']
        start_time = _analytics['start_time']

    today_visits = daily.get(today, 0)
    week_visits = sum(daily.get(d, 0) for d in week_dates)

    # Chart data: last 7 days
    chart_labels = week_dates
    chart_data = [daily.get(d, 0) for d in week_dates]

    # Top pages & endpoints
    top_pages = sorted(page_counts.items(), key=lambda x: x[1], reverse=True)[:10]
    top_apis = sorted(api_counts.items(), key=lambda x: x[1], reverse=True)[:10]

    # System status
    api_status = {
        'Anthropic AI': bool(os.environ.get('ANTHROPIC_API_KEY')),
        'PropertyData': bool(os.environ.get('PROPERTY_DATA_API_KEY')),
        'Stripe': bool(os.environ.get('STRIPE_SECRET_KEY')),
        'Supabase': bool(os.environ.get('SUPABASE_URL')),
        'Apify': bool(os.environ.get('APIFY_API_TOKEN')),
        'ScrapingBee': bool(os.environ.get('SCRAPINGBEE_API_KEY')),
        'Ideal Postcodes': bool(os.environ.get('IDEAL_POSTCODES_API_KEY')),
        'EPC API': bool(os.environ.get('EPC_API_EMAIL')),
        'TfL API': True,  # has public defaults
        'Land Registry': True,  # public API, no key needed
    }

    uptime_seconds = (now - datetime.fromisoformat(start_time)).total_seconds()
    uptime_str = f"{int(uptime_seconds // 3600)}h {int((uptime_seconds % 3600) // 60)}m"

    return jsonify({
        'total_visits': total,
        'today_visits': today_visits,
        'week_visits': week_visits,
        'chart_labels': chart_labels,
        'chart_data': chart_data,
        'top_pages': top_pages,
        'top_apis': top_apis,
        'error_log': error_log[:20],
        'error_count': len(error_log),
        'recent_requests': recent[:20],
        'api_status': api_status,
        'uptime': uptime_str,
        'server_start': start_time,
        'timestamp': now.isoformat(),
    })


@app.route('/admin/api/report-error', methods=['POST'])
def report_client_error():
    """Receive client-side error reports from the frontend."""
    try:
        data = request.get_json(silent=True) or {}
        error_detail = {
            'message': escape(str(data.get('message', 'Unknown error'))[:500]),
            'source': escape(str(data.get('source', ''))[:200]),
            'lineno': data.get('lineno'),
            'colno': data.get('colno'),
            'stack': escape(str(data.get('stack', ''))[:1000]),
            'page': escape(str(data.get('page', request.referrer or ''))[:200]),
            'type': 'client',
        }
        _record_visit(
            path=data.get('page', '/unknown'),
            method='CLIENT_ERROR',
            status_code=0,
            is_error=True,
            error_detail=error_detail,
        )
        return jsonify({'ok': True}), 200
    except Exception:
        return jsonify({'ok': False}), 200  # Always 200 to client


# Security: Error handlers
@app.errorhandler(429)
def ratelimit_handler(e):
    """Handle rate limit exceeded"""
    return jsonify({
        'success': False,
        'message': 'Rate limit exceeded. Please slow down.'
    }), 429

@app.errorhandler(404)
def not_found_handler(e):
    """Handle 404 errors"""
    return jsonify({
        'success': False,
        'message': 'Endpoint not found'
    }), 404


def _log_admin_error(error_type: str, message: str, stack: str = '', endpoint: str = ''):
    """Append a row to admin_error_log on Supabase. Best-effort, never raises.

    Powers the /admin/errors dashboard in the Next.js app. The Flask
    backend already POSTs visits to its internal table via
    _record_visit(); this is the cross-stack equivalent — every
    unhandled server error here surfaces in the admin UI alongside
    Next.js-side frontend errors and webhook failures.
    """
    if not _SUPABASE_URL or not _SUPABASE_KEY:
        return
    try:
        # Truncate to match the column caps used by the Next.js writer
        # (lib/admin-logs.ts) so behaviour is symmetric across stacks.
        payload = {
            'error_type': error_type,
            'message': (message or '')[:4000],
            'stack': (stack or '')[:8000] if stack else None,
            'endpoint': (endpoint or '')[:500] if endpoint else None,
        }
        requests.post(
            f'{_SUPABASE_URL}/rest/v1/admin_error_log',
            headers={
                'apikey': _SUPABASE_KEY,
                'Authorization': f'Bearer {_SUPABASE_KEY}',
                'Content-Type': 'application/json',
                'Prefer': 'return=minimal',
            },
            json=payload,
            timeout=3,
        )
    except Exception as e:  # noqa: BLE001 — never let logging crash a request
        app.logger.warning(f'[admin-log] failed to persist error row: {e}')


@app.errorhandler(500)
def server_error_handler(e):
    """Handle 500 errors"""
    app.logger.error(f'Server error: {str(e)}')
    _record_visit(
        path=request.path,
        method=request.method,
        status_code=500,
        is_error=True,
        error_detail={'message': 'Internal server error', 'path': request.path, 'type': 'server'},
    )
    # Mirror into admin_error_log so the Next.js dashboard sees it.
    _log_admin_error(
        error_type='flask_5xx',
        message=str(e)[:4000] or 'Internal server error',
        endpoint=request.path or '',
    )
    return jsonify({
        'success': False,
        'message': 'Internal server error. Please try again later.'
    }), 500


@app.errorhandler(Exception)
def unhandled_exception_handler(e):
    """Global catch-all — surfaces any uncaught exception in admin_error_log
    before letting Flask render its default 500 response.

    Werkzeug HTTP exceptions are passed through unchanged so the
    specific 4xx/5xx handlers above still own their cases.
    """
    from werkzeug.exceptions import HTTPException
    if isinstance(e, HTTPException):
        return e
    import traceback as _tb
    app.logger.error(f'Unhandled exception: {e}')
    _log_admin_error(
        error_type='flask_5xx',
        message=f'{type(e).__name__}: {str(e)[:3500]}',
        stack=_tb.format_exc(),
        endpoint=getattr(request, 'path', '') or '',
    )
    return jsonify({
        'success': False,
        'message': 'Internal server error. Please try again later.',
    }), 500

# ============================================================================
# URL EXTRACTION & AI ANALYSIS ENDPOINTS
# ============================================================================

# NOTE: This function is DEPRECATED - using adaptive_scraper.extract_property_from_url instead
# Keeping for reference but imported version from adaptive_scraper.py is used
def _extract_property_from_url_old(url):
    """
    [DEPRECATED] Old extraction method - see adaptive_scraper.py for current implementation
    Extract property details from a URL using web scraping
    Supports: Rightmove, Zoopla, OnTheMarket
    Uses multiple extraction methods for robustness
    """
    try:
        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8',
            'Accept-Language': 'en-GB,en;q=0.5',
            'Referer': 'https://www.google.com/'
        }
        
        response = requests.get(url, headers=headers, timeout=15)
        response.raise_for_status()
        
        html = response.text
        text = re.sub(r'<[^>]+>', ' ', html)  # Strip HTML tags
        text = re.sub(r'\s+', ' ', text)  # Normalize whitespace
        
        data = {
            'address': None,
            'postcode': None,
            'price': None,
            'property_type': None,
            'bedrooms': None,
            'description': None
        }
        
        # Universal extraction methods (work for all sites)
        
        # 1. Extract price - look for £ patterns
        price_patterns = [
            r'£([0-9,]+)',
            r'&pound;([0-9,]+)',
            r'Guide Price[\s:]*£([0-9,]+)',
            r'Offers in Excess of[\s:]*£([0-9,]+)',
            r'Asking Price[\s:]*£([0-9,]+)'
        ]
        for pattern in price_patterns:
            price_match = re.search(pattern, html, re.IGNORECASE)
            if price_match:
                price_str = price_match.group(1).replace(',', '')
                try:
                    data['price'] = int(price_str)
                    break
                except ValueError:
                    continue
        
        # 2. Extract postcode - UK postcode regex
        # Rightmove includes fake postcodes, so we need to be smart about this
        all_postcodes = re.findall(r'([A-Z]{1,2}[0-9][A-Z0-9]?\s?[0-9][A-Z]{2})', html)
        
        if all_postcodes:
            # Filter for likely real postcodes (not random strings)
            # UK postcodes don't have certain patterns like I, Q, V, X, Z in certain positions
            valid_postcodes = []
            for pc in set(all_postcodes):
                # Basic validation - UK postcodes follow specific patterns
                # Remove spaces for validation
                pc_clean = pc.replace(' ', '')
                if len(pc_clean) >= 5 and len(pc_clean) <= 7:
                    # Check first letter is valid (not Q, V, X, Z)
                    if pc_clean[0] not in 'QVXZ':
                        valid_postcodes.append(pc)
            
            # If we have the address area (e.g., "Whitefield, M45"), try to match
            if data.get('address'):
                area_match = re.search(r'([A-Z]{1,2}[0-9]{1,2})', data['address'])
                if area_match:
                    area_code = area_match.group(1)
                    # Find postcode that starts with this area
                    for pc in valid_postcodes:
                        if pc.replace(' ', '').startswith(area_code):
                            data['postcode'] = pc
                            break
            
            # If still no postcode, use the first valid one
            if not data['postcode'] and valid_postcodes:
                data['postcode'] = valid_postcodes[0]
        
        # 3. Extract bedrooms - look for bedroom patterns
        bedroom_patterns = [
            r'(\d+)\s*bedroom',
            r'(\d+)\s*bed',
            r'(\d+)\s*br',
            r'(\d+)\s*beds'
        ]
        for pattern in bedroom_patterns:
            bed_match = re.search(pattern, text, re.IGNORECASE)
            if bed_match:
                try:
                    data['bedrooms'] = int(bed_match.group(1))
                    break
                except ValueError:
                    continue
        
        # 4. Extract property type
        property_types = [
            'detached', 'semi-detached', 'semi', 'terraced', 'end terrace',
            'flat', 'apartment', 'studio', 'bungalow', 'maisonette',
            'townhouse', 'cottage', 'link-detached'
        ]
        for ptype in property_types:
            if re.search(r'\b' + ptype + r'\b', text, re.IGNORECASE):
                # Normalize 'semi' to 'semi-detached'
                if ptype == 'semi':
                    data['property_type'] = 'Semi-Detached'
                else:
                    data['property_type'] = ptype.title()
                break
        
        # Site-specific extraction (for better accuracy)
        
        # OnTheMarket: Extract address from meta description
        if 'onthemarket.com' in url:
            meta_desc = re.search(r'<meta[^>]*name="description"[^>]*content="([^"]*)"', html, re.IGNORECASE)
            if meta_desc:
                desc = meta_desc.group(1)
                # Look for "for sale in [ADDRESS]"
                addr_match = re.search(r'for sale in ([^,]+(?:Road|Street|Lane|Avenue|Drive|Close)[^,]*(?:,\s*[^,]+)?)', desc, re.IGNORECASE)
                if addr_match:
                    data['address'] = addr_match.group(1).strip()
                    # Try to extract postcode from this address
                    pc_in_addr = re.search(r'([A-Z]{1,2}[0-9][A-Z0-9]?\s?[0-9][A-Z]{2})', data['address'])
                    if pc_in_addr:
                        data['postcode'] = pc_in_addr.group(1)
        
        elif 'rightmove.co.uk' in url:
            # Rightmove specific - look for address patterns
            # Try to find street address
            address_patterns = [
                r'for sale in ([^,]+(?:Road|Street|Lane|Avenue|Drive|Close|Way|Place|Court|Gardens|Terrace)[^,]*)',
                r'property for sale[\s:]+([^£<]+)',
                r'<title>(.*?)(?:for sale|Rightmove)',
            ]
            for pattern in address_patterns:
                addr_match = re.search(pattern, html, re.IGNORECASE)
                if addr_match:
                    potential_addr = addr_match.group(1).strip()
                    # Clean up
                    potential_addr = re.sub(r'\s+', ' ', potential_addr)
                    potential_addr = potential_addr.replace(' - Rightmove', '').replace(' | Rightmove', '')
                    if len(potential_addr) > 10:
                        data['address'] = potential_addr
                        break
            
            # If no address found, build from components
            if not data['address'] and data['postcode']:
                # Try to extract street from text
                street_match = re.search(r'([0-9]+[^,]{5,50}(?:Road|Street|Lane|Avenue|Drive|Close|Way))', text)
                if street_match:
                    data['address'] = street_match.group(1).strip()
        
        elif 'zoopla.co.uk' in url:
            # Zoopla specific
            zoopla_address = re.search(r'<title>(.*?)\s*-\s*Zoopla', html, re.IGNORECASE)
            if zoopla_address:
                data['address'] = zoopla_address.group(1).strip()
        
        elif 'onthemarket.com' in url:
            # OnTheMarket specific - try meta description first (has full address)
            meta_match = re.search(r'<meta[^>]*name="description"[^>]*content="[^"]*for sale in ([^"]+)"', html, re.IGNORECASE)
            if meta_match:
                addr = meta_match.group(1)
                # Clean up - remove estate agent name and stop at reasonable length
                addr = re.sub(r'^.*?present this \d+ bedroom ', '', addr)
                addr = re.sub(r'\s+\d+ bedroom.*$', '', addr)
                addr = re.sub(r'\s+for sale.*$', '', addr)
                addr = addr.strip()
                if len(addr) > 10:
                    data['address'] = addr
                    # Try to extract full postcode from address
                    # OnTheMarket sometimes has partial postcode (e.g., "M23" instead of "M23 0GP")
                    full_postcode = re.search(r'([A-Z]{1,2}\d{1,2}[A-Z]?\s+\d[A-Z]{2})', addr)
                    if full_postcode and not data.get('postcode'):
                        data['postcode'] = full_postcode.group(1)
            
            # Fallback to title
            if not data['address']:
                otm_title = re.search(r'<title>(.*?)</title>', html, re.IGNORECASE)
                if otm_title:
                    title = otm_title.group(1)
                    sale_match = re.search(r'for sale in (.+)', title, re.IGNORECASE)
                    if sale_match:
                        addr = sale_match.group(1)
                        addr = re.sub(r',\s*[A-Z]{1,2}[0-9].*$', '', addr)
                        data['address'] = addr.strip()
        
        # Fallback: if we have postcode but no address, try to build address
        if not data['address'] and data['postcode']:
            # Look for any text that might be an address near the postcode
            # This is a last resort
            pass
        
        return data
        
    except Exception as e:
        app.logger.error(f'URL extraction error: {str(e)}')
        return {
            'address': None,
            'postcode': None,
            'price': None,
            'property_type': None,
            'bedrooms': None,
            'description': None
        }
        return None

@app.route('/extract-url', methods=['POST'])
@limiter.limit("10 per minute")
def extract_url():
    """Extract property data from a URL"""
    try:
        if not request.is_json:
            return jsonify({'success': False, 'message': 'Content-Type must be application/json'}), 400
        
        data = request.get_json(silent=True)
        if not data or 'url' not in data:
            return jsonify({'success': False, 'message': 'URL is required'}), 400
        
        url = data['url']

        # Validate URL
        if not url.startswith(('http://', 'https://')):
            return jsonify({'success': False, 'message': 'Invalid URL format'}), 400

        # SSRF guard: the basic scraper fetches this URL from our server, so
        # refuse hosts that resolve to loopback/private/metadata addresses.
        if not is_safe_external_url(url):
            return jsonify({'success': False, 'message': 'URL is not allowed'}), 400
        
        # Route to the right Apify actor based on the listing URL domain,
        # then fall back to Firecrawl and the basic scraper for unknown sites.
        print("[extract-url] Running Apify actor + Firecrawl + basic scraper in parallel...")
        from concurrent.futures import ThreadPoolExecutor, as_completed

        def _has_data(d):
            if not d:
                return False
            addr = d.get('address')
            return bool(d.get('price') or (addr and addr != 'Address not available'))

        # Pick the appropriate Apify scraper for the URL's domain.
        if 'rightmove.co.uk' in url:
            apify_fn = scrape_rightmove_with_apify
        elif 'onthemarket.com' in url:
            apify_fn = scrape_onthemarket_with_apify
        elif 'zoopla.co.uk' in url:
            apify_fn = scrape_zoopla_with_apify
        else:
            apify_fn = None  # No Apify actor for this site; fall back to Firecrawl

        with ThreadPoolExecutor(max_workers=3) as pool:
            apify_future     = pool.submit(apify_fn, url) if apify_fn else None
            firecrawl_future = pool.submit(scrape_with_firecrawl, url)
            basic_future     = pool.submit(extract_property_from_url, url)

            apify_result     = None
            firecrawl_result = None
            basic_result     = None

            futures = [f for f in [apify_future, firecrawl_future, basic_future] if f is not None]
            try:
                for future in as_completed(futures, timeout=70):
                    result = future.result()
                    if future is apify_future:
                        apify_result = result
                        print(f"[extract-url] Apify finished, has_data={_has_data(result)}")
                    elif future is firecrawl_future:
                        firecrawl_result = result
                        print(f"[extract-url] Firecrawl finished, has_data={_has_data(result)}")
                    else:
                        basic_result = result
                        print(f"[extract-url] Basic scraper finished, has_data={_has_data(result)}")
            except Exception:
                pass

            # Priority: Apify > Firecrawl > basic scraper.
            # API scraper fields take precedence over basic HTML parse.
            def _merge(api_result, base_result):
                return {**base_result, **{
                    k: v for k, v in api_result.items() if v not in (None, '', 'Address not available')
                }}

            if _has_data(apify_result):
                extracted_data = _merge(apify_result, basic_result) if _has_data(basic_result) else apify_result
                print("[extract-url] Using Apify result" + (" (merged with basic)" if _has_data(basic_result) else ""))
            elif _has_data(firecrawl_result):
                extracted_data = _merge(firecrawl_result, basic_result) if _has_data(basic_result) else firecrawl_result
                print("[extract-url] Using Firecrawl result" + (" (merged with basic)" if _has_data(basic_result) else ""))
            elif _has_data(basic_result):
                extracted_data = basic_result
                print("[extract-url] Using basic scraper result only")
            else:
                extracted_data = None

        if extracted_data and _has_data(extracted_data):
            # Always validate / fill postcode via Ideal Postcodes PAF lookup.
            # Uses the scraped address string as the query so we get a confirmed
            # Royal Mail postcode regardless of what the scraper pulled from the
            # listing HTML (handles abbreviations, missing postcodes, etc.).
            address_for_lookup = extracted_data.get('address') or ''
            if address_for_lookup and address_for_lookup != 'Address not available':
                resolved = resolve_postcode_from_address(address_for_lookup)
                if resolved:
                    extracted_data['postcode'] = resolved
                    print(f"[extract-url] Postcode set to {resolved} via Ideal Postcodes")

            return jsonify({
                'success': True,
                'data': extracted_data,
                'message': 'Data extracted successfully'
            })
        else:
            return jsonify({
                'success': False,
                'message': 'Could not extract data from this URL. Please enter details manually.'
            }), 400
            
    except Exception as e:
        app.logger.error(f'Extract URL error: {str(e)}')
        return jsonify({
            'success': False,
            'message': 'Error extracting data from URL'
        }), 500

@app.route('/api/comparables', methods=['POST'])
@limiter.limit("10 per minute")
def get_comparables():
    """Return HMO room rental comparables for a given postcode.
    Only intended to be called when the investment strategy is HMO.

    Primary: scrapes OpenRent room listings (server-rendered, location-accurate).
    Fallback: returns manual SpareRoom search link if OpenRent is blocked/empty.
    """
    try:
        if not request.is_json:
            return jsonify({'success': False, 'message': 'Content-Type must be application/json'}), 400

        data = request.get_json(silent=True) or {}
        postcode = (data.get('postcode') or '').strip()
        if not postcode:
            return jsonify({'success': False, 'message': 'postcode is required'}), 400

        max_results = min(int(data.get('maxResults', 12)), 20)

        # Extract postcode district
        import re
        parts = postcode.upper().split()
        district = parts[0] if parts else postcode.upper()

        # ── HMO Cascade: SpareRoom live → PropertyData /rents-hmo → fallback ──
        # No Apify/OpenRent/Rightmove for HMO — those are BTL-only sources.

        listings = []
        source = 'fallback'

        # 1) SpareRoom live scraper (Bright Data Scraping Browser) — primary
        # Use the cached wrapper so successful scrapes persist in Supabase
        # for 24h. The bare scrape_live() call this used to make was
        # producing the "8 listings then 0 listings" flap on retry,
        # because BrightData's form-submit success is non-deterministic.
        if SPAREROOM_AVAILABLE:
            try:
                live_listings = scrape_spareroom_live(postcode, max_results=max_results)
                if live_listings:
                    for ll in live_listings:
                        ll.setdefault('source', 'spareroom-live')
                    listings = live_listings
                    source = 'spareroom-live'
                    print(f"[HMO] SpareRoom live scraper returned {len(listings)} rooms for {district}")
            except Exception as e:
                print(f"[HMO] SpareRoom live scraper error for {district}: {e}")

        # 2) PropertyData /rents-hmo — fallback when SpareRoom returns < 3 results
        if len(listings) < 3 and property_data.is_configured():
            try:
                pd_resp = property_data.get_hmo_rents(postcode)
                if pd_resp and pd_resp.get('status') == 'success' and pd_resp.get('data'):
                    pd_data = pd_resp['data']
                    pd_listings = []
                    room_types_map = {
                        'double-ensuite': 'Double (Ensuite)',
                        'double-shared-bath': 'Double (Shared Bath)',
                        'single-ensuite': 'Single (Ensuite)',
                        'single-shared-bath': 'Single (Shared Bath)',
                    }
                    for rt_key, rt_label in room_types_map.items():
                        rt = pd_data.get(rt_key)
                        if not rt or not rt.get('average'):
                            continue
                        avg_weekly = rt['average']
                        avg_monthly = round(avg_weekly * 52 / 12)
                        # Create a summary listing for each room type
                        pd_listings.append({
                            'title': f'{rt_label} — £{avg_monthly}/mo',
                            'rentPcm': avg_monthly,
                            'roomType': rt_label.lower(),
                            'billsIncluded': None,
                            'area': district.upper(),
                            'distanceKm': None,
                            'listingUrl': '',
                            'imageUrl': '',
                            'source': 'propertydata',
                            'dataPoints': rt.get('points_analysed', 0),
                        })
                    if pd_listings:
                        # If SpareRoom had some results, append PD data; otherwise replace
                        if listings:
                            listings.extend(pd_listings)
                            print(f"[HMO] PropertyData supplemented {len(pd_listings)} room types for {district}")
                        else:
                            listings = pd_listings
                            source = 'propertydata'
                            print(f"[HMO] PropertyData returned {len(pd_listings)} room types for {district}")
            except Exception as e:
                print(f"[HMO] PropertyData /rents-hmo error for {district}: {e}")

        if listings:
            # Build summary stats
            rents = [l['rentPcm'] for l in listings if l.get('rentPcm')]
            summary = {}
            if rents:
                summary = {
                    'count': len(listings),
                    'averageRent': round(sum(rents) / len(rents)),
                    'minRent': min(rents),
                    'maxRent': max(rents),
                }

            search_url = get_spareroom_search_url(postcode)

            return jsonify({
                'success': True,
                'postcode': postcode,
                'searchArea': district,
                'listings': listings,
                'count': len(listings),
                'summary': summary,
                'source': source,
                'searchUrl': search_url,
            })

        # Fallback: return SpareRoom manual search link
        spareroom_url = get_spareroom_search_url(postcode)
        print(f"[HMO] All sources returned 0 rooms for {district}, falling back to manual link")

        return jsonify({
            'success': True,
            'postcode': postcode,
            'searchArea': district,
            'listings': [],
            'count': 0,
            'searchUrl': spareroom_url,
            'manualSearch': True,
            'source': 'fallback',
            'message': f'No room listings found for {district}. Search SpareRoom manually for rooms near {district}.',
        })

    except Exception as e:
        app.logger.error(f'Comparables error: {e}')
        return jsonify({'success': False, 'message': 'Error fetching comparables'}), 500


@app.route('/api/hmo-analysis', methods=['POST'])
@limiter.limit("5 per minute")
def hmo_analysis():
    """Run AI analysis on SpareRoom listing data and return HMO area verdict.
    Expects: { postcode: str, listings: [...SpareRoom listing dicts] }
    Returns: { success, analysis: { demand, rentRange, roomTypes, patterns, verdict } }
    """
    try:
        if not request.is_json:
            return jsonify({'success': False, 'message': 'Content-Type must be application/json'}), 400

        data = request.get_json(silent=True) or {}
        postcode = (data.get('postcode') or '').strip()
        listings = data.get('listings') or []

        if not postcode:
            return jsonify({'success': False, 'message': 'postcode is required'}), 400

        if not listings:
            return jsonify({'success': False, 'message': 'listings array is required'}), 400

        # Build a concise summary of the listings for the AI prompt
        summary_lines = []
        for i, lst in enumerate(listings[:15], 1):
            rent = f"£{lst.get('monthly_rent', '?')}/mo" if lst.get('monthly_rent') else "rent unknown"
            bills = f"bills {'included' if lst.get('bills_included') == 'Yes' else 'not included'}"
            room_type = lst.get('room_type') or 'unknown type'
            summary_lines.append(f"{i}. {room_type} room — {rent} ({bills})")

        listings_text = '\n'.join(summary_lines)

        prompt = f"""You are a UK property investment analyst. Analyse the following SpareRoom listings
near postcode {postcode} and provide a clear HMO demand assessment.

SPAREROOM LISTINGS:
{listings_text}

Respond with a JSON object (no markdown, raw JSON only) with exactly these fields:
{{
  "demand": "strong" | "moderate" | "weak",
  "rentRange": "e.g. £450-£650 pcm",
  "roomTypes": "e.g. mostly double rooms, some singles",
  "patterns": "1-2 sentences on patterns worth noting for investors",
  "verdict": "2-3 sentence overall verdict on HMO viability for this postcode"
}}"""

        api_key = os.environ.get('ANTHROPIC_API_KEY', '').strip()
        if not api_key:
            # Rule-based fallback if no AI key
            rents = [lst.get('monthly_rent') for lst in listings if lst.get('monthly_rent')]
            if rents:
                lo, hi = min(rents), max(rents)
                rent_range = f"£{lo}–£{hi} pcm"
            else:
                rent_range = "Unknown"
            bills_included_count = sum(1 for lst in listings if lst.get('bills_included') == 'Yes')
            room_types_raw = [lst.get('room_type', '') for lst in listings if lst.get('room_type')]
            analysis = {
                'demand':    'moderate',
                'rentRange': rent_range,
                'roomTypes': ', '.join(set(room_types_raw)) if room_types_raw else 'Mixed',
                'patterns':  f"{bills_included_count}/{len(listings)} listings include bills. {len(listings)} active listings found near {postcode}.",
                'verdict':   f"Based on {len(listings)} live SpareRoom listings near {postcode} with rents {rent_range}, this area shows activity for HMO investment. Further research recommended.",
            }
            return jsonify({'success': True, 'analysis': analysis})

        result = ai_gateway.complete(
            messages=[{'role': 'user', 'content': prompt}],
            max_tokens=1500,
        )
        raw_text = result['content'].strip()
        # Strip markdown code fences if present
        if raw_text.startswith('```'):
            raw_text = re.sub(r'^```(?:json)?\s*', '', raw_text)
            raw_text = re.sub(r'\s*```$', '', raw_text)

        analysis = json.loads(raw_text)
        return jsonify({'success': True, 'analysis': analysis})

    except json.JSONDecodeError as e:
        app.logger.error(f'HMO analysis JSON parse error: {e}')
        return jsonify({'success': False, 'message': 'AI returned unexpected format'}), 500
    except Exception as e:
        app.logger.error(f'HMO analysis error: {e}')
        return jsonify({'success': False, 'message': 'Error running HMO analysis'}), 500


@app.route('/epc-lookup', methods=['POST'])
@limiter.limit("20 per minute")
def epc_lookup():
    """Look up floor area for a property from the UK EPC Open Data API."""
    try:
        if not request.is_json:
            return jsonify({'success': False, 'message': 'Content-Type must be application/json'}), 400
        data = request.get_json(silent=True) or {}
        address  = sanitize_input(data.get('address', ''), 200)
        postcode = sanitize_input(data.get('postcode', ''), 20)
        if not address and not postcode:
            return jsonify({'success': False, 'message': 'Address or postcode required'}), 400
        floor_area = get_floor_area_from_epc(address, postcode)
        if floor_area:
            return jsonify({'success': True, 'sqm': floor_area})
        return jsonify({'success': False, 'message': 'Floor area not found in EPC register'})
    except Exception as e:
        app.logger.error(f'EPC lookup error: {str(e)}')
        return jsonify({'success': False, 'message': 'EPC lookup failed'}), 500


def get_ai_property_analysis(property_data, calculated_metrics, market_data=None):
    """
    Get AI-powered property deal analysis using Claude (Anthropic).
    Falls back to a rule-based summary if ANTHROPIC_API_KEY is not set.
    """
    def _n(val, default=0):
        """Safely coerce API values (which may be strings) to float."""
        try:
            return float(val) if val is not None else default
        except (TypeError, ValueError):
            return default

    try:
        # ------------------------------------------------------------------ #
        # Build market data context                                            #
        # ------------------------------------------------------------------ #
        market_context = ""
        if market_data and isinstance(market_data, dict):
            source = market_data.get('source', 'Unknown')

            if source == 'PropertyData API':
                estimated_rent    = _n(market_data.get('estimated_rent'))
                rental_confidence = market_data.get('rental_confidence')
                rental_range      = market_data.get('rental_range', {})
                demand_score      = _n(market_data.get('rental_demand_score'))
                price_growth      = market_data.get('price_growth_12m')
                avg_sold          = _n(market_data.get('avg_sold_price'))
                area_score        = _n(market_data.get('area_score'))
                transport_score   = _n(market_data.get('transport_score'))
                rent_comps        = market_data.get('rent_comparables', [])
                sold_comps        = market_data.get('comparable_sales', [])
                sales_val         = market_data.get('sales_valuation', {})

                market_context += f"\nMARKET DATA (PropertyData API - Professional Grade):"

                # Rental valuation
                if estimated_rent:
                    market_context += f"\n- Estimated Market Rent: £{estimated_rent:,.0f}/month (Confidence: {rental_confidence})"
                    if rental_range:
                        low_w  = _n(rental_range.get('low_weekly'))
                        high_w = _n(rental_range.get('high_weekly'))
                        if low_w and high_w:
                            market_context += f" | Range: £{round(low_w*52/12):,}-£{round(high_w*52/12):,}/mo"
                    if demand_score:
                        market_context += f"\n- Rental Demand Score: {demand_score}/10"
                    assumed_rent = _n(property_data.get('monthlyRent'))
                    if assumed_rent and estimated_rent:
                        diff_pct = ((assumed_rent - estimated_rent) / estimated_rent) * 100
                        if abs(diff_pct) > 15:
                            market_context += f"\n  ⚠ Assumed rent is {diff_pct:+.0f}% vs market estimate — verify with local agents"

                # Sales valuation (real house value)
                if sales_val and sales_val.get('estimate'):
                    sv_est  = _n(sales_val['estimate'])
                    sv_conf = sales_val.get('confidence', 'N/A')
                    if sv_est:
                        market_context += f"\n- PropertyData Sales Valuation: £{sv_est:,.0f} (Confidence: {sv_conf})"
                        pp = _n(property_data.get('purchasePrice'))
                        if pp and sv_est:
                            vs_val = ((pp - sv_est) / sv_est) * 100
                            tag = "BELOW" if vs_val < 0 else "ABOVE"
                            market_context += f" → purchase price is {abs(vs_val):.1f}% {tag} estimated value"

                # Price growth + average sold
                if price_growth is not None:
                    market_context += f"\n- 12-Month Price Growth: {_n(price_growth):.1f}%"
                if avg_sold:
                    market_context += f"\n- Average Sold Price: £{avg_sold:,.0f}"
                    pp = _n(property_data.get('purchasePrice'))
                    if pp and avg_sold:
                        vs_avg = ((pp - avg_sold) / avg_sold) * 100
                        market_context += f" (purchase price is {vs_avg:+.1f}% vs average sold)"

                # Area scores
                if area_score:
                    market_context += f"\n- Area Quality Score: {area_score}/10"
                if transport_score:
                    market_context += f"\n- Transport Links Score: {transport_score}/10"

                # Real rent comparables
                if rent_comps:
                    market_context += f"\n- Rental Comparables ({len(rent_comps)} nearby lettings used for estimate):"
                    for i, rc in enumerate(rent_comps[:5], 1):
                        mr   = _n(rc.get('monthly_rent'))
                        addr = rc.get('address', 'Nearby property')
                        date = rc.get('date', 'N/A')
                        dist = rc.get('distance_miles')
                        line = f"\n  {i}. {addr}: £{mr:,.0f}/mo" if mr else f"\n  {i}. {addr}"
                        if dist:
                            line += f" ({_n(dist):.1f} miles away)"
                        if date and date != 'N/A':
                            line += f" — {date}"
                        market_context += line

                # Real sold comparables
                if sold_comps:
                    market_context += f"\n- Sold Comparables ({len(sold_comps)} recent sales):"
                    for i, sc in enumerate(sold_comps[:5], 1):
                        market_context += (
                            f"\n  {i}. {sc.get('address', 'Nearby property')}: "
                            f"£{_n(sc.get('price', 0)):,.0f} — {sc.get('type', 'N/A')} "
                            f"({sc.get('bedrooms', '?')} bed) on {sc.get('date', 'N/A')}"
                        )

            elif source == 'Land Registry':
                avg_price    = _n(market_data.get('average_price'))
                trend        = market_data.get('price_trend', {})
                recent_sales = market_data.get('recent_sales', [])

                if avg_price:
                    market_context += f"\nMARKET DATA (Land Registry - Government Sold Prices):"
                    market_context += f"\n- Average Sold Price (12 months): £{avg_price:,.0f}"
                    pp = _n(property_data.get('purchasePrice'))
                    if pp and avg_price:
                        vs_avg = ((pp - avg_price) / avg_price) * 100
                        market_context += f" (purchase price is {vs_avg:+.1f}% vs average)"
                if trend:
                    market_context += f"\n- Price Trend: {trend.get('trend', 'stable')} ({_n(trend.get('change_percent')):.1f}% change)"
                if recent_sales:
                    market_context += "\n- Recent Comparable Sales:"
                    for i, sale in enumerate(recent_sales[:3], 1):
                        market_context += f"\n  {i}. £{_n(sale.get('price')):,.0f} on {str(sale.get('date', ''))[:10]} - {sale.get('street', 'N/A')}"
            else:
                market_context = "\nMARKET DATA: Limited data available for this postcode"

        if not market_context:
            market_context = "\nMARKET DATA: No external market data available — rely on local knowledge"

    except Exception as _ctx_err:
        app.logger.warning(f"[AI] Market context build failed ({_ctx_err}), proceeding without it")
        market_context = "\nMARKET DATA: Could not format market data — review calculated metrics above"

    # ------------------------------------------------------------------ #
    # Strategy-specific context                                            #
    # ------------------------------------------------------------------ #
    deal_type = property_data.get('dealType', 'BTL')
    strategy_context = ""
    # Frontend-sent BRRRR phase breakdown (takes priority over legacy brr_metrics)
    fe_brrrr = property_data.get('_brrrrContext') or {}
    if deal_type == 'BRR' and fe_brrrr:
        # Rich 6-phase BRRRR context produced by the Next.js calculations engine.
        # Gives Claude the full financial picture so verdict/strengths/risks can
        # reference capital recycling %, refurb uplift ×, money-left, etc.
        def _fmt(n):
            try:
                return f"£{int(float(n)):,}" if n is not None else "£0"
            except (TypeError, ValueError):
                return "£0"
        strategy_context = f"""
BRRRR DEAL — 6-PHASE BREAKDOWN:

Phase 1 — Acquisition
- Purchase price:             {_fmt(property_data.get('purchasePrice'))}
- Total acquisition cost:     {_fmt(fe_brrrr.get('acquisitionCost'))}  (price + SDLT + legal + survey)

Phase 2 — Refurbishment
- Refurb budget:              {_fmt(fe_brrrr.get('refurbBudget'))}
- Contingency buffer:         {_fmt(fe_brrrr.get('refurbContingency'))}
- Holding costs during void:  {_fmt(fe_brrrr.get('refurbHoldingCost'))}
- Refurb total:               {_fmt(fe_brrrr.get('refurbTotal'))}

Phase 3 — Bridging Finance
- Interest:                   {_fmt(fe_brrrr.get('bridgingInterest'))}
- Arrangement + exit fees:    {_fmt(fe_brrrr.get('bridgingFees'))}
- Bridging total:             {_fmt(fe_brrrr.get('bridgingTotal'))}

Phase 4 — Refinance
- After Repair Value (ARV):   {_fmt(fe_brrrr.get('arv'))}   (basis: {fe_brrrr.get('arvBasis') or 'n/a'})
- Refinanced BTL mortgage:    {_fmt(fe_brrrr.get('refinancedMortgage'))}
- Refinance rate:             {fe_brrrr.get('postRefinanceRate', 0):.2f}%
- Arrangement + valuation:    {_fmt(fe_brrrr.get('refinanceFees'))}

Phase 5 — Capital Flow
- Total cash invested:        {_fmt(fe_brrrr.get('totalCashInvested'))}
- Capital returned:           {_fmt(fe_brrrr.get('capitalReturned'))}
- Money LEFT IN DEAL:         {_fmt(fe_brrrr.get('moneyLeftInDeal'))}   ← the investor's locked-in capital
- CAPITAL RECYCLED:           {float(fe_brrrr.get('capitalRecycledPct') or 0):.1f}%  (target 80%+ for repeatable BRRRR)

Phase 6 — Uplift Metrics
- Equity gained (forced):     {_fmt(fe_brrrr.get('equityGained'))}
- Refurb uplift ratio:        {float(fe_brrrr.get('refurbUpliftRatio') or 0):.2f}×  (target 1.5×+ for strong deals)

WHEN ANALYSING THIS BRRRR DEAL:
- Evaluate the deal ON THE BRRRR SCALE, not standard BTL. Cashflow and
  yield on purchase are SECONDARY — the primary questions are:
    1. How much capital was recycled at refinance? (>80% is excellent)
    2. Is money-left-in-deal small enough to fund the next deal?
    3. Does the refurb uplift justify the bridging cost & risk?
    4. Is post-refinance cashflow still viable given the larger debt?
- Reference the exact numbers above in strengths/risks — do not be generic.
- If capital recycled < 50% OR money left > £30k, flag it as a risk.
- If refurb uplift ratio < 1.5×, warn the investor the refurb may not
  justify the effort — a lighter flip or standard BTL could beat it."""
    elif deal_type == 'BRR':
        brr = calculated_metrics.get('brr_metrics', {})
        if brr:
            strategy_context = f"""
BRR STRATEGY METRICS:
- Refurb Cost: £{brr.get('refurb_cost', 0):,}
- After Repair Value (ARV): £{brr.get('arv', 0):,}
- Money Left In: £{brr.get('money_left_in', 0):,}
- BRR ROI: {brr.get('brr_roi', 0):.1f}%
- Equity Released: £{brr.get('equity_released', 0):,}"""
    elif deal_type == 'FLIP':
        flip = calculated_metrics.get('flip_metrics', {})
        if flip:
            # Pull richer fields threaded from the Next.js engine (flipComputed),
            # with graceful fallbacks to the legacy Flask-computed keys so Claude
            # never sees £0 when the frontend has not yet been wired up.
            _pt   = flip.get('preTaxProfit',        flip.get('profit', 0))
            _post = flip.get('postTaxProfit',       _pt)
            _roi  = flip.get('postTaxROI',          flip.get('flip_roi', 0))
            _tt   = flip.get('taxType',             'cgt')
            _tl   = flip.get('taxLiability',        0)
            _tr   = flip.get('taxRateUsed',         0)
            _score      = flip.get('dealScore',       0)
            _scoreLabel = flip.get('dealScoreLabel',  'n/a')
            _s70  = bool(flip.get('passesSimple70',  False))
            _x70  = bool(flip.get('passesStrict70',  False))
            _smao = flip.get('simpleMAO',           0)
            _xmao = flip.get('strictMAO',           0)
            _pct  = flip.get('percentOfARV',        0)
            _cap  = flip.get('totalCapitalInvested', flip.get('total_costs', 0))
            _hold = flip.get('holdingCostsTotal',   flip.get('holding_finance', 0))
            _exit = flip.get('exitCostsTotal',      flip.get('selling_costs', 0))
            _fin  = flip.get('financeTotal',        0)
            _ref  = flip.get('refurbTotal',         flip.get('refurb_cost', 0))
            _mo   = flip.get('holdingMonths',       flip.get('holding_months', 6))
            _arv  = flip.get('arv', 0)
            _tax_label = (
                f"Corporation Tax @ {float(_tr or 0):.0f}% = £{int(float(_tl or 0)):,}"
                if _tt == 'ct'
                else f"Capital Gains Tax @ {float(_tr or 0):.0f}% = £{int(float(_tl or 0)):,}"
            )
            _s70_str = "PASS" if _s70 else "FAIL"
            _x70_str = "PASS" if _x70 else "FAIL"
            strategy_context = f"""
FLIP STRATEGY METRICS (UK 2024/25):
- After Repair Value (ARV): £{int(float(_arv or 0)):,}
- Purchase price as % of ARV: {float(_pct or 0):.1f}% (target ≤ 70%)
- Refurb Budget (incl. contingency): £{int(float(_ref or 0)):,}
- Holding period: {int(float(_mo or 0))} months — carry cost £{int(float(_hold or 0)):,}
- Finance cost over project: £{int(float(_fin or 0)):,}
- Exit costs (agent + legal + marketing): £{int(float(_exit or 0)):,}

PROFITABILITY:
- Pre-tax profit: £{int(float(_pt or 0)):,}
- Tax treatment: {_tax_label}
- Post-tax profit: £{int(float(_post or 0)):,}
- Post-tax ROI on capital invested (£{int(float(_cap or 0)):,}): {float(_roi or 0):.1f}%

70% RULE CHECK:
- Simple MAO (ARV×0.7 − refurb): £{int(float(_smao or 0)):,} — {_s70_str}
- Strict MAO (ARV×0.7 − ALL non-purchase costs): £{int(float(_xmao or 0)):,} — {_x70_str}

DEAL SCORE: {int(float(_score or 0))}/100 ({_scoreLabel})
— scored on profit margin, post-tax ROI, 70% rule, refurb uplift, and timeline risk."""
    elif deal_type == 'HMO':
        _a4    = calculated_metrics.get('article_4', {})
        _is_a4 = _a4.get('is_article_4', False)
        _a4_kn = _a4.get('known', True)
        if _is_a4:
            _a4_line = (
                "⚠️ ARTICLE 4 IN FORCE: Planning Permission required for C3→C4 HMO conversion. "
                "Consider C3→C3b social/supported housing lease as an alternative (no PP needed)."
            )
        elif not _a4_kn:
            _a4_line = "Article 4 status UNCONFIRMED for this postcode — verify with local council before converting."
        else:
            _a4_line = (
                "No Article 4 — Permitted Development applies. "
                "Mandatory HMO Licence required for 5+ occupants (£500–1,500 fee, 5-year term)."
            )
        strategy_context = f"""
HMO STRATEGY:
- Room Count: {property_data.get('roomCount', 'N/A')}
- Avg Room Rate: £{property_data.get('avgRoomRate', 0)}/month
- Planning/Licensing: {_a4_line}"""
    elif deal_type == 'R2SA':
        r2sa = calculated_metrics.get('r2sa_metrics', {})
        if r2sa:
            strategy_context = f"""
RENT-TO-SA STRATEGY:
- Monthly Rent to Landlord: £{r2sa.get('monthly_rent_paid', 0):,}
- Monthly SA Revenue: £{r2sa.get('sa_monthly_revenue', 0):,}
- Monthly Operating Costs (cleaning/utilities/platform ~30%%): £{r2sa.get('monthly_op_costs', 0):,}
- Monthly Profit: £{r2sa.get('monthly_profit', 0):,}
- Setup/Furnishing Costs: £{r2sa.get('setup_costs', 0):,}
- ROI on Setup Costs: {r2sa.get('r2sa_roi', 0):.1f}%%
- Note: Investor rents from landlord and sublets as short-term SA (Airbnb/Booking.com). No purchase required."""
    elif deal_type == 'DEV':
        # Property Development — full feasibility appraisal threaded from
        # the Next.js engine via _devContext. Yields/cashflow are zero for
        # build-to-sell schemes; the AI must analyse on profit-on-cost,
        # LTGDV, IRR, and residual land value instead.
        dev = property_data.get('_devContext') or {}
        def _fmt(n):
            try:
                return f"£{int(float(n)):,}" if n is not None else "£0"
            except (TypeError, ValueError):
                return "£0"
        def _pct(n, dp=1):
            try:
                return f"{float(n or 0):.{dp}f}%"
            except (TypeError, ValueError):
                return "0.0%"
        flag_lines = "\n".join(
            f"  - [{(f.get('severity') or 'info').upper()}] {f.get('message') or ''}"
            for f in (dev.get('flags') or [])
        ) or "  - (none)"
        cost_stack_lines = "\n".join(
            f"  - {line.get('label')}: {_fmt(line.get('amount'))} ({float(line.get('percentOfTDC') or 0):.1f}% of TDC)"
            for line in (dev.get('costStack') or [])
        ) or "  - (cost stack unavailable)"
        unit_lines = "\n".join(
            f"  - {u.get('numberOfUnits')}× {u.get('unitType')} @ {u.get('avgSizeM2')}m² · "
            f"{_fmt(u.get('salePricePerUnit'))}/unit · GDV {_fmt(u.get('gdv'))}"
            for u in (dev.get('unitLines') or [])
        ) or "  - (no unit mix supplied)"
        strategy_context = f"""
PROPERTY DEVELOPMENT — FULL FEASIBILITY APPRAISAL:

Scheme summary:
- Construction type:           {dev.get('constructionType') or property_data.get('devConstructionType') or 'n/a'}
- Total units:                 {dev.get('totalUnits') or 0}
- Total GIA:                   {dev.get('totalGIA') or 0} m²
- Avg £/m² GDV:                {_fmt(dev.get('avgGDVPerM2'))}
- Affordable trigger (≥10):    {'YES' if dev.get('affordableHousingTriggered') else 'NO'}

Unit mix:
{unit_lines}

GDV & profit:
- Gross Development Value:     {_fmt(dev.get('totalGDV'))}
- Total Development Cost:      {_fmt(dev.get('totalDevelopmentCost'))}
- Net profit:                  {_fmt(dev.get('grossProfit'))}
- Profit on COST:              {_pct(dev.get('profitOnCost'))}    (RICS target ≥ 20%; lender floor 15%)
- Profit on GDV:               {_pct(dev.get('profitOnGDV'))}    (target ≥ 15%)

Cost stack (by category):
{cost_stack_lines}

Detailed cost breakdown:
- Professional fees inside that category:
    Architect {_fmt(dev.get('feeArchitect'))} · Structural {_fmt(dev.get('feeStructural'))} · QS {_fmt(dev.get('feeQS'))} · PM {_fmt(dev.get('feePM'))}
    Planning consultant {_fmt(dev.get('feePlanningConsultant'))} · Building control {_fmt(dev.get('feeBuildingControl'))} · NHBC {_fmt(dev.get('feeWarranty'))}
    SAP/EPC {_fmt(dev.get('feeSapEpc'))} · Party wall {_fmt(dev.get('feePartyWall'))}
- Planning obligations breakdown:
    CIL {_fmt(dev.get('cilTotal'))} · S106 {_fmt(dev.get('s106Total'))} · Building Regs {_fmt(dev.get('buildingRegsFee'))} · Planning app fee {_fmt(dev.get('planningAppFee'))}
- Exit / sales breakdown:
    Agent fee {_fmt(dev.get('salesAgentFee'))} · Sales legal {_fmt(dev.get('salesLegalTotal'))} · Marketing+show-home {_fmt(dev.get('marketingTotal'))} (show home capex {_fmt(dev.get('showHomeCost'))})

Finance:
- Facility size:               {_fmt(dev.get('financeFacilityLoan'))}   (LTC {_pct(dev.get('ltc'))})
- Day-1 advance vs land:       {_fmt(dev.get('financeDay1Drawdown'))}
- Total interest:              {_fmt(dev.get('financeInterest'))}    (50% avg-utilisation basis)
- Sales overrun interest:      {_fmt(dev.get('financeSalesOverrunInterest'))}    (extra rolled-up if sales window > facility allowance)
- Lender valuation fee:        {_fmt(dev.get('financeValuationFee'))}
- Arrangement + exit + monit.: {_fmt((dev.get('financeArrangementFee') or 0) + (dev.get('financeExitFee') or 0) + (dev.get('financeMonitoringTotal') or 0))}
- Peak funding:                {_fmt(dev.get('peakFunding'))}
- Rolled-up:                   {'YES' if dev.get('financeRolledUp') else 'NO (serviced monthly)'}
- Rate / Term:                 {float(dev.get('financeRateUsed') or 0):.2f}% over {dev.get('financeTermMonths') or 0} months

Sales programme:
- Sales period:                {float(dev.get('salesPeriodMonths') or 0):.1f} months
- Absorption rate:             {float(dev.get('absorptionRatePerMonth') or 0):.2f} units/month
- Implied period (units÷rate): {float(dev.get('impliedSalesPeriodMonths') or 0):.1f} months
- VAT applicable:              {'YES' if dev.get('vatApplicable') else 'NO (new-build residential zero-rated)'}

Leverage & equity:
- LTGDV:                       {_pct(dev.get('ltgdv'))}    (lender appetite caps ~70%; >75% rare)
- Equity required:             {_fmt(dev.get('equityRequired'))}
- ROE:                         {_pct(dev.get('roe'))}
- Annualised ROI:              {_pct(dev.get('annualisedROI'))}
- IRR (annualised):            {_pct(dev.get('irr'))}    (institutional target ≥ 20%)

Residual land value (RICS blue-book back-solve at {dev.get('rlvProfitTargetPercent') or 20}% profit-on-cost):
- Investor's price:            {_fmt(dev.get('acquisitionPrice'))}
- RLV (max viable):            {_fmt(dev.get('residualLandValue'))}
- Margin / (Premium):          {_fmt(dev.get('landPremiumOverAsk'))}    {'(margin of safety)' if (dev.get('landPremiumOverAsk') or 0) >= 0 else '(OVER-PAYING vs RLV)'}

Engine deal score: {dev.get('dealScore') or 0}/100 ({dev.get('dealScoreLabel') or 'n/a'})

Viability flags:
{flag_lines}

WHEN ANALYSING THIS DEVELOPMENT:
- This is a BUILD-TO-SELL appraisal, not a rental hold. Ignore yield,
  cash-on-cash, monthly cashflow — they are zero by design. Anchor your
  verdict on profit-on-cost, LTGDV, IRR, and the RLV margin of safety.
- Reference the EXACT figures above. Do not be generic.
- Profit on cost <15% = WALK AWAY (lenders won't fund). 15-20% =
  REVIEW (renegotiate land or find efficiencies). 20%+ = PROCEED.
- LTGDV >70% = funding package will be tight; >75% = unlikely to clear
  development credit. Comment specifically.
- If the RLV is below the investor's purchase price, flag the over-payment
  £ figure prominently in risks and recommend renegotiation or value
  engineering as the first next step.
- If affordable housing is triggered (≥10 units) and the scheme has not
  modelled a discount, warn that NPPF + Local Plan will impose 20–40% of
  units at 50%-of-market — re-run the appraisal with provision before
  committing capital.
- For planning route: comment on construction type vs typical planning
  pathway (new-build → Full PP usually; conversion → may have PD rights
  under Class MA / Class Q; refurb → minor works only).
- SAP/EPC sign-off: comment if SAP/EPC line is zero — required for
  Building Regs sign-off (~£300-£800/unit). If left out, total cost is
  understated.
- Party wall: if scheme is terraced/semi/abutting (most urban infill),
  the party wall line typically £1.5k-£5k per affected boundary. If
  blank on a non-greenfield site, flag the omission.
- Planning application fee: 2025 schedule is £293 minor + £578/unit for
  major dwelling schemes. If zero on a real application, flag.
- Lender valuation fee: every dev facility has one (~£1k-£2k). If zero,
  the finance cost is understated.
- Sales programme: if the sales-overrun interest line is > 0, the
  facility term is shorter than the marketing window — extra rolled-up
  interest is eroding profit. Recommend either extending the facility
  or raising absorption rate. Cite the absolute £ overrun number.
- Absorption rate < 0.5 units/month is slow for UK schemes; verify
  market demand. Typical is 1-2 units/month.
- VAT: new-build residential is zero-rated, developers reclaim input
  VAT. Mixed-use/conversion (5%)/commercial (20%) follow different
  rules — if VAT flag set, remind user to check costs net and GDV with
  VAT on commercial units."""

    # ── Airroi SA market data (appended to strategy context if available) ──
    if deal_type in ('R2SA', 'SA') and AIRROI_AVAILABLE and airroi_service:
        try:
            _airroi_mkt = airroi_service.get_market_summary(property_data.get('postcode', ''))
            if _airroi_mkt and _airroi_mkt.get('avgNightlyRate', 0) > 0:
                _user_rate = float(property_data.get('saNightlyRate', 0) or 0)
                _mkt_rate = _airroi_mkt['avgNightlyRate']
                _rate_comparison = (
                    'above market' if _user_rate > _mkt_rate * 1.05
                    else 'below market' if _user_rate < _mkt_rate * 0.95
                    else 'in line with market'
                )
                strategy_context += f"""

AIRROI SHORT-LET MARKET DATA:
- Avg nightly rate: £{_mkt_rate:,.0f}
- Avg occupancy: {_airroi_mkt.get('avgOccupancyRate', 0):.0f}%
- Avg monthly revenue: £{_airroi_mkt.get('avgMonthlyRevenue', 0):,.0f}
- RevPAR: £{_airroi_mkt.get('revPAR', 0):,.0f}
- Avg stay length: {_airroi_mkt.get('avgLengthOfStay', 0):.1f} nights
- Active listings: {_airroi_mkt.get('totalActiveListings', 0):.0f}
- User rate vs market: {_rate_comparison}"""
        except Exception as _airroi_err:
            print(f"[AI] Airroi data for prompt failed (non-blocking): {_airroi_err}")

    # ------------------------------------------------------------------ #
    # Benchmarks for this deal type (to give Claude context)              #
    # ------------------------------------------------------------------ #
    benchmarks = {
        'BTL':  {'gross_yield': 6.0,  'cashflow': 200, 'coc': 8.0},
        'HMO':  {'gross_yield': 10.0, 'cashflow': 400, 'coc': 12.0},
        'BRR':  {'gross_yield': 6.0,  'cashflow': 200, 'coc': 8.0},
        'FLIP': {'gross_yield': 0,    'cashflow': 0,   'coc': 15.0},
        'R2SA': {'gross_yield': 0,    'cashflow': 500, 'coc': 50.0},
        # Development is appraised on profit-on-cost / IRR rather than
        # rental yields. The numbers below are passthrough — actual
        # benchmarks live in the development strategy_context block.
        'DEV':  {'gross_yield': 0,    'cashflow': 0,   'coc': 25.0},
    }.get(deal_type, {'gross_yield': 6.0, 'cashflow': 200, 'coc': 8.0})

    # ------------------------------------------------------------------ #
    # Postcode-level benchmark from Metalyzi Benchmark Database           #
    # ------------------------------------------------------------------ #
    postcode_benchmark = get_benchmark_for_postcode(
        property_data.get('postcode', ''),
        property_data.get('property_type', 'all'),
        property_data.get('bedrooms')
    )
    benchmark_context = format_benchmark_context(
        postcode_benchmark,
        deal_gross_yield=_n(calculated_metrics.get('gross_yield')),
        purchase_price=_n(property_data.get('purchasePrice'))
    )

    # ------------------------------------------------------------------ #
    # Article 4 planning context for the prompt                           #
    # ------------------------------------------------------------------ #
    _a4p      = calculated_metrics.get('article_4', {})
    _is_a4p   = _a4p.get('is_article_4', False)
    _a4p_kn   = _a4p.get('known', True)
    _a4p_note = _a4p.get('note', '')
    _a4p_cncl = _a4p.get('council', 'local council')

    # ── Metalyzi Article 4 engine (new) ──────────────────────────────────
    # When the Next.js /api/analyse route supplies `_article4Engine`, it
    # reflects the authoritative Supabase `article4_areas` snapshot
    # (council, direction type, effective date, impact, planning URL,
    # data source). We prefer it over the legacy Flask-computed block so
    # the AI prompt and the frontend Article4Card stay consistent.
    _a4e = property_data.get('_article4Engine') or {}
    _a4e_status = (_a4e.get('status') or '').lower() if _a4e else ''
    _a4e_areas  = _a4e.get('areas') or [] if _a4e else []
    _a4e_summary = _a4e.get('summary') or '' if _a4e else ''
    _a4e_primary = _a4e_areas[0] if _a4e_areas else None
    _a4e_engine_active   = _a4e_status == 'active'
    _a4e_engine_proposed = _a4e_status in ('proposed', 'consultation')
    _a4e_engine_none     = _a4e_status == 'none'
    _a4e_engine_unknown  = _a4e_status == 'unknown' or _a4e_status == ''
    # Prefer engine's council name when a match exists.
    if _a4e_primary:
        _a4p_cncl = _a4e_primary.get('councilName') or _a4p_cncl

    if _a4e_engine_active and _a4e_primary:
        _dir  = _a4e_primary.get('directionType') or 'C3→C4 HMO restriction'
        _eff  = _a4e_primary.get('effectiveDate') or 'unspecified'
        _imp  = _a4e_primary.get('impactDescription') or ''
        _url  = _a4e_primary.get('councilPlanningUrl') or ''
        planning_status = (
            f"YES — Article 4 Direction IS in force (source: Metalyzi Article 4 database). "
            f"Council: {_a4p_cncl}. Direction: {_dir}. Effective: {_eff}. "
            f"{_imp} "
            f"HMO conversion (C3→C4) requires Full Planning Permission — not just a licence."
        )
        if _url:
            planning_status += f" Council planning page: {_url}."
        planning_hmo_instruction = (
            "Because Article 4 IS in force (verified in the Metalyzi database): if the strategy is HMO, "
            "explain clearly that planning permission is required (PP fee ~£234 + architect/solicitor ~£1,500-3,000 total, "
            "outcome uncertain). Strongly suggest C3→C3b social/supported housing lease as the primary "
            "Article 4-compliant alternative (no planning needed, guaranteed LA rent £500-900/room/month, "
            "3-7 year lease). Include this guidance in next_steps."
        )
    elif _a4e_engine_proposed and _a4e_primary:
        _cend = _a4e_primary.get('consultationEndDate') or 'unspecified'
        _imp  = _a4e_primary.get('impactDescription') or ''
        _url  = _a4e_primary.get('councilPlanningUrl') or ''
        planning_status = (
            f"PROPOSED — {_a4p_cncl} is currently consulting on an Article 4 direction (source: Metalyzi). "
            f"Consultation ends: {_cend}. "
            f"{_imp} "
            f"If adopted, HMO conversion (C3→C4) in this area will require Full Planning Permission."
        )
        if _url:
            planning_status += f" Council planning page: {_url}."
        planning_hmo_instruction = (
            "Article 4 is PROPOSED — if the investor proceeds with HMO, they should plan for the risk that "
            "the direction is adopted mid-conversion. Recommend: (1) monitor the consultation outcome, "
            "(2) apply for planning permission pre-emptively, or (3) pivot to C3→C3b social housing lease "
            "as an Article 4-safe alternative. Flag this uncertainty prominently in risks."
        )
    elif _a4e_engine_none:
        planning_status = (
            f"NO — No Article 4 restrictions found for this postcode in the Metalyzi Article 4 database. "
            f"Permitted Development applies for C3→C4 HMO conversion (up to 6 people). "
            f"Always verify with the local planning authority before committing."
        )
        if deal_type == 'HMO':
            planning_hmo_instruction = (
                "Because there is NO Article 4, explain the HMO licensing process in next_steps: "
                "Mandatory HMO Licence required for 5+ occupants — apply to local council, fee ~£500-1,500 "
                "(varies by council), valid 5 years. Property must meet HMO standards: fire doors (FD30s), "
                "interconnected smoke alarms, min room size 6.51 m² per person, adequate kitchen/bathroom "
                "facilities. Also advise checking for Additional or Selective Licensing in this area."
            )
        else:
            planning_hmo_instruction = (
                "No Article 4 — HMO is available as an alternative strategy if the investor changes approach."
            )
    # ── Fallback to legacy Flask block when engine gave us nothing ───────
    elif _is_a4p:
        planning_status = f"YES — Article 4 Direction IS in force ({_a4p_note}). HMO conversion (C3→C4) requires Full Planning Permission — not just a licence."
        planning_hmo_instruction = (
            "Because Article 4 IS in force: if the strategy is HMO, explain clearly that "
            "planning permission is required (PP fee ~£234 + architect/solicitor ~£1,500-3,000 total, outcome uncertain). "
            "Strongly suggest C3→C3b social/supported housing lease as the primary Article 4-compliant alternative "
            "(no planning needed, guaranteed LA rent £500-900/room/month, 3-7 year lease). "
            "Include this guidance in next_steps."
        )
    elif not _a4p_kn or _a4e_engine_unknown:
        planning_status = f"UNCONFIRMED — this postcode is not in the Metalyzi Article 4 database. Investor MUST verify with {_a4p_cncl} before converting to HMO."
        planning_hmo_instruction = (
            "Article 4 status is unconfirmed. Advise the investor to check with the local planning authority "
            "before any HMO conversion. Include this as the first next_step."
        )
    else:
        planning_status = f"NO — No Article 4 restrictions in force. Permitted Development applies for C3→C4 HMO conversion (up to 6 people)."
        if deal_type == 'HMO':
            planning_hmo_instruction = (
                "Because there is NO Article 4, explain the HMO licensing process in next_steps: "
                "Mandatory HMO Licence required for 5+ occupants — apply to local council, fee ~£500-1,500 (varies by council), "
                "valid 5 years. Property must meet HMO standards: fire doors (FD30s), interconnected smoke alarms, "
                "min room size 6.51 m² per person, adequate kitchen/bathroom facilities. "
                "Also advise checking for Additional or Selective Licensing in this area."
            )
        else:
            planning_hmo_instruction = (
                "No Article 4 — HMO is available as an alternative strategy if the investor changes approach."
            )

    # ------------------------------------------------------------------ #
    # Build the prompt                                                     #
    # ------------------------------------------------------------------ #
    prompt = f"""You are an expert UK property investment analyst specialising in buy-to-let, \
HMO, BRR, flip, rent-to-SA, and property development strategies. Analyse the deal below and return a JSON object.

== PROPERTY ==
Address:        {property_data.get('address', 'N/A')}
Postcode:       {property_data.get('postcode', 'N/A')}
Type:           {property_data.get('property_type', 'N/A')}
Bedrooms:       {property_data.get('bedrooms', 'N/A')}
Strategy:       {deal_type}
Purchase Price: £{property_data.get('purchasePrice', 0):,}
Monthly Rent:   £{property_data.get('monthlyRent', 0):,}

== CALCULATED METRICS ==
Gross Yield:        {calculated_metrics.get('gross_yield', 0)}%  (benchmark ≥ {benchmarks['gross_yield']}%)
Net Yield:          {calculated_metrics.get('net_yield', 0)}%
Monthly Cashflow:   £{calculated_metrics.get('monthly_cashflow', 0):,.0f}  (benchmark ≥ £{benchmarks['cashflow']}/mo)
Cash-on-Cash:       {calculated_metrics.get('cash_on_cash', 0)}%  (benchmark ≥ {benchmarks['coc']}%)
Annual Net Income:  £{calculated_metrics.get('net_annual_income', 0)}
Monthly Mortgage:   £{calculated_metrics.get('monthly_mortgage', 0)}
Deal Score:         {calculated_metrics.get('deal_score', 0)}/100
System Verdict:     {calculated_metrics.get('verdict', 'REVIEW')}
{strategy_context}
{market_context}
{benchmark_context}

== PLANNING & ARTICLE 4 ==
Article 4 Direction: {planning_status}
Council:             {_a4p_cncl}
Instruction:         {planning_hmo_instruction}

== INSTRUCTIONS ==
{REGULATORY_CONTEXT}
Return ONLY a valid JSON object — no markdown, no code fences, no extra text.
Be specific: reference actual figures, the specific postcode/area, and the strategy.
Do NOT use generic filler. If a metric is weak, say so plainly.
The Article 4 planning data above is REAL — reference it accurately in your analysis.

JSON schema (use arrays — no HTML, no <br>, no bullet characters):
{{
  "verdict": "<2-3 sentences: clear overall assessment referencing key figures>",
  "strengths": ["<strength 1>", "<strength 2>", "<strength 3>", "<strength 4>"],
  "risks": ["<risk 1>", "<risk 2>", "<risk 3>", "<risk 4>"],
  "area": "<2-3 sentences: specific to the postcode — rental demand, tenant profile, comparable areas, growth prospects>",
  "next_steps": ["<step 1>", "<step 2>", "<step 3>", "<step 4>", "<step 5 — Article 4 / licensing if HMO>"]
}}"""

    # ------------------------------------------------------------------ #
    # Call Claude if API key is available                                  #
    # ------------------------------------------------------------------ #
    api_key = os.environ.get('ANTHROPIC_API_KEY', '').strip()
    ai_response = None
    if api_key:
        try:
            # Explicit 75s timeout: bound the AI call so the request
            # falls through to the heuristic fallback instead of hanging,
            # which previously caused the empty "AI insights couldn't be
            # generated" card to surface after a long stall.
            result = ai_gateway.complete(
                messages=[{"role": "user", "content": prompt}],
                max_tokens=2000,
                timeout=75.0,
                context=property_data.get('_intelligenceContext') if isinstance(property_data, dict) else None,
            )
            raw = result['content'].strip()
            # Strip any accidental markdown fences
            if raw.startswith('```'):
                raw = re.sub(r'^```[a-z]*\n?', '', raw)
                raw = re.sub(r'\n?```$', '', raw)
            ai_response = json.loads(raw)
            app.logger.info(f"[AI] Claude analysis successful for {property_data.get('postcode', '?')}")
        except json.JSONDecodeError as e:
            app.logger.error(f"[AI] Claude returned non-JSON: {e}")
        except Exception as e:
            app.logger.error(f"[AI] Claude API error: {e}")
    else:
        app.logger.warning("[AI] ANTHROPIC_API_KEY not set — using rule-based fallback")

    # If Claude returned a *partial* response (e.g. empty strengths / risks /
    # next_steps), don't ship a blank card to the UI — merge in the
    # heuristic fallback for any missing or empty field. The frontend
    # otherwise hides whole sections that arrive empty (the "missing
    # Strengths / Risks / Next Steps cards" bug). This keeps Claude's
    # output where present and only fills in the gaps.

    # ------------------------------------------------------------------ #
    # Rule-based fallback (no API key / API error)                        #
    # ------------------------------------------------------------------ #
    def _f(v, default=0.0):
        try: return float(v) if v is not None else default
        except (TypeError, ValueError): return default

    verdict    = calculated_metrics.get('verdict', 'REVIEW')
    score      = int(_f(calculated_metrics.get('deal_score', 50)))
    gross      = _f(calculated_metrics.get('gross_yield', 0))
    cashflow   = _f(calculated_metrics.get('monthly_cashflow', 0))
    coc        = _f(calculated_metrics.get('cash_on_cash', 0))
    postcode   = property_data.get('postcode', 'this area')

    # Article 4 fallback guidance
    _fb_a4     = calculated_metrics.get('article_4', {})
    _fb_is_a4  = _fb_a4.get('is_article_4', False)
    _fb_a4_kn  = _fb_a4.get('known', True)

    if deal_type == 'HMO':
        if _fb_is_a4:
            _a4_risk_line = (
                "• ⚠️ Article 4 Direction in force — planning permission required before converting to HMO (C4 use class)"
            )
            _a4_step = (
                "5. Article 4 is in force: obtain planning permission (£234 fee + ~£1,500-3,000 total) "
                "before converting to HMO — OR lease to a housing association as C3b social housing "
                "(no PP needed, guaranteed LA rent)"
            )
        elif not _fb_a4_kn:
            _a4_risk_line = "• Article 4 status unconfirmed — verify with local council before HMO conversion"
            _a4_step = "5. Verify Article 4 status with local planning authority before committing to HMO conversion"
        else:
            _a4_risk_line = "• Mandatory HMO Licence required for 5+ occupants — budget £500-1,500 fee (5-year term)"
            _a4_step = (
                "5. Apply for Mandatory HMO Licence (5+ occupants) from local council — "
                "fee £500-1,500, property must meet fire safety and room-size standards"
            )
    else:
        if _fb_is_a4:
            _a4_risk_line = "• Article 4 in force — if switching to HMO strategy, planning permission will be required"
            _a4_step = "5. Note: Article 4 applies — any future HMO conversion needs planning permission; consider C3b social housing as alternative"
        elif not _fb_a4_kn:
            _a4_risk_line = "• Article 4 status unconfirmed for this postcode — verify if considering HMO in future"
            _a4_step = "5. Confirm Article 4 status with local council if considering HMO as an alternative strategy"
        else:
            _a4_risk_line = "• No Article 4 — HMO conversion via Permitted Development is an option if numbers improve"
            _a4_step = "5. Consider HMO as an alternative strategy — no Article 4 barrier, just standard licensing required"

    if verdict == 'PROCEED':
        fallback = {
            "verdict": (
                f"Strong deal scoring {score}/100. The gross yield of {gross:.1f}% beats the "
                f"{benchmarks['gross_yield']}% benchmark and monthly cashflow of £{cashflow:,.0f} "
                f"exceeds the £{benchmarks['cashflow']} target, supporting a PROCEED recommendation."
            ),
            "strengths": [
                f"Gross yield of {gross:.1f}% is above the {benchmarks['gross_yield']}% benchmark",
                f"Monthly cashflow of £{cashflow:,.0f} provides a meaningful financial buffer",
                f"Cash-on-cash return of {coc:.1f}% indicates efficient capital deployment",
                f"Deal score of {score}/100 meets investment criteria",
            ],
            "risks": [
                "Void periods and unexpected maintenance could erode cashflow",
                "Mortgage rate rises will compress net yield — stress-test at 6%+",
                "Verify advertised rent against local comparables before committing",
                _a4_risk_line.lstrip('• '),
            ],
            "area": (
                f"{postcode} shows sufficient rental demand to support the assumed rent. "
                "Verify tenant demand with local letting agents and check comparable listings."
            ),
            "next_steps": [
                "Confirm achievable rent with 2-3 local letting agents",
                "Arrange a viewing and independent RICS survey (£400-600)",
                "Obtain mortgage Decision in Principle at current rates",
                "Instruct a solicitor for preliminary searches",
                _a4_step.split('. ', 1)[-1] if '. ' in _a4_step else _a4_step,
            ],
        }
    elif verdict == 'REVIEW':
        if _fb_is_a4 and deal_type != 'HMO':
            _alt_strategy = "social housing C3b lease (Article 4 area — no planning needed)"
        elif not _fb_is_a4 and deal_type != 'HMO':
            _alt_strategy = "HMO or BRR"
        else:
            _alt_strategy = "BRR or social housing lease"
        fallback = {
            "verdict": (
                f"Borderline deal scoring {score}/100. The yield of {gross:.1f}% and cashflow of "
                f"£{cashflow:,.0f}/month are below target benchmarks — further due diligence or "
                f"price negotiation is required before proceeding."
            ),
            "strengths": [
                "Property may have value-add potential through refurbishment or strategy change",
                "Some metrics are close to benchmark — a small price reduction could make it work",
                f"{postcode} may offer longer-term capital growth",
                f"Could work as {_alt_strategy} if current figures are marginal",
            ],
            "risks": [
                f"Gross yield of {gross:.1f}% is below the {benchmarks['gross_yield']}% minimum",
                f"Monthly cashflow of £{cashflow:,.0f} leaves little buffer for voids or repairs",
                "Overpaying vs comparable sales would worsen the position",
                _a4_risk_line.lstrip('• '),
            ],
            "area": (
                f"{postcode} warrants careful research — confirm rental demand and "
                "recent comparable sales before assuming the projected rent is achievable."
            ),
            "next_steps": [
                "Research 5+ comparable rentals and 5+ recent sold prices in the postcode",
                "Attempt to negotiate the purchase price down by 5-10%",
                f"Model the deal as {_alt_strategy} to check if alternative strategies work",
                "Get a local letting agent's written opinion on achievable rent",
                _a4_step.split('. ', 1)[-1] if '. ' in _a4_step else _a4_step,
            ],
        }
    else:
        fallback = {
            "verdict": (
                f"Weak deal scoring {score}/100. Gross yield of {gross:.1f}% and cashflow of "
                f"£{cashflow:,.0f}/month are materially below target — this deal does not meet "
                "minimum investment criteria and should be avoided."
            ),
            "strengths": [
                "Physical asset provides some security",
                "May suit a different buyer profile (e.g. owner-occupier)",
                "Could be revisited if the purchase price drops significantly",
            ],
            "risks": [
                f"Gross yield of {gross:.1f}% is well below the {benchmarks['gross_yield']}% target",
                f"Cashflow of £{cashflow:,.0f}/month is insufficient — risk of negative cashflow",
                "Capital at risk if the market softens",
                _a4_risk_line.lstrip('• '),
            ],
            "area": (
                f"{postcode} may have good fundamentals but this specific deal is mispriced. "
                "Continue searching the same area for better-value stock."
            ),
            "next_steps": [
                "Do not proceed with this deal at the current asking price",
                "Calculate the maximum price that delivers a 6%+ gross yield",
                "Either submit a significantly lower offer or walk away",
                "Set Rightmove/Zoopla alerts for similar properties at lower prices",
                _a4_step.split('. ', 1)[-1] if '. ' in _a4_step else _a4_step,
            ],
        }

    # ── Merge Claude response (where present) with the heuristic fallback ──
    # If Claude succeeded, prefer its content; only fill from `fallback` when
    # the AI response is missing or empty for a given key. This guarantees
    # the response ALWAYS has populated strengths / risks / next_steps /
    # verdict / area arrays so the frontend's "Strengths / Risks / Next
    # Steps" cards never silently disappear.
    if ai_response and isinstance(ai_response, dict):
        merged = dict(fallback)
        for k, v in ai_response.items():
            if v is None:
                continue
            if isinstance(v, list) and len(v) == 0:
                continue              # keep heuristic for empty arrays
            if isinstance(v, str) and not v.strip():
                continue              # keep heuristic for empty strings
            merged[k] = v
        return merged

    return fallback

@app.route('/ai-analyze', methods=['POST'])
@limiter.limit("5 per minute")  # Lower limit for AI analysis
def ai_analyze():
    """
    Full AI-powered deal analysis
    1. Checks subscription gate (if REQUIRE_SUBSCRIPTION=true)
    2. Calculates all financial metrics
    3. Gets AI-enhanced insights
    4. Returns comprehensive analysis
    """
    try:
        if not request.is_json:
            return jsonify({'success': False, 'message': 'Content-Type must be application/json'}), 400

        data = request.get_json(silent=True)
        if not data:
            return jsonify({'success': False, 'message': 'Invalid JSON data'}), 400

        # ── Subscription gate ──────────────────────────────────────────────
        if os.environ.get('REQUIRE_SUBSCRIPTION', '').lower() == 'true':
            user_email = (
                request.headers.get('X-User-Email', '')
                or str(data.get('userEmail', ''))
            ).strip().lower()
            if not check_subscription(user_email):
                return jsonify({
                    'success': False,
                    'code': 'subscription_required',
                    'message': 'An active subscription is required to run analyses. Please upgrade your plan.',
                }), 403
        # ──────────────────────────────────────────────────────────────────
        
        # Validate required fields (only purchasePrice is truly required)
        if 'purchasePrice' not in data or data['purchasePrice'] is None or data['purchasePrice'] == '':
            return jsonify({'success': False, 'message': 'Missing required field: purchasePrice'}), 400
        
        # Set defaults for optional fields
        if not data.get('dealType') or data['dealType'] is None or data['dealType'] == '':
            data['dealType'] = 'BTL'  # Default to Buy-to-Let
        
        app.logger.info(f"[ai-analyze] Processing request with purchasePrice: {data.get('purchasePrice')}, dealType: {data.get('dealType')}")
        
        if not data.get('address') or data['address'] is None:
            data['address'] = 'Unknown Address'
        
        if not data.get('postcode') or data['postcode'] is None:
            # Try to extract postcode from address
            addr = data['address']
            postcode_match = re.search(r'([A-Z]{1,2}\d[A-Z\d]?\s?\d[A-Z]{2})', addr, re.IGNORECASE)
            if postcode_match:
                data['postcode'] = postcode_match.group(1).upper()
                app.logger.info(f"Extracted postcode from address: {data['postcode']}")
            else:
                data['postcode'] = 'N/A'
                app.logger.warning("No postcode provided - proceeding without market data")
        
        # Estimate monthly rent if not provided
        if not data.get('monthlyRent') or data['monthlyRent'] == 0:
            data['monthlyRent'] = int(data['purchasePrice'] * 0.005)
            app.logger.info(f"Estimated monthly rent: £{data['monthlyRent']}")
        
        # Step 1: Calculate financial metrics
        app.logger.info(f"[ai-analyze] Calling analyze_deal with data: {data}")
        calculated_metrics = analyze_deal(data)
        app.logger.info(f"[ai-analyze] analyze_deal completed successfully")
        
        # Step 2: Get market data (PropertyData primary, Land Registry fallback)
        postcode = data.get('postcode', '').strip().upper()
        bedrooms = int(data.get('bedrooms', 3) or 3)
        market_data = {}
        
        if postcode and validate_postcode(postcode):
            # Try PropertyData API first (premium data)
            if property_data.is_configured():
                try:
                    market_data = get_propertydata_context(postcode, bedrooms)
                    market_data['source'] = 'PropertyData API'
                    app.logger.info(f"Using PropertyData for {postcode}")
                except Exception as e:
                    app.logger.warning(f'PropertyData API failed: {e}')
                    market_data = {}
            
            # Fallback to Land Registry if PropertyData unavailable
            if not market_data or 'error' in market_data:
                try:
                    sold_prices = land_registry.get_sold_prices(postcode, limit=5)
                    price_trend = land_registry.get_price_trend(postcode)
                    avg_price = land_registry.get_average_price(postcode, months=12)
                    
                    # Add rent estimate so rent_comparables fallback has data
                    rent_est = _estimate_rent_from_land_registry(postcode, bedrooms)
                    market_data = {
                        'source': 'Land Registry',
                        'recent_sales': sold_prices,
                        'price_trend': price_trend,
                        'average_price': avg_price,
                        'estimated_rent': rent_est.get('estimated_monthly_rent') if rent_est else None,
                        'rental_confidence': 'Low'
                    }
                    app.logger.info(f"Using Land Registry for {postcode}")
                except Exception as e:
                    app.logger.warning(f'Could not fetch Land Registry data: {e}')
                    market_data = {'source': 'None', 'error': 'Market data unavailable'}
        
        # Step 3: Get AI insights (with market data)
        ai_insights = get_ai_property_analysis(data, calculated_metrics, market_data)

        # ------------------------------------------------------------------ #
        # SOLD COMPARABLES                                                     #
        # Priority: PropertyData real sales → Land Registry → empty           #
        # ------------------------------------------------------------------ #
        sold_comparables = market_data.get('comparable_sales', [])
        if not sold_comparables and market_data.get('recent_sales'):
            sold_comparables = [
                {
                    'address': f"{s.get('street', 'Similar property')}, {postcode}",
                    'price': s.get('price', 0),
                    'bedrooms': bedrooms,
                    'date': s.get('date', 'N/A'),
                    'type': data.get('property_type', 'House').title(),
                    'source': 'Land Registry'
                }
                for s in market_data['recent_sales'][:5]
                if s.get('price')
            ]

        # ------------------------------------------------------------------ #
        # RENT COMPARABLES                                                     #
        # Priority: PropertyData real lettings → market estimate → empty      #
        # ------------------------------------------------------------------ #
        rent_comparables = market_data.get('rent_comparables', [])
        if not rent_comparables and market_data.get('estimated_rent'):
            # We have a market estimate but no individual comparables
            src = market_data.get('source', 'Market estimate')
            rent_comparables = [
                {
                    'address': f"{bedrooms}-bed property, {postcode}",
                    'monthly_rent': market_data['estimated_rent'],
                    'bedrooms': bedrooms,
                    'source': src,
                    'confidence': market_data.get('rental_confidence', 'N/A')
                }
            ]

        # ------------------------------------------------------------------ #
        # HOUSE VALUATION                                                      #
        # Priority: PropertyData valuation → Land Registry avg → none        #
        # ------------------------------------------------------------------ #
        house_valuation = market_data.get('sales_valuation')
        if not house_valuation:
            avg_sold = market_data.get('avg_sold_price') or market_data.get('average_price')
            if avg_sold:
                house_valuation = {
                    'estimate': int(avg_sold),
                    'confidence': 'low',
                    'source': 'Land Registry area average',
                    'note': 'Based on recent sold prices in postcode area — not property-specific.'
                }
            else:
                house_valuation = {
                    'estimate': None,
                    'confidence': None,
                    'source': None,
                    'note': 'No external valuation available. Commission a RICS survey for an accurate figure.'
                }

        # Always attach the purchase price for vs-valuation comparison
        if house_valuation is not None:
            house_valuation['purchase_price'] = float(data.get('purchasePrice', 0))

        # Combine results
        results = {
            **calculated_metrics,
            'ai_verdict': ai_insights.get('verdict', ''),
            'ai_strengths': ai_insights.get('strengths', []),
            'ai_risks': ai_insights.get('risks', []),
            'ai_area': ai_insights.get('area', ''),
            'ai_next_steps': ai_insights.get('next_steps', []),
            'sold_comparables': sold_comparables,
            'rent_comparables': rent_comparables,
            'house_valuation': house_valuation,
            'avg_sold_price': market_data.get('avg_sold_price'),
            'market_source': market_data.get('source', 'None')
        }
        
        return jsonify({
            'success': True,
            'results': results
        })
        
    except ValueError as e:
        return jsonify({
            'success': False,
            'message': f'Validation error: {str(e)}'
        }), 400
    
    except Exception as e:
        import traceback
        error_trace = traceback.format_exc()
        app.logger.error(f'AI analysis error: {str(e)}')
        app.logger.error(f'AI analysis traceback: {error_trace}')
        return jsonify({
            'success': False,
            'message': f'An error occurred during AI analysis: {str(e)}'
        }), 500

# ────────────────────────────────────────────────────────────────────────
# AI Area Analysis — focused, data-rich, structured 5-section response.
# Replaces the terse 2-3-sentence "area" field that came back from the
# main analyze_deal AI prompt.
# ────────────────────────────────────────────────────────────────────────
def _area_cache_key(district: str, strategy: str, context: dict) -> str:
    # The narrative contains deal-specific figures and source availability.
    # A district/strategy key alone can return another property's analysis.
    import hashlib
    fingerprint = hashlib.sha256(
        json.dumps(context, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode()
    ).hexdigest()
    return f'area_analysis::v7::{district.upper()}::{strategy.upper()}::{fingerprint}'


# ── Phase 3: anchor-proximity helpers ───────────────────────────────────────
# For HMO: distance to universities + major teaching hospitals — these are
# the sharer-demand engines. For R2SA: distance to airports, mainline rail
# and tourist hotspots — short-let demand drivers.
import math as _math

def _haversine_miles(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in statute miles."""
    R = 3958.8
    phi1, phi2 = _math.radians(lat1), _math.radians(lat2)
    dphi = _math.radians(lat2 - lat1)
    dlambda = _math.radians(lon2 - lon1)
    a = _math.sin(dphi / 2) ** 2 + _math.cos(phi1) * _math.cos(phi2) * _math.sin(dlambda / 2) ** 2
    return R * 2 * _math.asin(_math.sqrt(a))


# Process-lifetime cache — postcode locations never change so cache forever.
_POSTCODE_LATLON_CACHE: dict = {}

def _postcode_latlon(postcode: str):
    """Return (lat, lon) for a UK postcode via postcodes.io. Cached in
    memory. Returns None on any failure."""
    if not postcode:
        return None
    key = postcode.replace(' ', '').upper()
    if key in _POSTCODE_LATLON_CACHE:
        return _POSTCODE_LATLON_CACHE[key]
    try:
        resp = requests.get(f'https://api.postcodes.io/postcodes/{key}', timeout=5)
        if resp.status_code != 200:
            return None
        result = resp.json().get('result') or {}
        lat, lon = result.get('latitude'), result.get('longitude')
        if lat is None or lon is None:
            return None
        out = (float(lat), float(lon))
        _POSTCODE_LATLON_CACHE[key] = out
        return out
    except Exception as e:
        app.logger.info(f'[postcode-latlon] {key} failed: {e}')
        return None


# ── UK Universities — top sharer-demand anchors for HMO strategy ───────────
# Coordinates approximate the main campus centroid. Includes student count
# (rounded to nearest 1k) to help Claude weight the demand signal.
UK_UNIVERSITIES = [
    # London
    {'name': 'University College London (UCL)', 'lat': 51.5246, 'lon': -0.1340, 'students': 50000, 'tier': 'russell-group'},
    {'name': "King's College London", 'lat': 51.5114, 'lon': -0.1163, 'students': 33000, 'tier': 'russell-group'},
    {'name': 'Imperial College London', 'lat': 51.4988, 'lon': -0.1749, 'students': 22000, 'tier': 'russell-group'},
    {'name': 'London School of Economics', 'lat': 51.5145, 'lon': -0.1167, 'students': 12000, 'tier': 'russell-group'},
    {'name': 'Queen Mary, University of London', 'lat': 51.5246, 'lon': -0.0405, 'students': 32000, 'tier': 'russell-group'},
    {'name': 'City, University of London', 'lat': 51.5283, 'lon': -0.1024, 'students': 20000},
    {'name': 'University of Westminster', 'lat': 51.5174, 'lon': -0.1419, 'students': 19000},
    {'name': 'University of Greenwich', 'lat': 51.4827, 'lon': 0.0067, 'students': 21000},
    {'name': 'Goldsmiths, University of London', 'lat': 51.4742, 'lon': -0.0354, 'students': 10000},
    {'name': 'Brunel University London', 'lat': 51.5325, 'lon': -0.4731, 'students': 16000},
    # North-West
    {'name': 'University of Manchester', 'lat': 53.4668, 'lon': -2.2339, 'students': 40000, 'tier': 'russell-group'},
    {'name': 'Manchester Metropolitan University', 'lat': 53.4720, 'lon': -2.2403, 'students': 38000},
    {'name': 'Salford University', 'lat': 53.4877, 'lon': -2.2740, 'students': 22000},
    {'name': 'University of Liverpool', 'lat': 53.4051, 'lon': -2.9658, 'students': 23000, 'tier': 'russell-group'},
    {'name': 'Liverpool John Moores University', 'lat': 53.4060, 'lon': -2.9683, 'students': 25000},
    {'name': 'Lancaster University', 'lat': 54.0098, 'lon': -2.7864, 'students': 16000, 'tier': 'russell-group'},
    # Yorkshire / North-East
    {'name': 'University of Leeds', 'lat': 53.8067, 'lon': -1.5550, 'students': 38000, 'tier': 'russell-group'},
    {'name': 'Leeds Beckett University', 'lat': 53.8217, 'lon': -1.5500, 'students': 25000},
    {'name': 'University of Sheffield', 'lat': 53.3811, 'lon': -1.4878, 'students': 30000, 'tier': 'russell-group'},
    {'name': 'Sheffield Hallam University', 'lat': 53.3782, 'lon': -1.4626, 'students': 31000},
    {'name': 'University of York', 'lat': 53.9462, 'lon': -1.0563, 'students': 20000, 'tier': 'russell-group'},
    {'name': 'University of Newcastle', 'lat': 54.9805, 'lon': -1.6147, 'students': 28000, 'tier': 'russell-group'},
    {'name': 'Northumbria University', 'lat': 54.9805, 'lon': -1.6080, 'students': 35000},
    {'name': 'Durham University', 'lat': 54.7651, 'lon': -1.5757, 'students': 19000, 'tier': 'russell-group'},
    # Midlands
    {'name': 'University of Birmingham', 'lat': 52.4508, 'lon': -1.9305, 'students': 38000, 'tier': 'russell-group'},
    {'name': 'Birmingham City University', 'lat': 52.4862, 'lon': -1.8902, 'students': 32000},
    {'name': 'University of Nottingham', 'lat': 52.9385, 'lon': -1.1957, 'students': 35000, 'tier': 'russell-group'},
    {'name': 'Nottingham Trent University', 'lat': 52.9542, 'lon': -1.1530, 'students': 35000},
    {'name': 'University of Leicester', 'lat': 52.6206, 'lon': -1.1239, 'students': 20000},
    {'name': 'University of Warwick', 'lat': 52.3793, 'lon': -1.5615, 'students': 28000, 'tier': 'russell-group'},
    {'name': 'Coventry University', 'lat': 52.4070, 'lon': -1.5046, 'students': 32000},
    {'name': 'Loughborough University', 'lat': 52.7656, 'lon': -1.2330, 'students': 19000},
    # South-West / South
    {'name': 'University of Bristol', 'lat': 51.4585, 'lon': -2.6021, 'students': 28000, 'tier': 'russell-group'},
    {'name': 'University of the West of England', 'lat': 51.5005, 'lon': -2.5471, 'students': 32000},
    {'name': 'University of Bath', 'lat': 51.3793, 'lon': -2.3270, 'students': 19000},
    {'name': 'University of Exeter', 'lat': 50.7361, 'lon': -3.5354, 'students': 28000, 'tier': 'russell-group'},
    {'name': 'University of Plymouth', 'lat': 50.3753, 'lon': -4.1382, 'students': 19000},
    {'name': 'University of Southampton', 'lat': 50.9358, 'lon': -1.3974, 'students': 25000, 'tier': 'russell-group'},
    {'name': 'University of Portsmouth', 'lat': 50.7984, 'lon': -1.1018, 'students': 28000},
    {'name': 'University of Brighton', 'lat': 50.8270, 'lon': -0.1335, 'students': 19000},
    {'name': 'University of Sussex', 'lat': 50.8657, 'lon': -0.0876, 'students': 19000},
    # East Anglia
    {'name': 'University of Cambridge', 'lat': 52.2043, 'lon': 0.1218, 'students': 24000, 'tier': 'russell-group'},
    {'name': 'Anglia Ruskin University', 'lat': 52.2050, 'lon': 0.1378, 'students': 35000},
    {'name': 'University of East Anglia', 'lat': 52.6219, 'lon': 1.2415, 'students': 18000},
    {'name': 'University of Essex', 'lat': 51.8779, 'lon': 0.9410, 'students': 18000},
    # Oxford / Reading
    {'name': 'University of Oxford', 'lat': 51.7548, 'lon': -1.2544, 'students': 26000, 'tier': 'russell-group'},
    {'name': 'Oxford Brookes University', 'lat': 51.7551, 'lon': -1.2253, 'students': 17000},
    {'name': 'University of Reading', 'lat': 51.4413, 'lon': -0.9419, 'students': 17000},
    # Scotland
    {'name': 'University of Edinburgh', 'lat': 55.9444, 'lon': -3.1883, 'students': 35000, 'tier': 'russell-group'},
    {'name': 'Heriot-Watt University', 'lat': 55.9116, 'lon': -3.3221, 'students': 16000},
    {'name': 'University of Glasgow', 'lat': 55.8721, 'lon': -4.2880, 'students': 30000, 'tier': 'russell-group'},
    {'name': 'University of Strathclyde', 'lat': 55.8616, 'lon': -4.2425, 'students': 23000},
    {'name': 'University of Dundee', 'lat': 56.4570, 'lon': -2.9783, 'students': 16000},
    {'name': 'University of Aberdeen', 'lat': 57.1644, 'lon': -2.1018, 'students': 14000},
    {'name': 'University of St Andrews', 'lat': 56.3398, 'lon': -2.7967, 'students': 10000},
    # Wales
    {'name': 'Cardiff University', 'lat': 51.4878, 'lon': -3.1788, 'students': 33000, 'tier': 'russell-group'},
    {'name': 'Swansea University', 'lat': 51.6079, 'lon': -3.9826, 'students': 20000},
    {'name': 'Aberystwyth University', 'lat': 52.4159, 'lon': -4.0653, 'students': 8000},
    # Northern Ireland
    {'name': "Queen's University Belfast", 'lat': 54.5847, 'lon': -5.9341, 'students': 25000, 'tier': 'russell-group'},
    {'name': 'Ulster University', 'lat': 54.6072, 'lon': -5.9259, 'students': 27000},
]


# ── UK Major Teaching Hospitals — key healthcare-worker demand anchors ─────
UK_HOSPITALS = [
    # London
    {'name': "St Thomas' Hospital", 'lat': 51.4988, 'lon': -0.1195, 'staff': 13000},
    {'name': 'Royal London Hospital', 'lat': 51.5180, 'lon': -0.0594, 'staff': 8500},
    {'name': "King's College Hospital", 'lat': 51.4683, 'lon': -0.0936, 'staff': 13000},
    {'name': 'University College Hospital (UCLH)', 'lat': 51.5246, 'lon': -0.1356, 'staff': 11000},
    {'name': "Guy's Hospital", 'lat': 51.5040, 'lon': -0.0866, 'staff': 8000},
    {'name': 'Charing Cross Hospital', 'lat': 51.4870, 'lon': -0.2197, 'staff': 5500},
    {'name': 'Hammersmith Hospital', 'lat': 51.5163, 'lon': -0.2369, 'staff': 5000},
    {'name': 'Great Ormond Street Hospital', 'lat': 51.5226, 'lon': -0.1198, 'staff': 4500},
    # North
    {'name': 'Manchester Royal Infirmary', 'lat': 53.4623, 'lon': -2.2253, 'staff': 8000},
    {'name': 'Salford Royal Hospital', 'lat': 53.4868, 'lon': -2.3197, 'staff': 7000},
    {'name': 'Wythenshawe Hospital', 'lat': 53.3917, 'lon': -2.2914, 'staff': 6000},
    {'name': 'Royal Liverpool University Hospital', 'lat': 53.4068, 'lon': -2.9624, 'staff': 7000},
    {'name': 'Aintree University Hospital', 'lat': 53.4615, 'lon': -2.9444, 'staff': 4500},
    {'name': 'Leeds General Infirmary', 'lat': 53.8014, 'lon': -1.5523, 'staff': 7500},
    {'name': "St James's University Hospital, Leeds", 'lat': 53.8104, 'lon': -1.5236, 'staff': 6500},
    {'name': 'Sheffield Northern General Hospital', 'lat': 53.4108, 'lon': -1.4774, 'staff': 7000},
    {'name': 'Royal Hallamshire Hospital, Sheffield', 'lat': 53.3760, 'lon': -1.4926, 'staff': 5500},
    {'name': 'Royal Victoria Infirmary, Newcastle', 'lat': 54.9817, 'lon': -1.6171, 'staff': 8000},
    {'name': 'Freeman Hospital, Newcastle', 'lat': 55.0021, 'lon': -1.5944, 'staff': 5500},
    {'name': 'Hull Royal Infirmary', 'lat': 53.7415, 'lon': -0.3563, 'staff': 5500},
    # Midlands
    {'name': 'Queen Elizabeth Hospital, Birmingham', 'lat': 52.4540, 'lon': -1.9418, 'staff': 8500},
    {'name': 'Heartlands Hospital, Birmingham', 'lat': 52.4823, 'lon': -1.8195, 'staff': 5000},
    {'name': 'Nottingham City Hospital', 'lat': 52.9740, 'lon': -1.1872, 'staff': 8000},
    {'name': 'Queen Medical Centre, Nottingham', 'lat': 52.9416, 'lon': -1.1832, 'staff': 9000},
    {'name': 'Leicester Royal Infirmary', 'lat': 52.6300, 'lon': -1.1409, 'staff': 7500},
    {'name': 'University Hospital Coventry', 'lat': 52.4194, 'lon': -1.4400, 'staff': 7500},
    # South / South-West
    {'name': 'Bristol Royal Infirmary', 'lat': 51.4576, 'lon': -2.5969, 'staff': 7000},
    {'name': 'Southmead Hospital, Bristol', 'lat': 51.4920, 'lon': -2.6005, 'staff': 6500},
    {'name': 'Royal United Hospital, Bath', 'lat': 51.3941, 'lon': -2.3839, 'staff': 4500},
    {'name': 'University Hospital Southampton', 'lat': 50.9332, 'lon': -1.4326, 'staff': 11000},
    {'name': 'Queen Alexandra Hospital, Portsmouth', 'lat': 50.8474, 'lon': -1.0681, 'staff': 7500},
    {'name': 'Royal Sussex County Hospital, Brighton', 'lat': 50.8205, 'lon': -0.1188, 'staff': 5500},
    {'name': 'Royal Devon and Exeter Hospital', 'lat': 50.7290, 'lon': -3.5077, 'staff': 8000},
    {'name': 'Derriford Hospital, Plymouth', 'lat': 50.4174, 'lon': -4.1133, 'staff': 7000},
    # East
    {'name': "Addenbrooke's Hospital, Cambridge", 'lat': 52.1751, 'lon': 0.1397, 'staff': 11000},
    {'name': 'Norfolk and Norwich University Hospital', 'lat': 52.6195, 'lon': 1.2218, 'staff': 8000},
    # Oxford
    {'name': 'John Radcliffe Hospital, Oxford', 'lat': 51.7641, 'lon': -1.2210, 'staff': 13000},
    # Scotland
    {'name': 'Edinburgh Royal Infirmary', 'lat': 55.9216, 'lon': -3.1397, 'staff': 8500},
    {'name': 'Queen Elizabeth University Hospital, Glasgow', 'lat': 55.8631, 'lon': -4.3361, 'staff': 10000},
    {'name': 'Glasgow Royal Infirmary', 'lat': 55.8657, 'lon': -4.2348, 'staff': 6500},
    {'name': 'Aberdeen Royal Infirmary', 'lat': 57.1390, 'lon': -2.1340, 'staff': 7000},
    {'name': 'Ninewells Hospital, Dundee', 'lat': 56.4642, 'lon': -3.0379, 'staff': 6000},
    # Wales
    {'name': 'University Hospital of Wales, Cardiff', 'lat': 51.5054, 'lon': -3.1929, 'staff': 8500},
    # Northern Ireland
    {'name': 'Royal Victoria Hospital, Belfast', 'lat': 54.5905, 'lon': -5.9519, 'staff': 7000},
]


# ── UK Transport Hubs — short-let demand anchors ───────────────────────────
UK_TRANSPORT_HUBS = [
    # Airports — major
    {'name': 'Heathrow Airport', 'lat': 51.4700, 'lon': -0.4543, 'type': 'airport-major', 'pax_m': 80},
    {'name': 'Gatwick Airport', 'lat': 51.1537, 'lon': -0.1821, 'type': 'airport-major', 'pax_m': 47},
    {'name': 'Manchester Airport', 'lat': 53.3537, 'lon': -2.2750, 'type': 'airport-major', 'pax_m': 30},
    {'name': 'Stansted Airport', 'lat': 51.8860, 'lon': 0.2389, 'type': 'airport-major', 'pax_m': 28},
    {'name': 'Luton Airport', 'lat': 51.8747, 'lon': -0.3683, 'type': 'airport-major', 'pax_m': 18},
    {'name': 'Birmingham Airport', 'lat': 52.4539, 'lon': -1.7480, 'type': 'airport-major', 'pax_m': 13},
    {'name': 'Edinburgh Airport', 'lat': 55.9500, 'lon': -3.3725, 'type': 'airport-major', 'pax_m': 15},
    {'name': 'Glasgow Airport', 'lat': 55.8642, 'lon': -4.4326, 'type': 'airport-regional', 'pax_m': 8},
    {'name': 'Bristol Airport', 'lat': 51.3827, 'lon': -2.7191, 'type': 'airport-regional', 'pax_m': 10},
    {'name': 'East Midlands Airport', 'lat': 52.8311, 'lon': -1.3281, 'type': 'airport-regional', 'pax_m': 4},
    {'name': 'Liverpool John Lennon Airport', 'lat': 53.3336, 'lon': -2.8497, 'type': 'airport-regional', 'pax_m': 5},
    {'name': 'Newcastle Airport', 'lat': 55.0375, 'lon': -1.6917, 'type': 'airport-regional', 'pax_m': 5},
    {'name': 'Cardiff Airport', 'lat': 51.3967, 'lon': -3.3433, 'type': 'airport-regional', 'pax_m': 1},
    {'name': 'Belfast International Airport', 'lat': 54.6575, 'lon': -6.2158, 'type': 'airport-regional', 'pax_m': 6},
    # Mainline rail
    {'name': "King's Cross Station, London", 'lat': 51.5308, 'lon': -0.1238, 'type': 'mainline-rail'},
    {'name': 'St Pancras International, London', 'lat': 51.5320, 'lon': -0.1265, 'type': 'mainline-rail'},
    {'name': 'Euston Station, London', 'lat': 51.5283, 'lon': -0.1330, 'type': 'mainline-rail'},
    {'name': 'Paddington Station, London', 'lat': 51.5154, 'lon': -0.1755, 'type': 'mainline-rail'},
    {'name': 'Waterloo Station, London', 'lat': 51.5031, 'lon': -0.1132, 'type': 'mainline-rail'},
    {'name': 'Victoria Station, London', 'lat': 51.4952, 'lon': -0.1441, 'type': 'mainline-rail'},
    {'name': 'Liverpool Street Station, London', 'lat': 51.5178, 'lon': -0.0822, 'type': 'mainline-rail'},
    {'name': 'Manchester Piccadilly Station', 'lat': 53.4775, 'lon': -2.2304, 'type': 'mainline-rail'},
    {'name': 'Birmingham New Street Station', 'lat': 52.4778, 'lon': -1.8997, 'type': 'mainline-rail'},
    {'name': 'Leeds Station', 'lat': 53.7950, 'lon': -1.5478, 'type': 'mainline-rail'},
    {'name': 'Edinburgh Waverley', 'lat': 55.9523, 'lon': -3.1893, 'type': 'mainline-rail'},
    {'name': 'Glasgow Central Station', 'lat': 55.8590, 'lon': -4.2576, 'type': 'mainline-rail'},
    {'name': 'Bristol Temple Meads', 'lat': 51.4495, 'lon': -2.5814, 'type': 'mainline-rail'},
    {'name': 'York Station', 'lat': 53.9580, 'lon': -1.0935, 'type': 'mainline-rail'},
    {'name': 'Newcastle Central Station', 'lat': 54.9685, 'lon': -1.6178, 'type': 'mainline-rail'},
    {'name': 'Liverpool Lime Street', 'lat': 53.4078, 'lon': -2.9779, 'type': 'mainline-rail'},
    {'name': 'Cardiff Central Station', 'lat': 51.4756, 'lon': -3.1797, 'type': 'mainline-rail'},
    # Tourist hotspots / city centres
    {'name': 'Edinburgh Old Town (Royal Mile)', 'lat': 55.9495, 'lon': -3.1907, 'type': 'tourist-hub'},
    {'name': 'Bath Spa town centre', 'lat': 51.3811, 'lon': -2.3590, 'type': 'tourist-hub'},
    {'name': 'York Minster / city centre', 'lat': 53.9622, 'lon': -1.0822, 'type': 'tourist-hub'},
    {'name': 'Cambridge town centre / Backs', 'lat': 52.2053, 'lon': 0.1186, 'type': 'tourist-hub'},
    {'name': 'Oxford city centre', 'lat': 51.7520, 'lon': -1.2577, 'type': 'tourist-hub'},
    {'name': "Stratford-upon-Avon (Shakespeare's birthplace)", 'lat': 52.1916, 'lon': -1.7080, 'type': 'tourist-hub'},
    {'name': 'Lake District (Windermere)', 'lat': 54.3804, 'lon': -2.9069, 'type': 'tourist-hub'},
    {'name': 'Brighton seafront', 'lat': 50.8195, 'lon': -0.1357, 'type': 'tourist-hub'},
    {'name': 'Liverpool Albert Dock', 'lat': 53.4007, 'lon': -2.9924, 'type': 'tourist-hub'},
    {'name': 'Greenwich (Royal Observatory)', 'lat': 51.4769, 'lon': -0.0005, 'type': 'tourist-hub'},
]


def get_nearby_anchors(postcode: str, anchors: list, max_miles: float, top_n: int = 4) -> list:
    """Return the top N anchors within max_miles of the postcode, sorted
    closest-first. Returns [] if postcode lookup fails."""
    loc = _postcode_latlon(postcode)
    if not loc:
        return []
    lat, lon = loc
    enriched = []
    for a in anchors:
        d = _haversine_miles(lat, lon, a['lat'], a['lon'])
        if d <= max_miles:
            enriched.append({**a, 'distance_miles': round(d, 2)})
    enriched.sort(key=lambda x: x['distance_miles'])
    return enriched[:top_n]


# ── Planning approval climate per LPA (Phase 2D) ────────────────────────────
# Sources: DLUHC Live tables on planning applications (English Districts +
# Unitary Authorities, latest quarter at time of build), Housing Delivery
# Test results, plus public 5-Year Housing Land Supply (5YHLS) declarations.
#
# Each entry uses a defensible TIER + qualitative bands to avoid fake
# precision. Bands map roughly to:
#   permissive   = >80% major-app approval, fast determination, healthy 5YHLS
#   average      = 70-80% major approval, determination ~13 weeks
#   restrictive  = <70% major approval, slow determination, conservation/AONB/
#                  green-belt pressure, or housing-target overshoot
#
# National benchmark (England, DLUHC Q3 2024):
#   - Major apps:     ~85% approved, avg 14 weeks determination
#   - Minor apps:     ~83% approved, avg 10 weeks
#   - Householder:    ~91% approved, avg 8 weeks
#
# Where applicable, notes 5YHLS status and Housing Delivery Test (HDT)
# outcome — both affect the "tilted balance" in favour of housing
# applications under NPPF para 11d.
PLANNING_CLIMATE_LOOKUP = {
    # ── Permissive / above-average ─────────────────────────────────────
    'liverpool': {
        'tier': 'permissive',
        'major_approval_band': '82-86%',
        'minor_approval_band': '85-89%',
        'determination_weeks': '11-13',
        'hdt_status': 'pass',
        '5yhls': 'maintains 5YHLS as of latest declaration',
        'notes': 'Active brownfield-focused development pipeline; permissive on regeneration sites (Liverpool Waters, Baltic Triangle).',
    },
    'newcastle upon tyne': {
        'tier': 'permissive',
        'major_approval_band': '80-85%',
        'minor_approval_band': '83-87%',
        'determination_weeks': '12-14',
        'hdt_status': 'pass',
        '5yhls': '5YHLS maintained',
        'notes': 'Supportive of urban regeneration; some Article 4 in conservation areas.',
    },
    'salford': {
        'tier': 'permissive',
        'major_approval_band': '80-85%',
        'minor_approval_band': '82-86%',
        'determination_weeks': '12-14',
        'hdt_status': 'pass',
        'notes': 'Aggressive housing target; permissive on tall buildings around MediaCityUK and Chapel Street regeneration.',
    },
    'leeds': {
        'tier': 'permissive',
        'major_approval_band': '78-83%',
        'minor_approval_band': '82-86%',
        'determination_weeks': '13-15',
        'hdt_status': 'pass',
        '5yhls': 'maintains 5YHLS',
        'notes': 'Major regeneration corridor (South Bank, Aire Valley); generally supportive of densification on PDL.',
    },
    'leicester': {
        'tier': 'permissive',
        'major_approval_band': '80-84%',
        'minor_approval_band': '83-87%',
        'determination_weeks': '12-14',
        'hdt_status': 'pass',
    },
    # ── Average / mid-tier ─────────────────────────────────────────────
    'manchester': {
        'tier': 'average',
        'major_approval_band': '75-80%',
        'minor_approval_band': '80-84%',
        'determination_weeks': '13-15',
        'hdt_status': 'pass',
        '5yhls': 'maintains 5YHLS',
        'notes': 'Strong development pipeline (city centre tall buildings, Northern Gateway). Increasing scrutiny on affordable housing %. Active Local Plan review ongoing.',
    },
    'birmingham': {
        'tier': 'average',
        'major_approval_band': '76-81%',
        'minor_approval_band': '82-86%',
        'determination_weeks': '14-16',
        'hdt_status': 'pass',
        '5yhls': '5YHLS maintained (Big City Plan provides direction)',
        'notes': 'Large regeneration programme; backlog at major-app committee can slow determination. Affordable housing target 35%.',
    },
    'sheffield': {
        'tier': 'average',
        'major_approval_band': '74-79%',
        'minor_approval_band': '80-84%',
        'determination_weeks': '13-15',
    },
    'bradford': {
        'tier': 'average',
        'major_approval_band': '76-80%',
        'minor_approval_band': '80-84%',
        'determination_weeks': '12-14',
    },
    'nottingham': {
        'tier': 'average',
        'major_approval_band': '75-80%',
        'minor_approval_band': '80-84%',
        'determination_weeks': '13-15',
    },
    'coventry': {
        'tier': 'average',
        'major_approval_band': '78-82%',
        'minor_approval_band': '81-85%',
        'determination_weeks': '12-14',
    },
    'bristol': {
        'tier': 'average',
        'major_approval_band': '72-77%',
        'minor_approval_band': '78-83%',
        'determination_weeks': '14-17',
        'hdt_status': 'monitor',
        'notes': 'Strong sustainability-led policy; affordable housing target 30%+. Steep terrain + conservation areas common. Local Plan adoption pending.',
    },
    'plymouth': {
        'tier': 'average',
        'major_approval_band': '76-80%',
        'minor_approval_band': '80-84%',
        'determination_weeks': '13-15',
    },
    'cardiff': {
        'tier': 'average',
        'major_approval_band': '76-81%',
        'minor_approval_band': '80-84%',
        'determination_weeks': '13-16',
        'notes': 'Welsh planning regime; LDP-driven. Active growth corridor north of city.',
    },
    'edinburgh': {
        'tier': 'average',
        'major_approval_band': '70-75%',
        'minor_approval_band': '78-82%',
        'determination_weeks': '14-17',
        'notes': 'Scottish planning system (City Plan 2030 in force). World Heritage Site constrains city centre development. Active enforcement.',
    },
    'glasgow': {
        'tier': 'average',
        'major_approval_band': '74-79%',
        'minor_approval_band': '79-83%',
        'determination_weeks': '13-16',
    },
    'wolverhampton': {
        'tier': 'average',
        'major_approval_band': '78-82%',
        'minor_approval_band': '81-85%',
        'determination_weeks': '12-14',
    },
    'sunderland': {
        'tier': 'average',
        'major_approval_band': '78-82%',
        'minor_approval_band': '82-86%',
        'determination_weeks': '12-14',
    },
    'hull': {
        'tier': 'average',
        'major_approval_band': '78-82%',
        'minor_approval_band': '81-85%',
        'determination_weeks': '12-14',
    },
    'reading': {
        'tier': 'average',
        'major_approval_band': '74-79%',
        'minor_approval_band': '78-82%',
        'determination_weeks': '13-16',
    },
    'milton keynes': {
        'tier': 'average',
        'major_approval_band': '76-81%',
        'minor_approval_band': '80-84%',
        'determination_weeks': '12-15',
        'notes': 'New Town heritage; supportive on grid-square infill but conservation in original villages.',
    },
    # ── Restrictive / below-average ─────────────────────────────────────
    'cambridge': {
        'tier': 'restrictive',
        'major_approval_band': '60-68%',
        'minor_approval_band': '72-78%',
        'determination_weeks': '16-20',
        'hdt_status': 'monitor',
        '5yhls': 'shortfall in some years — increases tilted-balance weight on housing',
        'notes': 'Severe green-belt + conservation + employment-land pressure. Joint Local Plan with South Cambridgeshire under review. Highly contested major-app committee.',
    },
    'oxford': {
        'tier': 'restrictive',
        'major_approval_band': '58-66%',
        'minor_approval_band': '70-76%',
        'determination_weeks': '17-22',
        'hdt_status': 'pass',
        'notes': 'Most restrictive Local Plan in UK outside London. Green belt + 17 conservation areas. Working with surrounding districts on cross-boundary housing.',
    },
    'brighton and hove': {
        'tier': 'restrictive',
        'major_approval_band': '62-68%',
        'minor_approval_band': '72-78%',
        'determination_weeks': '16-19',
        'hdt_status': 'monitor',
        'notes': 'Coastal + AONB constraint, tight conservation. South Downs National Park borders the LPA. Very active opposition group culture.',
    },
    'york': {
        'tier': 'restrictive',
        'major_approval_band': '65-72%',
        'minor_approval_band': '74-79%',
        'determination_weeks': '15-18',
        '5yhls': 'historic 5YHLS shortfall — recent Local Plan adoption easing pressure',
        'notes': 'Roman + medieval heritage = severe conservation area constraints. World Heritage Site within the LPA. Local Plan adopted 2023 after lengthy examination.',
    },
    'cornwall': {
        'tier': 'restrictive',
        'major_approval_band': '60-66%',
        'minor_approval_band': '70-76%',
        'determination_weeks': '17-21',
        'notes': 'AONB covers 27% of council area. Active second-home / STR enforcement. Local Plan review increases affordable housing target. 100% Council Tax premium on second homes from Apr 2025.',
    },
    'westminster': {
        'tier': 'restrictive',
        'major_approval_band': '65-72%',
        'minor_approval_band': '74-79%',
        'determination_weeks': '16-20',
        'notes': 'Royal Parks, World Heritage Site, Westminster Abbey conservation area. Highest London land values; most contested planning environment in the UK. Very active enforcement.',
    },
    'kensington and chelsea': {
        'tier': 'restrictive',
        'major_approval_band': '60-68%',
        'minor_approval_band': '72-78%',
        'determination_weeks': '16-20',
        'notes': 'Highest density of conservation areas in England. Article 4 across vast majority of borough. Active enforcement on basements and roof extensions.',
    },
    'camden': {
        'tier': 'restrictive',
        'major_approval_band': '68-73%',
        'minor_approval_band': '75-80%',
        'determination_weeks': '15-18',
    },
    'islington': {
        'tier': 'restrictive',
        'major_approval_band': '70-75%',
        'minor_approval_band': '76-81%',
        'determination_weeks': '14-17',
    },
    'hackney': {
        'tier': 'average',
        'major_approval_band': '72-77%',
        'minor_approval_band': '78-83%',
        'determination_weeks': '14-17',
    },
    'southwark': {
        'tier': 'average',
        'major_approval_band': '74-79%',
        'minor_approval_band': '80-84%',
        'determination_weeks': '14-16',
        'notes': 'Active regeneration (Elephant & Castle, Old Kent Road). Open to tall buildings on Opportunity Areas.',
    },
    'lambeth': {
        'tier': 'average',
        'major_approval_band': '72-77%',
        'minor_approval_band': '78-83%',
        'determination_weeks': '14-17',
    },
    'tower hamlets': {
        'tier': 'average',
        'major_approval_band': '76-81%',
        'minor_approval_band': '80-84%',
        'determination_weeks': '13-16',
        'notes': 'Permissive on tall buildings in Canary Wharf / City Fringe Opportunity Areas. Active major-app pipeline.',
    },
    'newham': {
        'tier': 'permissive',
        'major_approval_band': '78-83%',
        'minor_approval_band': '82-86%',
        'determination_weeks': '12-15',
        'notes': 'Olympic legacy + Royal Docks Opportunity Area. Generally supportive of large schemes meeting affordable target.',
    },
    'bath and north east somerset': {
        'tier': 'restrictive',
        'major_approval_band': '62-68%',
        'minor_approval_band': '70-76%',
        'determination_weeks': '16-19',
        'notes': 'World Heritage Site (Bath). Severe conservation pressure; tight Local Plan. Active STR + HMO planning enforcement.',
    },
    'south cambridgeshire': {
        'tier': 'restrictive',
        'major_approval_band': '64-70%',
        'minor_approval_band': '72-78%',
        'determination_weeks': '15-18',
        'notes': 'Greater Cambridge Joint Local Plan area; massive growth corridor BUT contested via conservation + green-belt.',
    },
    'wiltshire': {
        'tier': 'average',
        'major_approval_band': '72-78%',
        'minor_approval_band': '78-83%',
        'determination_weeks': '14-17',
    },
    'kent county': {
        'tier': 'average',
        'major_approval_band': '74-79%',
        'minor_approval_band': '79-83%',
        'determination_weeks': '14-16',
    },
    'tunbridge wells': {
        'tier': 'restrictive',
        'major_approval_band': '66-72%',
        'minor_approval_band': '74-79%',
        'determination_weeks': '15-18',
        'notes': 'High Weald AONB covers much of borough. Tight Local Plan; conservation focus.',
    },
    'norwich': {
        'tier': 'average',
        'major_approval_band': '74-79%',
        'minor_approval_band': '80-84%',
        'determination_weeks': '13-16',
    },
    'derby': {
        'tier': 'average',
        'major_approval_band': '78-82%',
        'minor_approval_band': '81-85%',
        'determination_weeks': '12-14',
    },
    'stoke-on-trent': {
        'tier': 'permissive',
        'major_approval_band': '80-84%',
        'minor_approval_band': '83-87%',
        'determination_weeks': '11-13',
        'notes': 'Levelling-up regeneration pipeline; supportive of brownfield housing.',
    },
}


def get_planning_climate(council: str) -> dict | None:
    """Return planning approval climate for the council, or None if not in
    the lookup. Caller can render generic 'national average' guidance."""
    key = _normalise_council(council)
    if not key:
        return None
    if key in PLANNING_CLIMATE_LOOKUP:
        return PLANNING_CLIMATE_LOOKUP[key]
    for k, v in PLANNING_CLIMATE_LOOKUP.items():
        if k in key or key in k:
            return v
    return None


# ── PropertyData market signals (Phase 2C) ─────────────────────────────────
def get_dom_signals(postcode: str) -> dict | None:
    """Pull DOM + sale-to-asking ratio + 12m growth from PropertyData.
    Returns None on any failure — caller can skip the section. Cached by
    virtue of the parent area_analysis 24h cache (one PropertyData call
    per district per day max)."""
    if not postcode:
        return None
    try:
        if not property_data.is_configured():
            return None
        trends = property_data.get_market_trends(postcode)
        if not isinstance(trends, dict) or 'data' not in trends:
            return None
        d = trends['data'] or {}
        out = {
            'avg_days_on_market': d.get('avg_days_on_market'),
            'growth_12m': d.get('growth_12m'),
            'growth_5y': d.get('growth_5y'),
            'sales_volume_12m': d.get('sales_volume_12m'),
        }
        # Try to compute sale-to-asking ratio from current asking vs sold avg
        try:
            sold = property_data.get_sold_prices(postcode)
            prices = property_data.get_prices(postcode)
            sold_data = sold.get('data') if isinstance(sold, dict) else None
            avg_sold = None
            if isinstance(sold_data, dict):
                avg_sold = sold_data.get('average')
            asking_list = prices.get('data') if isinstance(prices, dict) else None
            avg_asking = None
            if isinstance(asking_list, list) and asking_list:
                p = [x.get('price', 0) for x in asking_list if isinstance(x, dict) and x.get('price')]
                if p:
                    avg_asking = sum(p) / len(p)
            if avg_sold and avg_asking and avg_asking > 0:
                out['sale_to_asking_ratio_pct'] = round((avg_sold / avg_asking) * 100, 1)
                out['avg_asking_price'] = round(avg_asking, 0)
                out['avg_sold_price'] = round(avg_sold, 0)
        except Exception as inner:
            app.logger.info(f'[dom] sale-to-asking calc skipped: {inner}')

        # Drop None values so the prompt is clean
        return {k: v for k, v in out.items() if v is not None and v != ''}
    except Exception as e:
        app.logger.info(f'[dom] PropertyData call failed: {e}')
        return None


# ── HMO Licensing tier per LPA ──────────────────────────────────────────────
# Mandatory licensing applies UK-wide (5+ unrelated occupants in 2+ households).
# Additional and Selective schemes are council-declared. This is a curated
# subset of UK councils that have notable additional/selective schemes;
# unknown councils default to "mandatory only" guidance with a recommendation
# to check the council's website. Updated against 2024-2025 published schemes.
HMO_LICENSING_LOOKUP = {
    'manchester': {
        'tier': 'additional',
        'scope': 'Additional licensing covers HMOs of 3-4 occupants in 2+ households across designated wards (Fallowfield, Rusholme, Withington, Levenshulme, Hulme, Longsight, Cheetham, parts of Old Trafford/Whalley Range).',
        'selective_areas': 'Selective licensing covers ALL rented properties in parts of Crumpsall, Harpurhey, Moss Side.',
        'fee_range': '£700-£1,300',
        'term_years': 5,
        'last_renewed': '2024',
    },
    'liverpool': {
        'tier': 'selective',
        'scope': 'Citywide Selective Licensing (renewed Apr 2022, runs to Apr 2027) covers ALL private rented properties, including HMOs not caught by mandatory.',
        'fee_range': '£400-£800',
        'term_years': 5,
        'last_renewed': '2022',
    },
    'leeds': {
        'tier': 'additional',
        'scope': 'Additional licensing for HMOs in 4 designated areas: Beeston Hill / Cross Flatts; Burley / Hyde Park / Woodhouse / Headingley; Harehills; parts of LS2 and LS3.',
        'fee_range': '£825-£1,100',
        'term_years': 5,
        'last_renewed': '2022',
    },
    'newcastle upon tyne': {
        'tier': 'additional',
        'scope': 'Additional licensing scheme covering Heaton, Sandyford, Jesmond, Spital Tongues, parts of Fenham — small HMOs (3+ unrelated occupants).',
        'fee_range': '£775-£1,050',
        'term_years': 5,
    },
    'sheffield': {
        'tier': 'additional',
        'scope': 'Additional licensing covers HMOs in city wards including Crookesmoor, Walkley, Broomhill, parts of Sharrow.',
        'fee_range': '£550-£900',
        'term_years': 5,
    },
    'nottingham': {
        'tier': 'selective',
        'scope': 'Citywide Selective Licensing (renewed Dec 2023) covers ALL private rented properties.',
        'fee_range': '£640-£890',
        'term_years': 5,
        'last_renewed': '2023',
    },
    'birmingham': {
        'tier': 'additional',
        'scope': 'Additional licensing in 25 wards (Selly Oak, Edgbaston, Bordesley Green, Aston, Sparkbrook etc) — small HMOs of 3-4 occupants.',
        'fee_range': '£1,025-£1,575',
        'term_years': 5,
    },
    'brighton and hove': {
        'tier': 'additional',
        'scope': 'Citywide Additional Licensing — covers HMOs of 3+ occupants in 2+ households across the entire city.',
        'fee_range': '£625-£1,150',
        'term_years': 5,
    },
    'bristol': {
        'tier': 'additional',
        'scope': 'Additional licensing in Bedminster, Easton, St George — small HMOs (3+ unrelated occupants).',
        'fee_range': '£750-£1,200',
        'term_years': 5,
    },
    'oxford': {
        'tier': 'additional',
        'scope': 'Citywide Additional HMO licensing — all HMOs of 3+ occupants in 2+ households require licence.',
        'fee_range': '£900-£1,400',
        'term_years': 5,
    },
    'cambridge': {
        'tier': 'additional',
        'scope': 'Citywide Additional HMO licensing — all HMOs of 3+ occupants regardless of size.',
        'fee_range': '£850-£1,200',
        'term_years': 5,
    },
    'cardiff': {
        'tier': 'additional',
        'scope': 'Additional licensing in Cathays, Plasnewydd, Roath, Heath — student HMO belt around Cardiff University.',
        'fee_range': '£700-£1,000',
        'term_years': 5,
        'rent_smart_wales': 'Wales requires landlord registration under Rent Smart Wales (separate to HMO licensing).',
    },
    'reading': {
        'tier': 'additional',
        'scope': 'Citywide Additional HMO licensing for HMOs of 3-4 occupants.',
        'fee_range': '£850-£1,100',
        'term_years': 5,
    },
    'coventry': {
        'tier': 'additional',
        'scope': 'Additional licensing in 18 wards including student belt around Coventry University.',
        'fee_range': '£675-£950',
        'term_years': 5,
    },
    'york': {
        'tier': 'additional',
        'scope': 'Additional licensing in Heslington, Hull Road, Heworth, Fishergate, Holgate — student belt around University of York.',
        'fee_range': '£800-£1,050',
        'term_years': 5,
    },
    'kingston upon hull': {
        'tier': 'selective',
        'scope': 'Selective Licensing in 13 designated areas covering ALL private rented stock; additional HMO licensing in some.',
        'fee_range': '£550-£800',
        'term_years': 5,
    },
    'bradford': {
        'tier': 'selective',
        'scope': 'Selective licensing in Manningham, Heaton, Toller, Bradford Moor.',
        'fee_range': '£500-£750',
        'term_years': 5,
    },
    'plymouth': {
        'tier': 'additional',
        'scope': 'Additional licensing across most of the urban area — small HMOs (3+ occupants).',
        'fee_range': '£700-£950',
        'term_years': 5,
    },
    'norwich': {
        'tier': 'additional',
        'scope': 'Citywide additional HMO licensing.',
        'fee_range': '£800-£1,100',
        'term_years': 5,
    },
    'lambeth': {
        'tier': 'additional+selective',
        'scope': 'Additional HMO + Selective licensing across the borough — covers HMOs of 3+ AND all rented houses in designated areas.',
        'fee_range': '£900-£1,500',
        'term_years': 5,
    },
    'newham': {
        'tier': 'additional+selective',
        'scope': 'Borough-wide Additional Licensing for HMOs of 3+ occupants AND Selective Licensing across the borough.',
        'fee_range': '£950-£1,400',
        'term_years': 5,
    },
    'waltham forest': {
        'tier': 'selective',
        'scope': 'Borough-wide Selective Licensing covers ALL private rented properties.',
        'fee_range': '£725-£1,000',
        'term_years': 5,
    },
    'brent': {
        'tier': 'additional+selective',
        'scope': 'Additional HMO licensing borough-wide plus Selective licensing in 12 wards (Harlesden, Wembley Central etc).',
        'fee_range': '£1,100-£1,600',
        'term_years': 5,
    },
    'haringey': {
        'tier': 'additional+selective',
        'scope': 'Additional HMO + Selective licensing in designated wards (Tottenham, Wood Green, Northumberland Park).',
        'fee_range': '£900-£1,400',
        'term_years': 5,
    },
    'hackney': {
        'tier': 'additional',
        'scope': 'Additional HMO licensing borough-wide for small HMOs.',
        'fee_range': '£950-£1,400',
        'term_years': 5,
    },
    'tower hamlets': {
        'tier': 'additional+selective',
        'scope': 'Additional HMO + Selective licensing in Whitechapel, Spitalfields, Weavers, parts of Bow.',
        'fee_range': '£1,000-£1,500',
        'term_years': 5,
    },
    'southwark': {
        'tier': 'additional',
        'scope': 'Additional HMO licensing borough-wide for small HMOs of 3+ occupants.',
        'fee_range': '£950-£1,400',
        'term_years': 5,
    },
    'enfield': {
        'tier': 'additional+selective',
        'scope': 'Additional + Selective licensing in 14 wards.',
        'fee_range': '£900-£1,300',
        'term_years': 5,
    },
    'redbridge': {
        'tier': 'additional+selective',
        'scope': 'Additional HMO + Selective licensing in designated wards (Loxford, Goodmayes, Ilford parts).',
        'fee_range': '£950-£1,350',
        'term_years': 5,
    },
    'barking and dagenham': {
        'tier': 'selective',
        'scope': 'Borough-wide Selective Licensing covers ALL private rented stock.',
        'fee_range': '£725-£900',
        'term_years': 5,
    },
    'edinburgh': {
        'tier': 'additional',
        'scope': 'HMO licensing in Scotland is more stringent — 3+ unrelated occupants triggers HMO licence (lower threshold than England). City of Edinburgh Council operates HMO Control Zones in some wards.',
        'fee_range': '£600-£1,100',
        'term_years': 3,
        'notes': 'Scotland mandatory HMO threshold is lower than England (3+ unrelated occupants vs 5+).',
    },
    'glasgow': {
        'tier': 'mandatory-scotland',
        'scope': 'Scotland mandatory threshold (3+ unrelated occupants in 2+ households). Glasgow operates HMO Overprovision Policy in some wards (West End, Hillhead) capping new HMO licences.',
        'fee_range': '£525-£950',
        'term_years': 3,
    },
}


# ── Short-Term Let (STR / SA / Airbnb) licensing rules per region ──────────
# Three-tier framework: country-level rules (Scotland licensing scheme,
# London 90-day cap, Wales emerging regs), council-specific Control Zones,
# and the default "no specific STR licence" baseline elsewhere in England.
STR_LICENSING_RULES = {
    'london': {
        'rule': '90-NIGHT CAP: Deregulation Act 2015 s44 caps entire-home short lets at 90 nights per calendar year across all 32 London boroughs + City of London. Beyond 90 nights requires planning consent for change of use (typically C3 → sui generis).',
        'planning_use_class': 'C3 dwelling permitted for up to 90 nights/year. Above that = material change of use needing full planning.',
        'enforcement': 'Westminster, Camden, Hammersmith & Fulham, Kensington & Chelsea enforce actively. Outer London less aggressive.',
        'register_required': False,
        'notes': 'Watch for the upcoming Mandatory National Register (England, expected 2025-26) which will add reporting requirements UK-wide.',
    },
    'scotland': {
        'rule': 'STR LICENCE MANDATORY: Civic Government (Scotland) Act 1982 — all short-term lets need a council STR licence since 1 Oct 2023. Apply via the council where the property sits.',
        'licence_required': True,
        'term_years': 3,
        'control_zones': {
            'edinburgh': 'Entire City of Edinburgh = STR Control Zone. ALL new STR uses (since Sept 2022) need planning consent for change of use BEFORE applying for the licence. Severely restricts entire-home STR in dense flat blocks.',
            'highland': 'Some areas (Skye, Lochaber) under additional pressure — local council can impose extra conditions.',
        },
        'fee_range': '£200-£1,000 (varies by property size and council)',
        'enforcement': 'Active. Operating without a licence is a criminal offence (unlimited fine).',
    },
    'wales': {
        'rule': 'Statutory STR REGISTER (under development) — Welsh Government 2024 consultation outcome confirmed a mandatory register; expected commencement 2025-26. Rent Smart Wales already requires landlord registration for rental properties.',
        'rent_smart_wales': 'Landlords (including STR operators on long-let-then-sublet models) must register with Rent Smart Wales.',
        'council_tax_premium': 'Welsh councils can apply up to 300% Council Tax premium on second homes / STRs (most councils now apply at least 100% premium).',
        'enforcement': 'Council Tax premiums actively enforced (Gwynedd, Anglesey, Pembrokeshire most aggressive).',
    },
    'northern ireland': {
        'rule': 'Tourist Board certification required (NI Tourism Act). Less mature regulatory framework than Scotland/Wales.',
        'register_required': True,
        'notes': 'NI Tourism Board administers Self-Catering Establishment registration. Apply before letting.',
    },
    'england-default': {
        'rule': 'No specific STR licence required (yet). National Register expected 2025-26 under Levelling-Up Act provisions. Planning use class C3 generally permits STR for "established use" — but high-frequency commercial STR may need change-of-use to sui generis.',
        'council_tax': 'Properties available for STR 140+ nights/year and let 70+ nights/year qualify for Business Rates (not Council Tax) — often results in Small Business Rates Relief = £0 rates bill.',
        'notes': 'Local councils increasingly enforce planning enforcement against commercial STR operators (Bath, York, Cornwall).',
    },
    # Council-specific overrides (within England)
    'bath and north east somerset': {
        'rule': 'Bath enforces planning use class strictly — repeated short lets without consent flagged as change of use to sui generis. World Heritage Site pressure.',
        'enforcement': 'Active. Investigated complaints lead to enforcement notices.',
    },
    'cornwall': {
        'rule': 'Cornwall Council operates a STR Action Plan; some parishes lobby for licensing. Council Tax premium of 100% applies to second homes (from Apr 2025).',
        'council_tax_premium': '100% premium on second homes / unfurnished STRs',
    },
    'york': {
        'rule': 'York is a planning enforcement hotspot — repeated short-term lets in residential dwellings without consent are routinely served enforcement notices.',
        'enforcement': 'Active.',
    },
}


def _normalise_council(council: str) -> str:
    """Strip suffixes to match the lookup tables."""
    if not council:
        return ''
    c = council.lower().strip()
    for suffix in [' city council', ' borough council', ' county council',
                   ' district council', ' metropolitan council', ' council',
                   ' city', ' london borough of ', 'london borough of ',
                   ' borough', ' city of ', 'city of ']:
        c = c.replace(suffix, '')
    return c.strip()


def _classify_region(postcode: str) -> str:
    """Classify postcode → region for STR rules. Falls back to 'england-default'."""
    if not postcode:
        return 'england-default'
    pc = postcode.strip().upper()
    # Scotland postcodes
    scotland_prefixes = ('AB', 'DD', 'DG', 'EH', 'FK', 'G', 'HS', 'IV',
                         'KA', 'KW', 'KY', 'ML', 'PA', 'PH', 'TD', 'ZE')
    if any(pc.startswith(p) for p in scotland_prefixes):
        return 'scotland'
    # Wales postcodes
    wales_prefixes = ('CF', 'LD', 'LL', 'NP', 'SA', 'SY')
    if any(pc.startswith(p) for p in wales_prefixes):
        return 'wales'
    # Northern Ireland
    if pc.startswith('BT'):
        return 'northern ireland'
    # London (M25 area) — most common London postcode prefixes
    london_prefixes = ('E', 'EC', 'N', 'NW', 'SE', 'SW', 'W', 'WC')
    # Need to be careful: 'N' should match 'N1', 'N12' etc but not 'NE'/'NN'/'NR' etc
    # Use district prefix (letters + first digit)
    import re as _re
    m = _re.match(r'^([A-Z]{1,2})(\d|$)', pc)
    if m:
        letters = m.group(1)
        # Only true London if exact match
        if letters in london_prefixes:
            return 'london'
    return 'england-default'


def get_hmo_licensing_info(council: str) -> dict | None:
    """Legacy area-analysis helper. Includes Wales/Scotland rows.

    Do not call from /v1/licensing/check. The v1 checker uses
    licensing/data/priority_schemes.json (England-only) and must not be
    overridden by this lookup.
    """
    key = _normalise_council(council)
    if not key:
        return None
    # Direct match
    if key in HMO_LICENSING_LOOKUP:
        return HMO_LICENSING_LOOKUP[key]
    # Substring match (handle "manchester" inside "greater manchester")
    for k, v in HMO_LICENSING_LOOKUP.items():
        if k in key or key in k:
            return v
    return None


def get_str_licensing_info(postcode: str, council: str) -> dict:
    """Return STR licensing rules. Always returns something (defaults to
    england-default). Includes country-level rule + any council-specific
    overlay (Bath, York, Cornwall etc) when applicable."""
    region = _classify_region(postcode)
    primary = STR_LICENSING_RULES.get(region) or STR_LICENSING_RULES['england-default']
    overlay = None
    if region in ('england-default', 'london'):
        council_key = _normalise_council(council)
        if council_key and council_key in STR_LICENSING_RULES:
            overlay = STR_LICENSING_RULES[council_key]
    # Scotland Control Zone overlay
    elif region == 'scotland':
        council_key = _normalise_council(council)
        cz = primary.get('control_zones') or {}
        if council_key in cz:
            overlay = {'rule': cz[council_key]}
    return {'region': region, 'primary': primary, 'overlay': overlay}


def _area_cache_get(district: str, strategy: str, context: dict):
    """Return cached AI area analysis if <24h old, else None."""
    if not _SUPABASE_URL or not _SUPABASE_KEY:
        return None
    try:
        key = _area_cache_key(district, strategy, context)
        resp = requests.get(
            f'{_SUPABASE_URL}/rest/v1/propertydata_cache',
            params={
                'cache_key': f'eq.{key}',
                'data_type': 'eq.area_analysis',
                'select': 'response,created_at',
                'limit': '1',
            },
            headers=_sb_headers(),
            timeout=4,
        )
        if resp.status_code != 200:
            return None
        rows = resp.json()
        if not rows:
            return None
        from datetime import datetime, timezone, timedelta
        created = datetime.fromisoformat(rows[0]['created_at'].replace('Z', '+00:00'))
        if datetime.now(timezone.utc) - created > timedelta(hours=24):
            return None
        return rows[0]['response']
    except Exception as e:
        app.logger.warning(f'[area-cache] read failed: {e}')
        return None


def _area_cache_put(district: str, strategy: str, payload: dict, context: dict) -> None:
    if not _SUPABASE_URL or not _SUPABASE_KEY:
        return
    try:
        key = _area_cache_key(district, strategy, context)
        requests.post(
            f'{_SUPABASE_URL}/rest/v1/propertydata_cache',
            json={
                'cache_key': key,
                'data_type': 'area_analysis',
                'postcode_district': district.upper(),
                'response': payload,
            },
            headers={**_sb_headers(), 'Prefer': 'resolution=merge-duplicates,return=minimal'},
            timeout=4,
        )
    except Exception as e:
        app.logger.warning(f'[area-cache] write failed: {e}')


def _area_section_template(strategy: str) -> list:
    """Return strategy-specific section titles + analytical lens. The Flask
    Claude prompt is built around this so each strategy gets the right
    investor questions answered, not a one-size-fits-all BTL framing.

    Returns a list of (title, focus) tuples. The final item is rendered
    as the highlighted 'Investor Verdict' tile in the UI.
    """
    s = (strategy or 'BTL').upper()
    if s == 'HMO':
        return [
            ('Sharer Demand & Tenant Pool',
             'who rents HMO rooms in this district — universities, hospitals, employer hubs, transport links — and how strong the sharer pool is right now'),
            ('HMO Regulation & Licensing',
             "the council's HMO licensing tier (selective/additional/mandatory), Article 4 status for C3→C4 conversions, and what permissions this deal needs"),
            ('This Deal in Context',
             "how this deal's room count, room rate and refurb scope compare to typical HMO product in the area; whether the rate is achievable"),
            ('Risks Specific to HMOs Here',
             'oversupply / saturation, EPC C requirement timeline, fire safety / licensing costs, planning route risk if Article 4 applies'),
            ('Investor Verdict',
             "one clear paragraph: does this area support the HMO thesis? reference room count, demand and the specific licensing route"),
        ]
    if s == 'BRR':
        return [
            ('Refurb Uplift Potential',
             'typical spread between "needs work" and "done up" sold prices in the district; whether the ARV target is realistic given recent comps'),
            ('Refinance Climate',
             'BTL refinance lender appetite for the area, typical post-refurb valuations vs ARV (down-valuation risk), surveyor conservatism'),
            ('This Deal in Context',
             "how the deal's refurb uplift multiple and capital-recycled % compare to typical successful BRRRRs in this kind of stock"),
            ('Risks Specific to BRRRRs Here',
             'refi valuation gap, refurb cost inflation, bridging holding period overrun, stuck-on-market sold comps'),
            ('Investor Verdict',
             'one clear paragraph: does this area support the BRRRR thesis? reference the uplift ratio, recycled %, and money-left-in-deal'),
        ]
    if s == 'FLIP':
        return [
            ('Flip Market Conditions',
             'days-on-market, sale-to-asking ratio, buyer demand strength for this kind of stock right now in the district'),
            ('Tax & SDLT Context',
             "the deal's SDLT exposure (5% surcharge applied for investors), CGT regime for individual flippers (18% basic / 24% higher), corporation tax option"),
            ('This Deal in Context',
             "how the deal's post-tax margin and ARV-to-purchase spread compare to recent flips in the area; whether the holding period is realistic"),
            ('Risks Specific to Flips Here',
             'market timing / softening, refurb cost overrun, stuck-on-market exit, CGT rate changes, mortgage rates affecting buyer pool'),
            ('Investor Verdict',
             "one clear paragraph: does this area support the Flip thesis? reference DOM, sale-to-asking and the post-tax margin"),
        ]
    if s == 'R2SA':
        return [
            ('Short-Let Market',
             'demand level, average nightly rate, REVPAR, occupancy, market saturation — quote the Airroi figures provided if any'),
            ('STR Regulation',
             'short-term let rules that bite in this council area (London 90-day cap, Scotland licensing scheme, Wales emerging rules, neighbour-nuisance provisions, planning use class)'),
            ('This Deal in Context',
             "how the deal's nightly rate and occupancy assumption compare to live market data; whether the rent-to-revenue ratio is sustainable (target 2.0×+)"),
            ('Risks Specific to SA Here',
             'seasonality, regulation tightening, platform algorithm risk, neighbour complaints, void seasons, lease clause risk (for rent-to-SA)'),
            ('Investor Verdict',
             "one clear paragraph: does this area support the SA thesis? reference the occupancy, nightly rate, and regulatory exposure"),
        ]
    if s == 'DEVELOPMENT':
        return [
            ('Development Pipeline',
             'absorption rate for new-build in the district, comparable scheme sales, £/m² achieved by recent completions'),
            ('Planning Climate',
             "council's planning approval rate, S106 / CIL benchmarks for the area, affordable housing policy threshold, 5-year housing land supply position"),
            ('This Deal in Context',
             "how the scheme's £/m² GDV, profit-on-cost, and unit mix compare to comparable schemes; whether the RLV supports the land price"),
            ('Risks Specific to Development Here',
             'planning refusal / delay, build cost inflation, exit market softening, S106 negotiation, abnormal site costs'),
            ('Investor Verdict',
             'one clear paragraph: does this area support the Development thesis? reference the profit margin, RLV vs land price and planning route'),
        ]
    # Default — BTL
    return [
        ('Rental Market & Demand',
         'who rents in this district, void norms, typical tenant profile (families/professionals/students), rental growth trend'),
        ('BTL Fundamentals',
         "the area's gross yield benchmark and how voids and growth shape long-term performance; lender appetite for the postcode"),
        ('This Deal in Context',
         "how the deal's purchase price, gross yield and cashflow compare to the area benchmark; is the price reasonable"),
        ('Risks Specific to BTL Here',
         'Section 24 (interest relief), dated energy standards and tenancy rules from the supplied regulatory context, local regulation, rate-rise sensitivity'),
        ('Investor Verdict',
         "one clear paragraph: does this area support the BTL thesis? reference yield, cashflow and key risks"),
    ]


def _format_currency(v) -> str:
    """Safe '£X,XXX' for None/strings/numbers."""
    try:
        n = float(v)
        return f"£{int(n):,}"
    except (TypeError, ValueError):
        return "unknown"


@app.route('/api/analysis/area', methods=['POST'])
@limiter.limit("20 per minute")
def area_analysis():
    """
    Generate a STRATEGY-AWARE structured area analysis using Claude.

    Body: { postcode, strategy, dealData, benchmark, articleFour, marketContext }
    Returns: { sections: { items: [{title, body}], verdict: {title, body} }, meta }

    Each investment type gets section titles + analytical lens calibrated
    to its key investor questions (HMO → sharer demand + licensing,
    BRRRR → refurb uplift + refinance climate, Flip → DOM + tax, etc).
    """
    try:
        if not request.is_json:
            return jsonify({'success': False, 'message': 'JSON body required'}), 400
        body = request.get_json() or {}
        postcode = (body.get('postcode') or '').strip().upper()
        if not postcode:
            return jsonify({'success': False, 'message': 'postcode required'}), 400

        district = postcode.split()[0] if ' ' in postcode else postcode[:4].rstrip()
        strategy = (body.get('strategy') or 'BTL').upper()
        deal = body.get('dealData') or {}
        bench = body.get('benchmark') or {}
        a4 = body.get('articleFour') or {}
        market = body.get('marketContext') or {}
        council = a4.get('council') or 'Local Council'

        # Cache hit?
        cache_context = {key: body.get(key) for key in (
            'postcode', 'dealData', 'benchmark', 'articleFour', 'marketContext',
        )}
        cached = _area_cache_get(district, strategy, cache_context)
        if cached:
            app.logger.info(f'[area] cache hit {district}/{strategy}')
            return jsonify({'success': True, 'cached': True, **cached})

        sys_prompt = (
            "You are a UK property investment analyst writing strategy-"
            "specific area intelligence for investors. Be concrete, "
            "data-driven and actionable — quote the actual numbers given "
            "to you. Never give generic advice. Each section should be "
            "2-3 sentences (not paragraphs). Tailor every section to the "
            "specific strategy you've been asked about."
        )

        # Common benchmark stats
        median_price = bench.get('median_sold_price') or bench.get('avg_price') or 'unknown'
        median_rent = bench.get('median_monthly_rent') or 'unknown'
        yield_med = bench.get('gross_yield_median') or bench.get('btl_median_yield') or 'unknown'
        yield_low = bench.get('gross_yield_lower') or 'unknown'
        yield_high = bench.get('gross_yield_upper') or 'unknown'
        growth = bench.get('price_growth_5yr_pct') or bench.get('rental_growth_pa') or 'unknown'
        tx_count = bench.get('transaction_count_12m') or 'unknown'
        void_rate = bench.get('void_rate_pct') or 'unknown'

        a4_status = 'In force' if a4.get('is_article_4') else (
            'Not in force' if a4.get('known') else 'Unverified'
        )

        # Strategy-specific deal context block
        deal_lines = [
            f"- Strategy: {strategy}",
            f"- Purchase price: {_format_currency(deal.get('purchasePrice'))}",
            f"- Property type: {deal.get('propertyTypeDetail') or deal.get('propertyType') or 'unknown'}, {deal.get('bedrooms') or '?'} bed, {deal.get('sqft') or '?'} sqft",
            f"- Condition: {deal.get('condition') or 'unknown'}",
            f"- Gross yield: {deal.get('grossYield') or 0}%",
            f"- Monthly cashflow: £{deal.get('monthlyCashFlow') or 0}",
        ]
        if strategy == 'HMO':
            deal_lines.extend([
                f"- Room count: {deal.get('roomCount') or '?'}",
                f"- Avg room rate: £{deal.get('avgRoomRate') or '?'}/mo",
                f"- HMO licence cost (input): {_format_currency(deal.get('hmoLicenceCost'))}",
            ])
        elif strategy == 'BRR':
            deal_lines.extend([
                f"- ARV: {_format_currency(deal.get('arv'))} (basis: {deal.get('arvBasis') or 'n/a'})",
                f"- Refurb budget: {_format_currency(deal.get('refurbishmentBudget'))}",
                f"- Capital recycled at refi: {deal.get('brrrrCapitalRecycledPct') or 0}%",
                f"- Refurb uplift ratio: {deal.get('brrrrRefurbUpliftRatio') or 0}×",
                f"- Money left in deal: {_format_currency(deal.get('moneyLeftInDeal'))}",
                f"- Equity gained: {_format_currency(deal.get('equityGained'))}",
                f"- Refinanced mortgage: {_format_currency(deal.get('refinancedMortgageAmount'))}",
            ])
        elif strategy == 'FLIP':
            deal_lines.extend([
                f"- ARV: {_format_currency(deal.get('arv'))}",
                f"- Refurb budget: {_format_currency(deal.get('refurbishmentBudget'))}",
                f"- Holding months: {deal.get('flipHoldingMonths') or '?'}",
                f"- Ownership structure: {deal.get('flipOwnershipStructure') or 'individual'}",
                f"- Post-tax profit: {_format_currency(deal.get('flipPostTaxProfit'))}",
                f"- Post-tax ROI: {deal.get('flipPostTaxROI') or 0}%",
                f"- Passes strict 70% rule: {deal.get('flipPassesStrict70')}",
            ])
        elif strategy == 'R2SA':
            ownership = deal.get('saOwnershipType') or 'rent-to-sa'
            deal_lines.extend([
                f"- Ownership mode: {ownership}",
                f"- Nightly rate: £{deal.get('saNightlyRate') or '?'}",
                f"- Occupancy assumption: {deal.get('saOccupancyRate') or '?'}%",
                f"- Monthly lease to landlord: £{deal.get('saMonthlyLease') or 0}",
            ])
        elif strategy == 'DEVELOPMENT':
            deal_lines.extend([
                f"- Site type: {deal.get('devSiteType') or 'unknown'}",
                f"- Planning status: {deal.get('devPlanningStatus') or 'unknown'}",
                f"- Unit mix: {deal.get('devTotalUnits') or '?'} units across {deal.get('devUnitMixSize') or 0} unit types",
                f"- GDV: {_format_currency(deal.get('devGdv'))}",
                f"- TDC: {_format_currency(deal.get('devTdc'))}",
                f"- Profit on cost: {deal.get('devProfitOnCostPct') or 0}%",
                f"- RLV (back-solved): {_format_currency(deal.get('devRlv'))}",
            ])

        deal_block = "\n".join(deal_lines)

        # ── PropertyData market signals (DOM, sale-to-asking, growth) ────
        # Pulled for strategies that care about exit velocity / market heat:
        # Flip (DOM directly maps to exit timing), BTL (DOM tells void risk),
        # BRRRR (sale-to-asking ratio on done-up stock = refinance exit risk).
        dom_block = ""
        if strategy in ('FLIP', 'BTL', 'BRR'):
            dom = get_dom_signals(postcode)
            if dom:
                lines = [f"\nMARKET TEMPO (PropertyData, {postcode}):"]
                if 'avg_days_on_market' in dom:
                    lines.append(f"- Average days on market: {dom['avg_days_on_market']}")
                if 'sale_to_asking_ratio_pct' in dom:
                    delta = dom['sale_to_asking_ratio_pct'] - 100
                    sign = '+' if delta >= 0 else ''
                    lines.append(
                        f"- Sale-to-asking ratio: {dom['sale_to_asking_ratio_pct']}% "
                        f"(properties sell at {sign}{delta:.1f}% vs asking — "
                        f"{'sellers market' if delta >= -2 else 'buyers market' if delta < -5 else 'balanced'})"
                    )
                if 'avg_sold_price' in dom and 'avg_asking_price' in dom:
                    lines.append(
                        f"- Avg sold £{int(dom['avg_sold_price']):,} vs avg asking £{int(dom['avg_asking_price']):,}"
                    )
                if 'growth_12m' in dom:
                    lines.append(f"- 12-month capital growth: {dom['growth_12m']}%")
                if 'growth_5y' in dom:
                    lines.append(f"- 5-year capital growth: {dom['growth_5y']}%")
                if 'sales_volume_12m' in dom:
                    lines.append(f"- 12-month transaction volume: {dom['sales_volume_12m']} sales")
                dom_block = "\n".join(lines)

        # ── Phase 3: anchor-proximity blocks ──────────────────────────────
        # HMO → nearby universities + hospitals (sharer-demand engines).
        # R2SA → nearby airports + mainline rail + tourist hubs (short-let
        # demand drivers).
        anchor_block = ""
        if strategy == 'HMO':
            unis = get_nearby_anchors(postcode, UK_UNIVERSITIES, max_miles=3.0, top_n=4)
            hospitals = get_nearby_anchors(postcode, UK_HOSPITALS, max_miles=2.5, top_n=3)
            lines = []
            if unis:
                total_students = sum(u.get('students', 0) for u in unis)
                lines.append(f"\nSHARER DEMAND ANCHORS (within 3 mi of {postcode}):")
                lines.append(f"- Universities ({total_students:,} students combined):")
                for u in unis:
                    tag = ' (Russell Group)' if u.get('tier') == 'russell-group' else ''
                    lines.append(f"   · {u['name']}{tag} — {u['distance_miles']} mi · ~{u.get('students', 0):,} students")
            if hospitals:
                total_staff = sum(h.get('staff', 0) for h in hospitals)
                if not lines:
                    lines.append(f"\nSHARER DEMAND ANCHORS (within 2.5 mi of {postcode}):")
                lines.append(f"- Major hospitals ({total_staff:,} staff combined):")
                for h in hospitals:
                    lines.append(f"   · {h['name']} — {h['distance_miles']} mi · ~{h.get('staff', 0):,} staff")
            if not unis and not hospitals:
                lines.append(
                    f"\nSHARER DEMAND ANCHORS: No major universities or teaching hospitals within "
                    f"3 mi of {postcode}. Sharer demand likely driven by employer hubs or "
                    f"transport links — recommend checking ONS travel-to-work data for "
                    f"the area before pricing rooms."
                )
            anchor_block = "\n".join(lines)
        elif strategy == 'R2SA':
            hubs = get_nearby_anchors(postcode, UK_TRANSPORT_HUBS, max_miles=5.0, top_n=5)
            if hubs:
                lines = [f"\nSHORT-LET DEMAND ANCHORS (within 5 mi of {postcode}):"]
                airports = [h for h in hubs if 'airport' in h.get('type', '')]
                rail = [h for h in hubs if h.get('type') == 'mainline-rail']
                tourism = [h for h in hubs if h.get('type') == 'tourist-hub']
                if airports:
                    lines.append('- Airports (business + leisure traffic):')
                    for a in airports:
                        pax = a.get('pax_m')
                        pax_note = f" · {pax}M pax/yr" if pax else ''
                        lines.append(f"   · {a['name']} — {a['distance_miles']} mi{pax_note}")
                if rail:
                    lines.append('- Mainline rail (commuter + city break traffic):')
                    for r in rail:
                        lines.append(f"   · {r['name']} — {r['distance_miles']} mi")
                if tourism:
                    lines.append('- Tourist hubs (city-break demand):')
                    for t in tourism:
                        lines.append(f"   · {t['name']} — {t['distance_miles']} mi")
                anchor_block = "\n".join(lines)
            else:
                anchor_block = (
                    f"\nSHORT-LET DEMAND ANCHORS: No major airports, mainline stations or "
                    f"tourist hubs within 5 mi of {postcode}. Short-let demand likely "
                    f"thin — verify with Airroi market data above before pricing."
                )

        # ── Strategy-specific regulatory context blocks ───────────────────
        # Threaded into the prompt so Claude can quote real licensing data
        # in the HMO Regulation / STR Regulation sections.
        reg_block = ""
        if strategy == 'HMO':
            hmo_info = get_hmo_licensing_info(council)
            if hmo_info:
                tier = hmo_info.get('tier', 'unknown')
                reg_lines = [
                    f"\nHMO LICENSING (verified for {council}):",
                    f"- Tier: {tier.upper()}",
                    f"- Scope: {hmo_info.get('scope', 'n/a')}",
                ]
                if hmo_info.get('selective_areas'):
                    reg_lines.append(f"- Selective overlay: {hmo_info['selective_areas']}")
                if hmo_info.get('fee_range'):
                    reg_lines.append(f"- Fee range: {hmo_info['fee_range']}")
                if hmo_info.get('term_years'):
                    reg_lines.append(f"- Licence term: {hmo_info['term_years']} years")
                if hmo_info.get('last_renewed'):
                    reg_lines.append(f"- Last renewed: {hmo_info['last_renewed']}")
                if hmo_info.get('notes'):
                    reg_lines.append(f"- Notes: {hmo_info['notes']}")
                if hmo_info.get('rent_smart_wales'):
                    reg_lines.append(f"- Wales: {hmo_info['rent_smart_wales']}")
                reg_block = "\n".join(reg_lines)
            else:
                reg_block = (
                    f"\nHMO LICENSING: No additional/selective licensing scheme on file for "
                    f"{council}. Mandatory licensing still applies (5+ unrelated occupants "
                    f"in 2+ households requires licence UK-wide). Recommend checking "
                    f"{council}'s website for current schemes."
                )
        elif strategy == 'R2SA':
            str_info = get_str_licensing_info(postcode, council)
            reg_lines = [f"\nSHORT-TERM-LET REGULATION ({str_info['region'].upper()} regime):"]
            primary = str_info['primary']
            reg_lines.append(f"- Rule: {primary.get('rule', 'n/a')}")
            if primary.get('licence_required'):
                reg_lines.append(f"- Licence: REQUIRED ({primary.get('term_years', '?')}yr term)")
            if primary.get('fee_range'):
                reg_lines.append(f"- Licence fee: {primary['fee_range']}")
            if primary.get('council_tax_premium'):
                reg_lines.append(f"- Council Tax premium: {primary['council_tax_premium']}")
            if primary.get('enforcement'):
                reg_lines.append(f"- Enforcement: {primary['enforcement']}")
            if primary.get('council_tax'):
                reg_lines.append(f"- Business rates: {primary['council_tax']}")
            if primary.get('notes'):
                reg_lines.append(f"- Notes: {primary['notes']}")
            if str_info.get('overlay'):
                reg_lines.append(f"- COUNCIL-SPECIFIC overlay for {council}: {str_info['overlay'].get('rule', 'n/a')}")
            reg_block = "\n".join(reg_lines)
        elif strategy == 'DEVELOPMENT':
            climate = get_planning_climate(council)
            if climate:
                tier = climate.get('tier', 'unknown').upper()
                reg_lines = [
                    f"\nPLANNING CLIMATE ({council}) — TIER: {tier}",
                    f"- Major-app approval rate: {climate.get('major_approval_band', 'n/a')} "
                    f"(national average ~85%)",
                    f"- Minor-app approval rate: {climate.get('minor_approval_band', 'n/a')} "
                    f"(national average ~83%)",
                    f"- Determination time: {climate.get('determination_weeks', 'n/a')} weeks "
                    f"(national average 14 weeks for major apps)",
                ]
                if climate.get('hdt_status'):
                    reg_lines.append(
                        f"- Housing Delivery Test: {climate['hdt_status']} "
                        f"(NPPF para 11d tilted-balance implications)"
                    )
                if climate.get('5yhls'):
                    reg_lines.append(f"- 5-Year Housing Land Supply: {climate['5yhls']}")
                if climate.get('notes'):
                    reg_lines.append(f"- Local notes: {climate['notes']}")
                reg_block = "\n".join(reg_lines)
            else:
                reg_block = (
                    f"\nPLANNING CLIMATE: No curated council-level data on file for {council}. "
                    f"England national averages apply (~85% major-app approval, ~14 weeks "
                    f"determination, ~91% householder approval). Recommend checking the "
                    f"council's latest Housing Delivery Test result and 5YHLS declaration "
                    f"before committing — these drive the NPPF para 11d 'tilted balance' "
                    f"in favour of housing applications."
                )

        # Market context (comps, valuations)
        market_lines = []
        sold = market.get('soldComparables') if isinstance(market.get('soldComparables'), list) else None
        if sold:
            market_lines.append(f"- Sold comparables: {len(sold)} listings, avg £{market.get('avgSoldPrice') or '?'}")
        rent = market.get('rentComparables') if isinstance(market.get('rentComparables'), list) else None
        if rent:
            market_lines.append(f"- Rental comparables: {len(rent)} listings")
        hv = market.get('houseValuation') or {}
        if isinstance(hv, dict) and hv.get('estimate'):
            market_lines.append(f"- House valuation estimate: £{hv.get('estimate')} (confidence: {hv.get('confidence', 'n/a')})")
        market_block = "\n".join(market_lines) if market_lines else "- No live comparables threaded in"

        # Build the section template + a JSON schema instruction
        template = _area_section_template(strategy)
        schema_items = []
        for i, (title, focus) in enumerate(template):
            schema_items.append(f'    {{"title": "{title}", "body": "<2-3 sentences focused on: {focus}>"}}')
        items_json = ",\n".join(schema_items[:-1])  # all but verdict
        verdict_title, verdict_focus = template[-1]
        verdict_json = f'  "verdict": {{"title": "{verdict_title}", "body": "<{verdict_focus}>"}}'

        user_prompt = f"""Provide a STRATEGY-SPECIFIC area analysis for a {strategy} investment in {district} ({council}).

AREA MARKET DATA:
- Median sold price: £{median_price}
- Median monthly rent: £{median_rent}
- Gross yield benchmark: {yield_med}% (range: {yield_low}%-{yield_high}%)
- 5-year/annual growth: {growth}%
- 12-month transaction volume: {tx_count}
- Void rate proxy: {void_rate}%
- Article 4 status: {a4_status} ({council})
{dom_block}
{anchor_block}
{reg_block}

LIVE COMPARABLES:
{market_block}

THIS DEAL:
{deal_block}

{REGULATORY_CONTEXT}

Return ONLY a valid JSON object — no markdown, no code fences. Use the
EXACT section titles below (they are calibrated for {strategy}-specific
investor questions). Where the prompt context includes verified
licensing/regulatory data above, QUOTE it directly — do not generalise:

{{
  "items": [
{items_json}
  ],
{verdict_json}
}}"""

        api_key = os.environ.get('ANTHROPIC_API_KEY', '').strip()
        if not api_key:
            return jsonify({
                'success': False,
                'message': 'AI service not configured',
                'fallback': True,
            }), 503

        try:
            # Explicit 75s timeout: the frontend proxy has a 90s AbortSignal,
            # so failing here at 75s lets us return a clean JSON error before
            # the proxy times out and shows "operation was aborted".
            result = ai_gateway.complete(
                messages=[{"role": "user", "content": user_prompt}],
                system=sys_prompt,
                max_tokens=2000,
                timeout=75.0,
                context=body.get('_intelligenceContext') if isinstance(body, dict) else None,
            )
            raw = result['content'].strip()
            if raw.startswith('```'):
                raw = re.sub(r'^```[a-z]*\n?', '', raw)
                raw = re.sub(r'\n?```$', '', raw)
            sections = json.loads(raw)
            # Defensive: ensure the new shape is well-formed.
            if not isinstance(sections, dict) or 'items' not in sections:
                raise ValueError('Response missing items[]')
        except (json.JSONDecodeError, ValueError) as e:
            app.logger.error(f'[area] AI returned bad JSON: {e}')
            return jsonify({'success': False, 'message': 'AI response malformed'}), 502
        except Exception as e:
            app.logger.error(f'[area] AI call failed: {e}')
            return jsonify({'success': False, 'message': str(e)}), 502

        from datetime import datetime, timezone
        payload = {
            'sections': sections,
            'meta': {
                'district': district,
                'council': council,
                'strategy': strategy,
                'generatedAt': datetime.now(timezone.utc).isoformat(),
                'sources': ['Land Registry', 'VOA', 'PropertyData', 'Metalyzi DB'],
            },
        }
        _area_cache_put(district, strategy, payload, cache_context)
        return jsonify({'success': True, 'cached': False, **payload})

    except Exception as e:
        import traceback
        app.logger.error(f'[area] error: {e}\n{traceback.format_exc()}')
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/api/sold-prices', methods=['POST'])
@limiter.limit("10 per minute")
def get_sold_prices():
    """Get recent sold prices for a postcode from Land Registry"""
    try:
        if not request.is_json:
            return jsonify({'success': False, 'message': 'Content-Type must be application/json'}), 400
        
        data = request.get_json()
        postcode = data.get('postcode', '').strip().upper()
        
        if not postcode:
            return jsonify({'success': False, 'message': 'Postcode is required'}), 400
        
        if not validate_postcode(postcode):
            return jsonify({'success': False, 'message': 'Invalid postcode format'}), 400
        
        property_type_detail = data.get('propertyTypeDetail')
        property_type = data.get('propertyType')
        tenure_type = data.get('tenureType')
        bedrooms = data.get('bedrooms')

        # Get sold prices with automatic radius expansion when no exact matches
        sales, radius_used = land_registry.get_sold_prices_with_radius(
            postcode,
            limit=10,
            property_type_detail=property_type_detail,
            property_type=property_type,
            tenure_type=tenure_type,
            bedrooms=int(bedrooms) if bedrooms else None,
        )

        if not sales:
            return jsonify({
                'success': True,
                'data': {'sales': [], 'average': 0, 'count': 0, 'radiusMiles': radius_used},
                'message': 'No recent sales found for this postcode or nearby area'
            })

        # Calculate average
        prices = [sale['price'] for sale in sales]
        avg_price = sum(prices) / len(prices)

        return jsonify({
            'success': True,
            'data': {
                'sales': sales,
                'average': round(avg_price, 0),
                'count': len(sales),
                'radiusMiles': radius_used,
            }
        })
        
    except Exception as e:
        app.logger.error(f'Land Registry API error: {str(e)}')
        return jsonify({
            'success': False,
            'message': 'Error fetching sold prices. Please try again.'
        }), 500

@app.route('/api/rental-comparables', methods=['POST'])
@limiter.limit("10 per minute")
def get_rental_comparables():
    """Get rental comparables from Rightmove via Apify.
    Accepts postcode, bedrooms, propertyType, strategy.
    Returns filtered rental listings matching the subject property."""
    try:
        if not request.is_json:
            return jsonify({'success': False, 'message': 'Content-Type must be application/json'}), 400

        data = request.get_json()
        postcode = data.get('postcode', '').strip().upper()
        bedrooms = int(data.get('bedrooms', 3))
        property_type = data.get('propertyType', '')         # broad: house / flat
        property_type_detail = data.get('propertyTypeDetail', '')  # terraced, semi-detached etc.
        strategy = data.get('strategy', 'btl')                # btl, brr, r2sa

        if not postcode:
            return jsonify({'success': False, 'message': 'Postcode is required'}), 400

        if not APIFY_API_TOKEN:
            return jsonify({
                'success': False,
                'message': 'Apify API token not configured — rental comparables unavailable'
            }), 503

        # Map property type detail → Rightmove propertyTypes filter values
        # Rightmove uses: detached, semi-detached, terraced, flat, bungalow
        rm_type_map = {
            'detached': 'detached',
            'semi-detached': 'semi-detached',
            'terraced': 'terraced',
            'end-of-terrace': 'terraced',
            'flat-apartment': 'flat',
            'maisonette': 'flat',
            'bungalow': 'bungalow',
        }
        rm_property_type = rm_type_map.get(property_type_detail, '')

        # Use postcode outcode (first part) for broader search area
        outcode = postcode.split()[0] if ' ' in postcode else postcode
        search_area = outcode

        # Tier 1: Search by outcode with 0.5 mile radius
        app.logger.info(f'[Rental Comps] Tier 1 — Searching {outcode} radius 0.5 — {bedrooms}bed, type={rm_property_type or "any"}')
        input_payload = {
            'searchLocation': outcode,
            'channel': 'RENT',
            'maxResults': 15,
            'radius': '0.5',
            'minBedrooms': bedrooms,
            'maxBedrooms': bedrooms,
        }

        items = _apify_run_actor(
            APIFY_RIGHTMOVE_RENTAL_ACTOR_ID,
            input_payload,
            timeout_secs=60
        )

        # Tier 2: If fewer than 3 results, retry with radius 1.0
        if len(items or []) < 3:
            app.logger.info(f'[Rental Comps] Tier 2 — expanding radius to 1.0 (tier 1 returned {len(items or [])})')
            input_payload['radius'] = '1.0'
            items = _apify_run_actor(
                APIFY_RIGHTMOVE_RENTAL_ACTOR_ID,
                input_payload,
                timeout_secs=60
            )
            search_area = f"{outcode} (wider radius)"

        if not items:
            return jsonify({
                'success': True,
                'data': {
                    'listings': [],
                    'count': 0,
                    'averageRent': 0,
                    'searchArea': search_area,
                    'message': 'No rental comparables found in this area'
                }
            })

        # Post-filter by property type if specified (Rightmove search doesn't always
        # have a propertyTypes parameter in the actor, so we filter results)
        if rm_property_type:
            filtered = []
            for item in items:
                sub_type = (item.get('propertySubType') or item.get('propertyType') or '').lower()
                if rm_property_type in sub_type:
                    filtered.append(item)
                elif rm_property_type == 'flat' and ('apartment' in sub_type or 'maisonette' in sub_type):
                    filtered.append(item)
                elif rm_property_type == 'terraced' and 'terrace' in sub_type:
                    filtered.append(item)
            # Fall back to unfiltered if type filter eliminates everything
            if filtered:
                items = filtered
            else:
                app.logger.info(f'[Rental Comps] Type filter ({rm_property_type}) eliminated all results, '
                                f'showing unfiltered')

        # Map to clean output format
        listings = []
        for item in items:
            price = item.get('price') or 0
            # Some listings might show weekly — convert to monthly
            freq = (item.get('priceFrequency') or 'monthly').lower()
            monthly_rent = price
            rent_label = None
            if 'week' in freq:
                monthly_rent = round(price * 52 / 12)
                rent_label = f'Est. monthly (£{price}/week × 52 ÷ 12)'
            elif strategy == 'r2sa' and 'night' in freq:
                monthly_rent = price * 30
                rent_label = f'Est. monthly (nightly £{price} × 30)'

            listings.append({
                'address': item.get('displayAddress', ''),
                'monthlyRent': monthly_rent,
                'rentLabel': rent_label,
                'bedrooms': item.get('bedrooms'),
                'propertyType': item.get('propertySubType') or item.get('propertyType') or '',
                'imageUrl': item.get('imageUrl') or '',
                'listingUrl': item.get('url') or '',
                'agent': item.get('agent') or '',
                'addedOn': item.get('addedOn') or '',
                'priceFrequency': freq,
            })

        # Calculate stats
        rents = [l['monthlyRent'] for l in listings if l['monthlyRent'] > 0]
        avg_rent = round(sum(rents) / len(rents)) if rents else 0
        min_rent = min(rents) if rents else 0
        max_rent = max(rents) if rents else 0

        return jsonify({
            'success': True,
            'data': {
                'listings': listings,
                'count': len(listings),
                'averageRent': avg_rent,
                'minRent': min_rent,
                'maxRent': max_rent,
                'searchArea': search_area,
            }
        })

    except Exception as e:
        app.logger.error(f'Rental comparables error: {str(e)}')
        return jsonify({
            'success': False,
            'message': 'Error fetching rental comparables. Please try again.'
        }), 500


@app.route('/api/price-trend', methods=['POST'])
@limiter.limit("10 per minute")
def get_price_trend():
    """Get price trend for a postcode"""
    try:
        if not request.is_json:
            return jsonify({'success': False, 'message': 'Content-Type must be application/json'}), 400
        
        data = request.get_json()
        postcode = data.get('postcode', '').strip().upper()
        
        if not postcode:
            return jsonify({'success': False, 'message': 'Postcode is required'}), 400
        
        if not validate_postcode(postcode):
            return jsonify({'success': False, 'message': 'Invalid postcode format'}), 400
        
        # Get price trend
        trend = land_registry.get_price_trend(postcode)
        
        return jsonify({
            'success': True,
            'trend': trend
        })
        
    except Exception as e:
        app.logger.error(f'Price trend error: {str(e)}')
        return jsonify({
            'success': False,
            'message': 'Error calculating price trend. Please try again.'
        }), 500

def _estimate_rent_from_land_registry(postcode, bedrooms):
    """Estimate monthly rent using Land Registry average price as a proxy.
    Uses a ~5% gross yield assumption (industry benchmark for UK BTL).
    Returns a dict compatible with the PropertyData API response shape."""
    try:
        avg_price = land_registry.get_average_price(postcode, months=18)
        if avg_price and avg_price > 0:
            # 5% gross yield / 12 months — standard UK BTL benchmark
            estimated = round(avg_price * 0.05 / 12)
            # Adjust by bedroom count relative to 3-bed baseline
            bed_multiplier = {1: 0.65, 2: 0.82, 3: 1.0, 4: 1.22, 5: 1.45}
            mult = bed_multiplier.get(bedrooms, 1.0)
            estimated = round(estimated * mult / 50) * 50  # round to nearest £50
            return {
                'estimated_monthly_rent': estimated,
                'confidence': 'Low',
                'market_rents': [
                    round(estimated * 0.92 / 50) * 50,
                    estimated,
                    round(estimated * 1.08 / 50) * 50,
                ],
                'data_source': 'Land Registry estimate (PropertyData API not configured)',
            }
    except Exception as e:
        app.logger.warning(f'[rental-fallback] Land Registry estimate failed: {e}')
    return None


@app.route('/api/propertydata/rental-valuation', methods=['POST'])
@limiter.limit("10 per minute")
def get_propertydata_rental():
    """Get rental valuation from PropertyData API (premium) with Land Registry fallback"""
    if not request.is_json:
        return jsonify({'success': False, 'message': 'Content-Type must be application/json'}), 400

    try:
        data = request.get_json()
        postcode = data.get('postcode', '').strip().upper()
        bedrooms = int(data.get('bedrooms', 3))

        if not postcode:
            return jsonify({'success': False, 'message': 'Postcode is required'}), 400

        if not validate_postcode(postcode):
            return jsonify({'success': False, 'message': 'Invalid postcode format'}), 400

        # --- Primary: PropertyData API ---
        if property_data.is_configured():
            key_length = len(property_data.api_key) if hasattr(property_data, 'api_key') else 0
            app.logger.info(f"[PropertyData] Postcode: {postcode}, Bedrooms: {bedrooms}")

            if key_length >= 20:
                result = property_data.get_rental_valuation(postcode, bedrooms)
                app.logger.info(f"[PropertyData] Result: {result}")

                if 'error' not in result:
                    return jsonify({'success': True, 'data': result, 'source': 'PropertyData API'})

                app.logger.warning(f"[PropertyData] Error in result, falling back: {result.get('error')}")
            else:
                app.logger.warning(f"[PropertyData] Key too short ({key_length}), falling back")

        # --- Fallback: Land Registry estimate ---
        app.logger.info(f"[rental-valuation] PropertyData unavailable, using Land Registry fallback for {postcode}")
        estimate = _estimate_rent_from_land_registry(postcode, bedrooms)
        if estimate:
            return jsonify({'success': True, 'data': estimate, 'source': 'Land Registry estimate'})

        return jsonify({
            'success': False,
            'message': 'Rental valuation unavailable. Set PROPERTY_DATA_API_KEY for accurate data.',
            'upgrade_url': 'https://propertydata.co.uk/api'
        }), 503

    except Exception as e:
        app.logger.error(f'PropertyData rental valuation error: {str(e)}')
        return jsonify({'success': False, 'message': 'Error fetching rental valuation. Please try again.'}), 500

@app.route('/api/propertydata/market-context', methods=['POST'])
@limiter.limit("10 per minute")
def get_propertydata_context_endpoint():
    """Get comprehensive market context from PropertyData API"""
    try:
        if not property_data.is_configured():
            return jsonify({
                'success': False,
                'message': 'PropertyData API not configured. Set PROPERTY_DATA_API_KEY environment variable.',
                'upgrade_url': 'https://propertydata.co.uk/api'
            }), 503
        
        if not request.is_json:
            return jsonify({'success': False, 'message': 'Content-Type must be application/json'}), 400
        
        data = request.get_json()
        postcode = data.get('postcode', '').strip().upper()
        bedrooms = int(data.get('bedrooms', 3))
        
        if not postcode:
            return jsonify({'success': False, 'message': 'Postcode is required'}), 400
        
        if not validate_postcode(postcode):
            return jsonify({'success': False, 'message': 'Invalid postcode format'}), 400
        
        # Get comprehensive market context
        context = get_propertydata_context(postcode, bedrooms)
        
        if 'error' in context:
            return jsonify({
                'success': False,
                'message': context['error']
            }), 500
        
        return jsonify({
            'success': True,
            'data': context,
            'source': 'PropertyData API'
        })
        
    except Exception as e:
        app.logger.error(f'PropertyData context error: {str(e)}')
        return jsonify({
            'success': False,
            'message': 'Error fetching market context. Please try again.'
        }), 500

@app.route('/api/transport/stations', methods=['POST'])
@limiter.limit("10 per minute")
def get_transport_stations():
    """Get nearest transport stations for coordinates"""
    try:
        if not request.is_json:
            return jsonify({'success': False, 'message': 'Content-Type must be application/json'}), 400
        
        data = request.get_json()
        lat = data.get('lat')
        lon = data.get('lon')
        postcode = data.get('postcode', '').strip().upper()
        
        # Need either coordinates or postcode
        if not lat or not lon:
            return jsonify({
                'success': False,
                'message': 'Latitude and longitude required'
            }), 400
        
        # Get nearest stations
        stations = transport_api.get_nearest_stations(float(lat), float(lon), radius=2000)
        
        if not stations:
            return jsonify({
                'success': True,
                'stations': [],
                'message': 'No stations found within 2km'
            })
        
        # Calculate transport score
        score_data = transport_api.calculate_transport_score(stations)
        
        # Format top stations
        top_stations = []
        for station in stations[:5]:
            top_stations.append({
                'name': station.name,
                'distance': round(station.distance),
                'modes': station.modes,
                'lines': station.lines[:3]
            })
        
        return jsonify({
            'success': True,
            'stations': top_stations,
            'connectivity_score': score_data,
            'source': 'Transport for London API'
        })
        
    except Exception as e:
        app.logger.error(f'Transport stations error: {str(e)}')
        return jsonify({
            'success': False,
            'message': 'Error fetching transport data. Please try again.'
        }), 500

@app.route('/api/transport/journey', methods=['POST'])
@limiter.limit("10 per minute")
def get_journey_time():
    """Get journey time between two locations"""
    try:
        if not request.is_json:
            return jsonify({'success': False, 'message': 'Content-Type must be application/json'}), 400
        
        data = request.get_json()
        from_loc = data.get('from')
        to_loc = data.get('to')
        
        if not from_loc or not to_loc:
            return jsonify({
                'success': False,
                'message': 'Both from and to locations required'
            }), 400
        
        # Get journey
        journey = transport_api.get_journey_time(from_loc, to_loc)
        
        if not journey:
            return jsonify({
                'success': False,
                'message': 'Journey not found'
            }), 404
        
        return jsonify({
            'success': True,
            'journey': journey,
            'source': 'Transport for London API'
        })
        
    except Exception as e:
        app.logger.error(f'Journey time error: {str(e)}')
        return jsonify({
            'success': False,
            'message': 'Error calculating journey time. Please try again.'
        }), 500

@app.route('/api/transport/national-rail', methods=['POST'])
@limiter.limit("10 per minute")
def get_national_rail_endpoint():
    """Get UK-wide rail transport data (National Rail)"""
    try:
        if not request.is_json:
            return jsonify({'success': False, 'message': 'Content-Type must be application/json'}), 400
        
        data = request.get_json()
        postcode = data.get('postcode', '').strip().upper()
        
        if not postcode:
            return jsonify({'success': False, 'message': 'Postcode is required'}), 400
        
        if not validate_postcode(postcode):
            return jsonify({'success': False, 'message': 'Invalid postcode format'}), 400
        
        # Get National Rail transport data
        result = get_national_rail_context(postcode)
        
        if 'error' in result and 'score' not in result:
            return jsonify({
                'success': False,
                'message': result['error']
            }), 500
        
        return jsonify({
            'success': True,
            'data': result,
            'source': 'National Rail / UK-Wide'
        })
        
    except Exception as e:
        app.logger.error(f'National Rail API error: {str(e)}')
        return jsonify({
            'success': False,
            'message': 'Error fetching rail data. Please try again.'
        }), 500

@app.route('/api/transport/uk-summary', methods=['POST'])
@limiter.limit("10 per minute")
def get_uk_transport_summary():
    """
    Get comprehensive UK transport summary
    Uses TfL for London, National Rail for rest of UK
    """
    try:
        if not request.is_json:
            return jsonify({'success': False, 'message': 'Content-Type must be application/json'}), 400
        
        data = request.get_json()
        postcode = data.get('postcode', '').strip().upper()
        lat = data.get('lat')
        lon = data.get('lon')
        
        if not postcode:
            return jsonify({'success': False, 'message': 'Postcode is required'}), 400
        
        if not validate_postcode(postcode):
            return jsonify({'success': False, 'message': 'Invalid postcode format'}), 400
        
        # Determine which API to use based on postcode area
        # London postcodes: E, EC, N, NW, SE, SW, W, WC
        london_areas = ['E', 'EC', 'N', 'NW', 'SE', 'SW', 'W', 'WC']
        postcode_area = postcode.split()[0][:2] if ' ' in postcode else postcode[:2]
        
        if any(postcode_area.startswith(area) for area in london_areas):
            # Use TfL for London
            if lat and lon:
                stations = transport_api.get_nearest_stations(float(lat), float(lon))
                score_data = transport_api.calculate_transport_score(stations)
                source = 'Transport for London (TfL)'
            else:
                # Fallback to National Rail if no coordinates
                result = get_national_rail_context(postcode)
                score_data = result.get('connectivity_score', {})
                source = 'National Rail (London fallback)'
        else:
            # Use National Rail for rest of UK
            result = get_national_rail_context(postcode)
            score_data = result.get('connectivity_score', {})
            source = 'National Rail (UK-wide)'
        
        return jsonify({
            'success': True,
            'transport_score': score_data,
            'postcode': postcode,
            'source': source,
            'is_london': postcode_area in london_areas
        })
        
    except Exception as e:
        app.logger.error(f'UK transport summary error: {str(e)}')
        return jsonify({
            'success': False,
            'message': 'Error fetching transport data. Please try again.'
        }), 500

@app.route('/api/crime', methods=['POST'])
@limiter.limit("20 per minute")
def get_crime_data():
    """Get crime statistics for a postcode using Police UK API (free, no key required)"""
    try:
        if not request.is_json:
            return jsonify({'success': False, 'message': 'Content-Type must be application/json'}), 400

        data = request.get_json()
        postcode = data.get('postcode', '').strip().upper()

        if not postcode:
            return jsonify({'success': False, 'message': 'Postcode is required'}), 400

        if not validate_postcode(postcode):
            return jsonify({'success': False, 'message': 'Invalid postcode format'}), 400

        # Step 1: Get lat/lng from postcodes.io
        geo_resp = requests.get(
            f'https://api.postcodes.io/postcodes/{postcode.replace(" ", "")}',
            timeout=8
        )
        if geo_resp.status_code != 200:
            return jsonify({'success': False, 'message': 'Could not geocode postcode'}), 404

        geo = geo_resp.json().get('result', {})
        lat = geo.get('latitude')
        lon = geo.get('longitude')
        if not lat or not lon:
            return jsonify({'success': False, 'message': 'No coordinates for postcode'}), 404

        # Step 2: Fetch crimes from Police UK API
        crime_resp = requests.get(
            'https://data.police.uk/api/crimes-street/all-crime',
            params={'lat': lat, 'lng': lon},
            timeout=12
        )
        if crime_resp.status_code != 200:
            return jsonify({'success': False, 'message': 'Crime API unavailable'}), 503

        crimes = crime_resp.json()
        total = len(crimes)

        # Aggregate by category
        categories = {}
        for c in crimes:
            cat = c.get('category', 'other')
            categories[cat] = categories.get(cat, 0) + 1

        # Determine crime level based on total monthly crimes in area
        if total < 30:
            crime_level = 'Low'
        elif total < 80:
            crime_level = 'Medium'
        else:
            crime_level = 'High'

        return jsonify({
            'success': True,
            'data': {
                'total_crimes': total,
                'crime_level': crime_level,
                'categories': categories,
                'lat': lat,
                'lon': lon,
            }
        })

    except requests.Timeout:
        return jsonify({'success': False, 'message': 'Crime API timed out'}), 503
    except Exception as e:
        app.logger.error(f'Crime data error: {str(e)}')
        return jsonify({'success': False, 'message': 'Error fetching crime data'}), 500


@app.route('/webhook/stripe', methods=['POST'])
def stripe_webhook():
    """
    Receive and verify Stripe billing webhooks.
    Set STRIPE_WEBHOOK_SECRET env var to your Stripe webhook signing secret (whsec_...).
    Set STRIPE_SECRET_KEY env var to your Stripe secret key (sk_...) for customer email lookup.
    Writes subscription rows to Supabase subscriptions table.

    Expected Supabase schema:
        CREATE TABLE subscriptions (
            id              TEXT PRIMARY KEY,  -- stripe subscription id
            email           TEXT NOT NULL,
            status          TEXT NOT NULL,     -- 'active' | 'cancelled' | 'paused'
            plan_id         TEXT,
            stripe_customer TEXT,
            created_at      TIMESTAMPTZ DEFAULT now(),
            updated_at      TIMESTAMPTZ DEFAULT now()
        );
    """
    raw_body = request.get_data()
    secret   = os.environ.get('STRIPE_WEBHOOK_SECRET', '')

    # Verify signature (skip if secret not configured — dev/test only)
    if secret:
        sig_header = request.headers.get('Stripe-Signature', '')
        if not verify_stripe_signature(raw_body, sig_header, secret):
            app.logger.warning('[Stripe] Invalid webhook signature')
            return jsonify({'error': 'invalid signature'}), 400

    try:
        event = request.get_json(force=True, silent=True) or {}
    except Exception:
        return jsonify({'error': 'bad json'}), 400

    event_type = event.get('type', '')
    obj        = event.get('data', {}).get('object', {})

    app.logger.info(f'[Stripe] Event: {event_type}')

    def get_stripe_customer_email(customer_id: str) -> str:
        """Fetch customer email from Stripe API using STRIPE_SECRET_KEY."""
        stripe_key = os.environ.get('STRIPE_SECRET_KEY', '')
        if not stripe_key or not customer_id:
            return ''
        try:
            resp = requests.get(
                f'https://api.stripe.com/v1/customers/{customer_id}',
                auth=(stripe_key, ''),
                timeout=5,
            )
            if resp.status_code == 200:
                return resp.json().get('email', '')
        except Exception as e:
            app.logger.warning(f'[Stripe] Customer lookup failed: {e}')
        return ''

    if event_type in ('customer.subscription.created', 'customer.subscription.updated'):
        sub_id      = obj.get('id', '')
        customer_id = obj.get('customer', '')
        status      = obj.get('status', '')
        items_data  = obj.get('items', {}).get('data', [])
        plan_id     = (items_data[0] if items_data else {}).get('price', {}).get('id', '')
        email       = obj.get('metadata', {}).get('email', '') or get_stripe_customer_email(customer_id)
        if status in ('active', 'trialing'):
            mapped_status = 'active'
        elif status in ('past_due', 'unpaid'):
            mapped_status = 'paused'
        else:
            mapped_status = 'cancelled'
        if sub_id and email:
            supabase_upsert_subscription({
                'id':              sub_id,
                'email':           email.lower().strip(),
                'status':          mapped_status,
                'plan_id':         plan_id,
                'stripe_customer': customer_id,
                'updated_at':      datetime.utcnow().isoformat(),
            })

    elif event_type == 'customer.subscription.deleted':
        sub_id      = obj.get('id', '')
        customer_id = obj.get('customer', '')
        email       = obj.get('metadata', {}).get('email', '') or get_stripe_customer_email(customer_id)
        if sub_id and email:
            supabase_upsert_subscription({
                'id':         sub_id,
                'email':      email.lower().strip(),
                'status':     'cancelled',
                'updated_at': datetime.utcnow().isoformat(),
            })

    elif event_type == 'invoice.payment_succeeded':
        sub_id      = obj.get('subscription', '')
        customer_id = obj.get('customer', '')
        email       = obj.get('customer_email', '') or get_stripe_customer_email(customer_id)
        if sub_id and email:
            supabase_upsert_subscription({
                'id':              sub_id,
                'email':           email.lower().strip(),
                'status':          'active',
                'stripe_customer': customer_id,
                'updated_at':      datetime.utcnow().isoformat(),
            })

    elif event_type == 'invoice.payment_failed':
        sub_id      = obj.get('subscription', '')
        customer_id = obj.get('customer', '')
        email       = obj.get('customer_email', '') or get_stripe_customer_email(customer_id)
        if sub_id and email:
            supabase_upsert_subscription({
                'id':         sub_id,
                'email':      email.lower().strip(),
                'status':     'paused',
                'updated_at': datetime.utcnow().isoformat(),
            })

    elif event_type == 'checkout.session.completed':
        # Pay-per-deal: one-time payment completed — grant access for one analysis
        session_id  = obj.get('id', '')
        customer_id = obj.get('customer', '')
        email       = (obj.get('customer_details') or {}).get('email', '') \
                      or obj.get('customer_email', '') \
                      or get_stripe_customer_email(customer_id)
        if session_id and email:
            supabase_upsert_subscription({
                'id':              session_id,
                'email':           email.lower().strip(),
                'status':          'active',
                'plan_id':         'pay_per_deal',
                'stripe_customer': customer_id,
                'updated_at':      datetime.utcnow().isoformat(),
            })

    return jsonify({'received': True}), 200


@app.route('/create-checkout-session', methods=['POST'])
def create_checkout_session():
    """
    Create a Stripe Checkout Session for pay-per-deal (one-time payment).
    Requires env vars:
        STRIPE_SECRET_KEY            — Stripe secret key (sk_...)
        STRIPE_PRICE_ID_PAY_PER_DEAL — Stripe price ID for the one-off deal report
    Body JSON: { email?, successUrl?, cancelUrl? }
    Returns: { url } — redirect the browser to this URL to complete payment
    """
    data        = request.get_json(silent=True) or {}
    email       = str(data.get('email', '')).strip().lower()
    success_url = str(data.get('successUrl', '')).strip() or (request.host_url.rstrip('/') + '/analyze?payment=success')
    cancel_url  = str(data.get('cancelUrl',  '')).strip() or (request.host_url.rstrip('/') + '/analyze')

    stripe_key = os.environ.get('STRIPE_SECRET_KEY', '')
    price_id   = os.environ.get('STRIPE_PRICE_ID_PAY_PER_DEAL', '')

    if not stripe_key:
        app.logger.error('[Stripe] STRIPE_SECRET_KEY not configured')
        return jsonify({'error': 'Failed to create checkout session'}), 500
    if not price_id:
        app.logger.error('[Stripe] STRIPE_PRICE_ID_PAY_PER_DEAL not configured')
        return jsonify({'error': 'Failed to create checkout session'}), 500

    payload = {
        'mode':                                  'payment',
        'line_items[0][price]':                  price_id,
        'line_items[0][quantity]':               '1',
        'success_url':                           success_url,
        'cancel_url':                            cancel_url,
        # Always create a Stripe Customer so receipts are linkable
        'customer_creation':                     'always',
    }
    if email:
        payload['customer_email']                         = email
        # Explicitly set receipt_email so Stripe sends the confirmation
        # to the right address (requires receipt emails enabled in Dashboard)
        payload['payment_intent_data[receipt_email]']     = email

    try:
        resp = requests.post(
            'https://api.stripe.com/v1/checkout/sessions',
            auth=(stripe_key, ''),
            data=payload,
            timeout=10,
        )
        if resp.status_code == 200:
            return jsonify({'url': resp.json()['url']})
        app.logger.error(f'[Stripe] Checkout session error {resp.status_code}: {resp.text}')
        return jsonify({'error': 'Failed to create checkout session'}), 500
    except Exception as e:
        app.logger.error(f'[Stripe] Checkout session exception: {e}')
        return jsonify({'error': 'Failed to create checkout session'}), 500


@app.route('/api/sensitivity-analysis', methods=['POST'])
@limiter.limit("20 per minute")
def sensitivity_analysis():
    """
    AI "What If" Engine — Sensitivity Analysis endpoint.

    Accepts the original deal form data with optional overrides for:
        mortgage_rate   (float, %)
        monthly_rent    (float, £)
        vacancy_rate    (float, % of annual rent lost to voids — default 4.2%)

    Recalculates all financial metrics from scratch and returns:
        deal_score, monthly_cashflow, gross_yield, net_yield,
        cash_on_cash, verdict, risk_level, risk_flags, regional_benchmark,
        plus the three slider values actually used so the frontend can echo them.

    This endpoint is designed to be called on every slider change (debounced).
    It is pure calculation — no AI/LLM call is made, so it is fast (<100ms).
    """
    try:
        if not request.is_json:
            return jsonify({'success': False, 'message': 'Content-Type must be application/json'}), 400

        data = request.get_json(silent=True)
        if not data:
            return jsonify({'success': False, 'message': 'Invalid JSON data'}), 400

        # ── Validate required baseline field ─────────────────────────────────
        if not data.get('purchasePrice'):
            return jsonify({'success': False, 'message': 'purchasePrice is required'}), 400

        # ── Extract slider overrides ──────────────────────────────────────────
        override_rate          = data.get('override_mortgage_rate')
        override_rent          = data.get('override_monthly_rent')
        override_vacancy       = data.get('override_vacancy_rate')  # percent, e.g. 8.0
        override_purchase_price = data.get('override_purchase_price')

        # Validate overrides if supplied
        if override_purchase_price is not None:
            try:
                override_purchase_price = float(override_purchase_price)
                if not (1000 <= override_purchase_price <= 50_000_000):
                    return jsonify({'success': False, 'message': 'override_purchase_price must be between 1000 and 50000000'}), 400
            except (TypeError, ValueError):
                return jsonify({'success': False, 'message': 'override_purchase_price must be a number'}), 400

        if override_rate is not None:
            try:
                override_rate = float(override_rate)
                if not (0.5 <= override_rate <= 20):
                    return jsonify({'success': False, 'message': 'override_mortgage_rate must be between 0.5 and 20'}), 400
            except (TypeError, ValueError):
                return jsonify({'success': False, 'message': 'override_mortgage_rate must be a number'}), 400

        if override_rent is not None:
            try:
                override_rent = float(override_rent)
                if not (100 <= override_rent <= 50000):
                    return jsonify({'success': False, 'message': 'override_monthly_rent must be between 100 and 50000'}), 400
            except (TypeError, ValueError):
                return jsonify({'success': False, 'message': 'override_monthly_rent must be a number'}), 400

        if override_vacancy is not None:
            try:
                override_vacancy = float(override_vacancy)
                if not (0 <= override_vacancy <= 30):
                    return jsonify({'success': False, 'message': 'override_vacancy_rate must be between 0 and 30'}), 400
            except (TypeError, ValueError):
                return jsonify({'success': False, 'message': 'override_vacancy_rate must be a number'}), 400

        # ── Apply overrides to the form data copy ─────────────────────────────
        import copy
        scenario_data = copy.deepcopy(data)

        if override_purchase_price is not None:
            scenario_data['purchasePrice'] = override_purchase_price

        if override_rate is not None:
            scenario_data['interestRate'] = override_rate

        if override_rent is not None:
            scenario_data['monthlyRent'] = override_rent

        # Vacancy rate override: store for use inside analyze_deal via a special key
        # analyze_deal uses a fixed 2-week void assumption internally.
        # We handle it here by adjusting the effective rent downwards.
        effective_vacancy_rate = override_vacancy if override_vacancy is not None else 4.2  # default ~2.2 weeks

        # If vacancy was overridden, reduce the monthly rent by the void fraction
        # so analyze_deal's downstream expense calculation reflects the real effective income.
        # (analyze_deal deducts management, maintenance, insurance from annual rent —
        # we scale annual rent by (1 - vacancy_rate/100) before passing it in.)
        if override_vacancy is not None and override_rent is None:
            # Use original rent from data, then scale by occupancy
            base_rent = float(data.get('monthlyRent') or data.get('purchasePrice', 0) * 0.005)
            occupancy = 1.0 - (effective_vacancy_rate / 100.0)
            scenario_data['monthlyRent'] = round(base_rent * occupancy, 2)
        elif override_vacancy is not None and override_rent is not None:
            # Both overridden: apply vacancy on top of the overridden rent
            occupancy = 1.0 - (effective_vacancy_rate / 100.0)
            scenario_data['monthlyRent'] = round(override_rent * occupancy, 2)

        # Ensure defaults
        if not scenario_data.get('dealType'):
            scenario_data['dealType'] = 'BTL'
        if not scenario_data.get('address'):
            scenario_data['address'] = 'Sensitivity Analysis'
        if not scenario_data.get('postcode'):
            scenario_data['postcode'] = 'N/A'
        if not scenario_data.get('monthlyRent') or scenario_data['monthlyRent'] == 0:
            scenario_data['monthlyRent'] = int(float(scenario_data['purchasePrice']) * 0.005)

        # ── Run core financial calculation ────────────────────────────────────
        metrics = analyze_deal(scenario_data)

        # ── Build sensitivity response ────────────────────────────────────────
        # Extract numeric values for the key metrics the frontend will display
        response = {
            'success': True,
            'scenario': {
                'mortgage_rate':    float(scenario_data.get('interestRate', data.get('interestRate', 5.5))),
                'monthly_rent':     float(scenario_data.get('monthlyRent', 0)),
                'vacancy_rate':     effective_vacancy_rate,
                'purchase_price':   float(scenario_data.get('purchasePrice', data.get('purchasePrice', 0))),
            },
            'metrics': {
                'deal_score':          metrics.get('deal_score', 0),
                'deal_score_label':    metrics.get('deal_score_label', ''),
                'monthly_cashflow':    metrics.get('monthly_cashflow', 0),
                'gross_yield':         float(metrics.get('gross_yield', 0)),
                'net_yield':           float(metrics.get('net_yield', 0)),
                'cash_on_cash':        float(metrics.get('cash_on_cash', 0)),
                'verdict':             metrics.get('verdict', 'REVIEW'),
                'risk_level':          metrics.get('risk_level', 'MEDIUM'),
                'monthly_mortgage':    float(metrics.get('monthly_mortgage', 0)),
                'net_annual_income':   float(str(metrics.get('net_annual_income', 0)).replace(',', '')),
                'annual_cashflow':     round(float(metrics.get('monthly_cashflow', 0)) * 12, 0),
                'score_breakdown':     metrics.get('score_breakdown', {}),
                'five_year_projection': metrics.get('five_year_projection', []),
            },
            'risk_flags':         metrics.get('risk_flags', []),
            'regional_benchmark': metrics.get('regional_benchmark', {}),
        }

        return jsonify(response)

    except ValueError as e:
        return jsonify({'success': False, 'message': f'Validation error: {str(e)}'}), 400
    except Exception as e:
        import traceback
        app.logger.error(f'[sensitivity-analysis] Error: {str(e)}')
        app.logger.error(traceback.format_exc())
        return jsonify({'success': False, 'message': f'Sensitivity analysis error: {str(e)}'}), 500


@app.route('/api/regional-benchmark', methods=['POST'])
@limiter.limit("20 per minute")
def regional_benchmark_lookup():
    """
    Standalone regional benchmark lookup.
    Accepts: { postcode, deal_type, gross_yield, monthly_cashflow }
    Returns the full benchmark comparison panel.
    """
    try:
        if not request.is_json:
            return jsonify({'success': False, 'message': 'Content-Type must be application/json'}), 400

        data = request.get_json(silent=True) or {}
        postcode       = sanitize_input(str(data.get('postcode', '')), 10).upper()
        deal_type      = sanitize_input(str(data.get('deal_type', 'BTL')), 10).upper()
        gross_yield    = float(data.get('gross_yield', 0) or 0)
        monthly_cashflow = float(data.get('monthly_cashflow', 0) or 0)

        if not postcode:
            return jsonify({'success': False, 'message': 'postcode is required'}), 400

        benchmark = compare_to_regional_benchmark(postcode, deal_type, gross_yield, monthly_cashflow)
        return jsonify({'success': True, 'benchmark': benchmark})

    except Exception as e:
        app.logger.error(f'[regional-benchmark] Error: {str(e)}')
        return jsonify({'success': False, 'message': str(e)}), 500


# ── Benchmark Update Cron Endpoint ────────────────────────────────────────
@app.route('/api/benchmarks/update', methods=['POST'])
def trigger_benchmark_update():
    """
    Trigger a benchmark database update. Protected by a shared secret.
    Can be called by Render Cron, Supabase Edge Function, or manually.

    Headers required:
      X-Cron-Secret: <BENCHMARK_CRON_SECRET env var>

    Query params (optional):
      source: 'all' | 'land-registry' | 'voa' (default: 'all')
      seed: '1' to run seed mode for priority districts
    """
    secret = os.environ.get('BENCHMARK_CRON_SECRET', '')
    provided = request.headers.get('X-Cron-Secret', '')

    if not secret or provided != secret:
        return jsonify({'success': False, 'message': 'Unauthorized'}), 401

    source = request.args.get('source', 'all')
    seed = request.args.get('seed', '') == '1'

    try:
        # Import and run the pipeline
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), 'scripts'))
        from update_benchmarks import run_pipeline
        result = run_pipeline(source=source, seed=seed)
        return jsonify({'success': True, **result})
    except Exception as e:
        app.logger.error(f'[Benchmark Update] Error: {e}')
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/api/benchmarks/lookup', methods=['GET'])
def lookup_benchmark():
    """
    Public endpoint to look up benchmark data for a postcode.
    Query params: postcode (required), property_type (optional), bedrooms (optional)
    """
    postcode = request.args.get('postcode', '').strip()
    if not postcode:
        return jsonify({'success': False, 'message': 'postcode is required'}), 400

    property_type = request.args.get('property_type', 'all')
    bedrooms_str = request.args.get('bedrooms')
    bedrooms = int(bedrooms_str) if bedrooms_str and bedrooms_str.isdigit() else None

    benchmark = get_benchmark_for_postcode(postcode, property_type, bedrooms)
    if benchmark:
        return jsonify({'success': True, 'benchmark': benchmark})
    else:
        return jsonify({'success': True, 'benchmark': None, 'message': 'No benchmark data available for this postcode'})


# ── Airbnb / SA Nightly Rate Comparables ────────────────────────────────────

@app.route('/api/sa-comparables', methods=['POST'])
@limiter.limit("10 per minute")
def get_sa_comparables():
    """Get Airbnb nightly rate comparables for a given area.
    Uses the tri_angle/airbnb-scraper Apify actor ($30/mo subscription required).
    Falls back to a search link if the actor is unavailable.
    """
    try:
        if not request.is_json:
            return jsonify({'success': False, 'message': 'Content-Type must be application/json'}), 400

        data = request.get_json()
        postcode = data.get('postcode', '').strip().upper()
        bedrooms = int(data.get('bedrooms', 2))

        if not postcode:
            return jsonify({'success': False, 'message': 'Postcode is required'}), 400

        # Extract district (e.g. "SK16" from "SK16 4QL")
        district = postcode.split()[0] if ' ' in postcode else postcode

        # ── Airroi fetched upfront so it flows into EVERY return path ──────────
        # Previously this lived after the Apify block, which meant the two
        # early-return branches (no Apify token, Apify returned []) stripped
        # Airroi data from the response. Frontend then rendered the "paid
        # subscription" empty state with no Airroi card — exactly the UI bug
        # the user reported. Hoisting the call fixes it for both paths.
        airroi_market = None
        airroi_listings = []
        if AIRROI_AVAILABLE and airroi_service:
            try:
                airroi_market = airroi_service.get_market_summary(postcode)
            except Exception as ae:
                print(f"[SA Comparables] Airroi market error (non-blocking): {ae}")
            try:
                airroi_listings = airroi_service.get_nearby_listings(postcode) or []
            except Exception as ae:
                print(f"[SA Comparables] Airroi listings error (non-blocking): {ae}")

        if not APIFY_API_TOKEN:
            return jsonify({
                'success': True,
                'listings': [],
                'fallback_url': f'https://www.airbnb.co.uk/s/{district}/homes?adults=2&min_bedrooms={bedrooms}',
                'message': 'Airbnb comparables require Apify API token — use the search link instead',
                'airroiMarket': airroi_market,
                'airroiListings': airroi_listings,
            })

        # Run the Airbnb scraper actor
        print(f"[SA Comparables] Searching Airbnb for {district}, {bedrooms} beds")
        items = _apify_run_actor(
            APIFY_AIRBNB_ACTOR_ID,
            {
                'location': district + ', United Kingdom',
                'maxResults': 10,
                'minBedrooms': max(1, bedrooms - 1),
                'maxBedrooms': bedrooms + 1,
                'currency': 'GBP',
            },
            timeout_secs=60,
        )

        if not items:
            return jsonify({
                'success': True,
                'listings': [],
                'fallback_url': f'https://www.airbnb.co.uk/s/{district}/homes?adults=2&min_bedrooms={bedrooms}',
                'message': 'No Airbnb listings found — the actor may require a paid subscription ($30/mo). Use the search link instead.',
                'airroiMarket': airroi_market,
                'airroiListings': airroi_listings,
            })

        # Parse listings
        listings = []
        for item in items[:10]:
            nightly = None
            price_raw = item.get('price') or item.get('pricing') or {}
            if isinstance(price_raw, dict):
                nightly = price_raw.get('rate') or price_raw.get('amount') or price_raw.get('pricePerNight')
            elif isinstance(price_raw, (int, float)):
                nightly = price_raw
            elif isinstance(price_raw, str):
                try:
                    nightly = float(price_raw.replace('£', '').replace(',', '').split()[0])
                except Exception:
                    pass

            if nightly is None:
                nightly = item.get('pricePerNight') or item.get('price_per_night') or 0
                if isinstance(nightly, str):
                    try:
                        nightly = float(nightly.replace('£', '').replace(',', ''))
                    except Exception:
                        nightly = 0

            rating = item.get('rating') or item.get('stars') or item.get('reviewScore')
            reviews = item.get('reviewsCount') or item.get('numberOfReviews') or item.get('reviews_count') or 0

            thumbnail = None
            images = item.get('images') or item.get('photos') or item.get('thumbnailUrl') or []
            if isinstance(images, list) and images:
                first = images[0]
                thumbnail = first.get('url') or first.get('src') or first if isinstance(first, (str, dict)) else None
                if isinstance(thumbnail, dict):
                    thumbnail = thumbnail.get('url') or thumbnail.get('src')
            elif isinstance(images, str):
                thumbnail = images

            listings.append({
                'title': item.get('name') or item.get('title') or 'Airbnb Listing',
                'nightly_rate': round(float(nightly), 0) if nightly else 0,
                'property_type': item.get('roomType') or item.get('type') or item.get('propertyType') or 'Entire home',
                'bedrooms': item.get('bedrooms') or item.get('beds') or bedrooms,
                'rating': round(float(rating), 1) if rating else None,
                'reviews': int(reviews) if reviews else 0,
                'url': item.get('url') or item.get('listingUrl') or '',
                'thumbnail': thumbnail,
            })

        # Calculate summary stats
        rates = [l['nightly_rate'] for l in listings if l['nightly_rate'] > 0]
        review_counts = [l['reviews'] for l in listings if l['reviews'] > 0]
        avg_rate = round(sum(rates) / len(rates), 0) if rates else 0
        min_rate = min(rates) if rates else 0
        max_rate = max(rates) if rates else 0
        avg_reviews = round(sum(review_counts) / len(review_counts), 0) if review_counts else 0
        avg_rating_val = None
        rating_vals = [l['rating'] for l in listings if l['rating']]
        if rating_vals:
            avg_rating_val = round(sum(rating_vals) / len(rating_vals), 1)

        # Demand signal
        if avg_reviews >= 50:
            demand = 'high'
            demand_label = 'High demand area'
        elif avg_reviews >= 20:
            demand = 'moderate'
            demand_label = 'Moderate demand'
        else:
            demand = 'low'
            demand_label = 'Low demand — verify local SA viability'

        # Airroi was fetched upfront (see top of handler) so it's already
        # populated in `airroi_market` / `airroi_listings` by this point.

        return jsonify({
            'success': True,
            'listings': listings,
            'summary': {
                'count': len(listings),
                'avg_nightly_rate': avg_rate,
                'min_nightly_rate': min_rate,
                'max_nightly_rate': max_rate,
                'avg_rating': avg_rating_val,
                'avg_reviews': avg_reviews,
                'demand': demand,
                'demand_label': demand_label,
            },
            'district': district,
            'fallback_url': f'https://www.airbnb.co.uk/s/{district}/homes?adults=2&min_bedrooms={bedrooms}',
            'airroiMarket': airroi_market,
            'airroiListings': airroi_listings,
        })

    except Exception as e:
        print(f"[SA Comparables] Error: {e}")
        import traceback
        traceback.print_exc()
        district = postcode.split()[0] if ' ' in postcode else postcode if postcode else ''
        return jsonify({
            'success': True,
            'listings': [],
            'fallback_url': f'https://www.airbnb.co.uk/s/{district}/homes?adults=2',
            'message': str(e),
            'airroiMarket': None,
            'airroiListings': [],
        })


# ─── SpareRoom Live Scraper Endpoints ──────────────────────────────────────────

@app.route('/api/scraper/health', methods=['GET'])
def scraper_health():
    """Check SpareRoom scraper module availability AND actual Bright Data connectivity."""
    base = {
        'scraper_available': SPAREROOM_AVAILABLE,
        'brightdata_configured': all([
            os.environ.get('BRIGHTDATA_USERNAME'),
            os.environ.get('BRIGHTDATA_PASSWORD'),
        ]) if SPAREROOM_AVAILABLE else False,
    }

    # Only run actual connection test if ?probe=1 is set (it's slow/costs BD session)
    if request.args.get('probe') == '1' and SPAREROOM_AVAILABLE:
        try:
            from brightdata_browser import scraper_health_check
            base['connection'] = scraper_health_check()
        except Exception as e:
            base['connection'] = {'error': f'{type(e).__name__}: {str(e)[:200]}'}

    return jsonify(base)


@app.route('/api/scraper/live', methods=['POST'])
def scraper_live():
    """
    Live-scrape SpareRoom room listings for a given postcode.
    Body: { "postcode": "M1 1AA", "max_results": 12 }
    Returns: { "success": true, "listings": [...], "count": N, "source": "spareroom-live" }
    """
    if not SPAREROOM_AVAILABLE:
        return jsonify({
            'success': False,
            'message': 'SpareRoom scraper module not available on this server.',
        }), 501

    try:
        body = request.get_json(force=True) or {}
        postcode = (body.get('postcode') or '').strip().upper()
        max_results = int(body.get('max_results', 12))

        if not postcode:
            return jsonify({'success': False, 'message': 'postcode is required'}), 400

        print(f"[SCRAPER-LIVE] Scraping SpareRoom for postcode={postcode}, max={max_results}")

        scraper = SpareRoomScraper()
        listings = scraper.scrape_live(postcode, max_results=max_results)

        print(f"[SCRAPER-LIVE] Got {len(listings)} listings for {postcode}")

        return jsonify({
            'success': True,
            'listings': listings,
            'count': len(listings),
            'source': 'spareroom-live',
            'postcode': postcode,
        })

    except Exception as e:
        print(f"[SCRAPER-LIVE] Error: {e}")
        import traceback
        traceback.print_exc()
        return jsonify({
            'success': False,
            'message': f'Scraper error: {str(e)}',
        }), 500


@app.route('/api/scraper/debug', methods=['POST'])
def scraper_debug():
    """
    Diagnostic endpoint — runs scrape_live_debug and returns FULL state.
    Body: { "postcode": "OL2 5AB", "max_results": 12, "mode": "form"|"url" }
    Returns: all internal diagnostic info — URL, page title, DOM diag,
             raw card sample, parse stats, form diag, filtered listings.
    """
    if not SPAREROOM_AVAILABLE:
        return jsonify({
            'success': False,
            'message': 'SpareRoom scraper module not available on this server.',
        }), 501

    try:
        body = request.get_json(force=True) or {}
        postcode = (body.get('postcode') or '').strip().upper()
        max_results = int(body.get('max_results', 12))
        mode = body.get('mode') or 'form'

        if not postcode:
            return jsonify({'success': False, 'message': 'postcode is required'}), 400

        print(f"[SCRAPER-DEBUG] postcode={postcode} mode={mode}")

        scraper = SpareRoomScraper()
        debug = scraper.scrape_live_debug(postcode, max_results=max_results, mode=mode)

        return jsonify({
            'success': True,
            'postcode': postcode,
            'mode': mode,
            **debug,
        })

    except Exception as e:
        print(f"[SCRAPER-DEBUG] Error: {e}")
        import traceback
        traceback.print_exc()
        return jsonify({
            'success': False,
            'message': f'Debug error: {str(e)}',
        }), 500


# ─── ARV Auto-Calculator (shared by Flip + BRRRR) ──────────────────────────
@app.route('/api/arv/calculate', methods=['POST'])
@limiter.limit("20 per minute")
def arv_calculate():
    """
    Auto-calculate After-Refurb Value for a UK property using sold
    comparables + EPC floor areas.

    Body: {
      postcode: str (required),
      propertyType: "house"|"flat"|... (optional),
      propertyTypeDetail: "semi-detached"|... (optional),
      bedrooms: int (required),
      floorSizeM2: float (optional — if missing, EPC median is used)
    }

    Returns the arv_calculator payload, or a structured error object with
    message suitable for display. NEVER 500s — failures collapse into
    `{ error, message, comparablesUsed }` so the UI can fall back to
    "Enter ARV manually" cleanly.
    """
    if not ARV_CALCULATOR_AVAILABLE or _calculate_arv is None:
        return jsonify({
            'error': 'arv_calculator module not loaded',
            'message': 'Auto-ARV unavailable on this server — enter ARV manually',
            'comparablesUsed': 0,
        }), 200

    try:
        body = request.get_json(force=True) or {}
        postcode = (body.get('postcode') or '').strip().upper()
        bedrooms = body.get('bedrooms') or 0
        property_type = body.get('propertyType') or body.get('property_type')
        property_type_detail = body.get('propertyTypeDetail') or body.get('property_type_detail')
        floor_size = body.get('floorSizeM2') or body.get('floor_size_m2')

        if not postcode:
            return jsonify({
                'error': 'postcode is required',
                'message': 'Enter a postcode or set ARV manually',
                'comparablesUsed': 0,
            }), 400

        result = _calculate_arv(
            postcode=postcode,
            property_type=property_type,
            bedrooms=bedrooms,
            floor_size_m2=floor_size,
            property_type_detail=property_type_detail,
        )
        if result is None:
            return jsonify({
                'error': 'ARV calculator returned no result',
                'message': 'Insufficient comparable data — please enter ARV manually',
                'comparablesUsed': 0,
            }), 200
        return jsonify(result), 200

    except Exception as e:
        print(f'[ARV] endpoint error: {e}')
        import traceback
        traceback.print_exc()
        return jsonify({
            'error': str(e),
            'message': 'Auto-ARV failed — please enter ARV manually',
            'comparablesUsed': 0,
        }), 200


# ─── GDV Auto-Calculator (Property Development strategy) ───────────────────
@app.route('/api/gdv/calculate', methods=['POST'])
@limiter.limit("20 per minute")
def gdv_calculate():
    """
    Auto-calculate scheme Gross Development Value for a UK Property
    Development analysis.

    Body: {
      postcode: str (required),
      units: [{unitType, numberOfUnits, avgSizeM2}, ...] (required),
      constructionType: str (optional — default 'new-build-traditional')
    }

    Returns per-unit conservative/mid/optimistic sale prices plus scheme
    totals, or a structured error object. NEVER 500s — failures collapse
    into `{ error, message, comparablesUsed }` so the UI falls back to
    "Enter sale prices manually".
    """
    if not GDV_CALCULATOR_AVAILABLE or _calculate_gdv is None:
        return jsonify({
            'error': 'gdv_calculator module not loaded',
            'message': 'Auto-GDV unavailable on this server — enter sale prices manually',
            'comparablesUsed': 0,
        }), 200

    try:
        body = request.get_json(force=True) or {}
        postcode = (body.get('postcode') or '').strip().upper()
        units = body.get('units') or []
        construction_type = (
            body.get('constructionType')
            or body.get('construction_type')
            or 'new-build-traditional'
        )

        if not postcode:
            return jsonify({
                'error': 'postcode is required',
                'message': 'Enter a postcode or set sale prices manually',
                'comparablesUsed': 0,
            }), 400

        if not isinstance(units, list) or not units:
            return jsonify({
                'error': 'units array is required',
                'message': 'Add at least one unit type before calculating GDV',
                'comparablesUsed': 0,
            }), 400

        result = _calculate_gdv(
            postcode=postcode,
            units=units,
            construction_type=construction_type,
        )
        if result is None:
            return jsonify({
                'error': 'GDV calculator returned no result',
                'message': 'Insufficient comparable data — please enter sale prices manually',
                'comparablesUsed': 0,
            }), 200
        return jsonify(result), 200

    except Exception as e:
        print(f'[GDV] endpoint error: {e}')
        import traceback
        traceback.print_exc()
        return jsonify({
            'error': str(e),
            'message': 'Auto-GDV failed — please enter sale prices manually',
            'comparablesUsed': 0,
        }), 200


# Screener → Analyser handoff (POST /v1/deals) + shared property spine.
from deals_api import register_deals_routes
register_deals_routes(app, limiter)


if __name__ == '__main__':
    # Security: Don't run with debug in production
    debug_mode = os.environ.get('FLASK_DEBUG', 'False').lower() == 'true'
    port = int(os.environ.get('PORT', os.environ.get('FLASK_PORT', 5002)))
    app.run(debug=debug_mode, host='0.0.0.0', port=port)
