# 🏠 Metusa Deal Analyzer

**AI-Powered Property Investment Analysis Tool**

Professional deal analysis for property investors, sourcers, and landlords. Get comprehensive PDF reports with investment verdicts in 60 seconds.

---

## ✨ Features

- 🔗 **URL Analysis** - Paste Rightmove/Zoopla/OnTheMarket links - AI extracts all details
- 🤖 **Fully AI-Powered** - Smart analysis with investment insights and recommendations  
- ⚡ **Instant Analysis** - Get results in under 60 seconds
- 📊 **AI Deal Score** - Smart 0-100 scoring based on multiple factors
- 📈 **5-Year Projection** - Long-term cashflow and equity forecasts
- 📄 **Professional PDF Reports** - Investor-grade analysis documents
- 🎯 **Smart Verdicts** - PROCEED/REVIEW/AVOID recommendations
- 💰 **Accurate Calculations** - Up-to-date Stamp Duty (5% surcharge), yields, cashflow, ROI
- 🔒 **Enterprise Security** - Rate limiting, input validation, XSS protection

### Two Input Modes:
1. **🔗 Property URL** - Paste a link from Rightmove, Zoopla, or OnTheMarket - AI auto-extracts details
2. **📝 Manual Entry** - Enter property details manually for analysis

---

## 🚀 Quick Start

### Option 1: One-Command Setup (Recommended)

```bash
./run.sh
```

This will:
- Create a virtual environment
- Install dependencies
- Start the server
- Open at http://localhost:5000

### Option 2: Manual Setup

```bash
# Create virtual environment
python3 -m venv venv

# Activate it
source venv/bin/activate  # On Windows: venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt

# Run the app
python app.py
```

### Option 3: Docker (Coming Soon)

```bash
docker build -t metusa-deal-analyzer .
docker run -p 5000:5000 metusa-deal-analyzer
```

---

## 📋 Prerequisites

### Required
- Python 3.8 or higher
- pip (Python package manager)

### Optional (for PDF generation)
- wkhtmltopdf
  - **Mac**: `brew install --cask wkhtmltopdf`
  - **Linux**: `sudo apt-get install wkhtmltopdf`
  - **Windows**: Download from [wkhtmltopdf.org](https://wkhtmltopdf.org/)

---

## 🎨 Usage

### 1. Open the App
Navigate to `http://localhost:5000` in your browser.

### 2. Enter Property Details
- **Address** - Full property address
- **Postcode** - For area analysis
- **Deal Type** - BTL, BRR, HMO, or Flip

### 3. Input Financials
- **Purchase Price** - Property asking price
- **Monthly Rent** - Expected rental income
- **Deposit %** - Usually 25% for BTL
- **Interest Rate** - Current mortgage rate (default: 4.0%)

### 4. Get Your Analysis
Click "Analyze This Deal" and receive:
- Investment verdict (PROCEED/REVIEW/AVOID)
- Key metrics (Yield, Cashflow, ROI)
- Professional PDF report
- Risk assessment
- Next steps recommendations

---

## 💰 Pricing Tiers

| Plan | Price | Reports | Features |
|------|-------|---------|----------|
| **Free** | £0 | 1/month | Basic analysis |
| **Pay-Per-Deal** | £15 | Per report | Full PDF report |
| **Starter** | £29/mo | 5/month | All features |
| **Pro** | £79/mo | 20/month | API access |
| **Unlimited** | £199/mo | Unlimited | White-label |

---

## 🛠️ Technology Stack

### Frontend
- HTML5, CSS3, JavaScript
- Responsive design (mobile-first)
- Modern CSS Grid & Flexbox

### Backend
- **Framework**: Flask (Python)
- **PDF Generation**: pdfkit + wkhtmltopdf
- **Templates**: Jinja2
- **CORS**: Flask-CORS

### AI Integration
- OpenClaw AI for analysis text generation
- Professional calculation methodology
- Risk assessment algorithms

---

## 📁 Project Structure

```
metusa-deal-analyzer/
├── app.py                 # Main Flask application
├── requirements.txt       # Python dependencies
├── run.sh                # Setup & run script
├── README.md             # This file
├── templates/
│   └── index.html        # Frontend UI
├── static/
│   ├── css/             # Stylesheets
│   └── js/              # JavaScript files
└── output/              # Generated PDFs
```

---

## 🔧 Configuration

### Environment Variables

Create a `.env` file:

```env
FLASK_ENV=production
FLASK_SECRET_KEY=your-secret-key-here
MAIL_SERVER=smtp.gmail.com
MAIL_PORT=587
MAIL_USERNAME=your-email@gmail.com
MAIL_PASSWORD=your-app-password
```

### Customization

Edit these files to customize:
- `templates/index.html` - UI design, colors, branding
- `app.py` - Calculation formulas, logic
- PDF template in `generate_pdf_report()` - Report layout

---

## 🧪 Testing

### Run Tests
```bash
python -m pytest tests/
```

### Test Data
Example deal to test:
- **Address**: 42 Oakfield Avenue, Manchester M14 6LT
- **Type**: BTL
- **Price**: £185,000
- **Rent**: £950/month
- **Deposit**: 25%
- **Interest**: 4.0%

**Expected Result**: PROCEED (6.16% yield, positive cashflow)

---

## 🚀 Deployment

### Local Development
```bash
python app.py
```

### Production Deployment

#### Option 1: Heroku
```bash
# Install Heroku CLI
heroku create metusa-deal-analyzer
git push heroku main
```

#### Option 2: DigitalOcean / VPS
```bash
# Use Gunicorn
pip install gunicorn
gunicorn -w 4 -b 0.0.0.0:5000 app:app
```

#### Option 3: Docker
```bash
docker build -t metusa-deal-analyzer .
docker run -d -p 5000:5000 --name deal-analyzer metusa-deal-analyzer
```

---

## 📝 API Documentation

### POST /extract-url
Extract property details from a listing URL (Rightmove, Zoopla, OnTheMarket).

**Request:**
```json
{
  "url": "https://www.rightmove.co.uk/properties/12345678"
}
```

**Response:**
```json
{
  "success": true,
  "data": {
    "address": "42 Oakfield Avenue, Manchester",
    "postcode": "M14 6LT",
    "price": 185000,
    "property_type": "Semi-Detached",
    "bedrooms": 3
  }
}
```

### POST /ai-analyze
Full AI-powered deal analysis with insights.

**Request:**
```json
{
  "address": "42 Oakfield Avenue, Manchester",
  "postcode": "M14 6LT",
  "dealType": "BTL",
  "purchasePrice": "185000",
  "monthlyRent": "950",
  "deposit": "25",
  "interestRate": "4.0"
}
```

**Response:**
```json
{
  "success": true,
  "results": {
    "verdict": "PROCEED",
    "gross_yield": "6.16",
    "monthly_cashflow": 226,
    "cash_on_cash": "8.42",
    "deal_score": 75,
    "ai_verdict": "This property represents a strong investment...",
    "ai_strengths": "• Strong gross yield...<br>• Positive cashflow...",
    "ai_risks": "• Market conditions...<br>• Void periods...",
    "ai_area": "M14 shows good rental demand...",
    "ai_next_steps": "1. Verify comparables<br>2. Arrange viewing..."
  }
}
```

### POST /download-pdf
Generate and download PDF report.

**Request:** Same as /ai-analyze

**Response:** PDF file download

### POST /v1/licensing/check
England licensing checker (P0–P2): postcode → local authority, mandatory HMO / sui generis rules, Article 4 ingest from planning.data.gov.uk, and curated additional/selective schemes for ~25 priority LAs.

See [docs/licensing.md](docs/licensing.md) for the request/response contract, confidence model, and curator seed format.

**Request:**
```json
{
  "postcode": "M14 6LT",
  "occupants": 5,
  "households": 2,
  "intended_use": "hmo",
  "conversion_from_c3": true
}
```

**Response:** `flags[]` with `severity` / `severity_class` (`deal_killer` | `compliance_cost` | `soft_warning` | `info`), structured `deal_impact` (`verdict`, `killers`, `estimated_licence_fees_gbp`, `analyse_hooks.add_capex_lines` / `add_risk_notes`), versioned `disclaimer`, plus first-class `freshness`. Gated by `LICENSING_CHECKER_V1`. UPRN and CON29 are out of scope.

---

## 🐛 Troubleshooting

### Issue: PDF generation fails
**Solution**: Install wkhtmltopdf
```bash
# Mac
brew install --cask wkhtmltopdf

# Linux
sudo apt-get install wkhtmltopdf
```

### Issue: Port 5000 already in use
**Solution**: Change port in app.py
```python
app.run(debug=True, port=5001)  # Use different port
```

### Issue: Dependencies fail to install
**Solution**: Update pip and setuptools
```bash
pip install --upgrade pip setuptools
pip install -r requirements.txt
```

---

## 🤝 Contributing

1. Fork the repository
2. Create a feature branch (`git checkout -b feature/amazing-feature`)
3. Commit changes (`git commit -m 'Add amazing feature'`)
4. Push to branch (`git push origin feature/amazing-feature`)
5. Open a Pull Request

---

## 📄 License

MIT License - see LICENSE file for details

---

## 👨‍💻 Author

**Metusa Property** - Professional Deal Sourcing & Analysis

- Website: [metusaproperty.co.uk](https://metusaproperty.co.uk)
- Email: uche@metusaproperty.co.uk

---

## 🙏 Acknowledgments

- Property investment formulas based on industry standards
- Stamp duty calculations per UK government guidelines
- UI design inspired by modern fintech applications

---

## 📊 Metalyzi Benchmark Database

The platform includes a proprietary benchmark database covering UK postcode districts, built from government open data sources (all Open Government Licence).

### Data Sources

| Source | Data | Update Frequency |
|--------|------|-----------------|
| **Land Registry PPD** | Median/avg sold prices, transaction counts per district | Monthly |
| **VOA PRMS** | Median/quartile rents by local authority + bedrooms | Annual |
| **ONS HPI** | 5-year compound price growth rates | Monthly |

### Database Schema

Two Supabase tables:
- `postcode_benchmarks` — district-level price, rent, yield, void rate, and growth data
- `benchmark_update_log` — pipeline run history with error tracking

### Running the Pipeline

```bash
# Set environment variables
export SUPABASE_URL=https://your-project.supabase.co
export SUPABASE_SERVICE_KEY=your-service-role-key

# Seed initial data for priority districts (first run)
python scripts/update_benchmarks.py --seed

# Monthly update (all sources)
python scripts/update_benchmarks.py

# Update specific source only
python scripts/update_benchmarks.py --source land-registry
python scripts/update_benchmarks.py --source voa
```

### Automated Monthly Updates

The pipeline can be triggered via the `/api/benchmarks/update` endpoint (protected by `BENCHMARK_CRON_SECRET` header). Set up an external cron service (e.g., cron-job.org) to call:

```
POST https://metusa-deal-analyzer.onrender.com/api/benchmarks/update
Headers: X-Cron-Secret: <your-secret>
```

Schedule: `0 9 15 * *` (9am on 15th of each month)

### How Benchmarks Power Deal Analysis

When a deal is analysed:
1. `get_benchmark_for_postcode()` queries the database with a 4-level fallback (exact match → district+type → district-only → nearest prefix)
2. Benchmark data is injected into the Claude AI prompt as structured context
3. The frontend displays a "Benchmark Comparison" panel showing the deal vs district medians
4. The existing `compare_to_regional_benchmark()` function also runs using the hardcoded REGIONAL_BENCHMARKS dictionary for backwards compatibility

### Priority Seed Districts

LS1, LS2, LS6, LS11, M1, M14, M40, B1, B29, L1, L8, S1, S2, NG1, NG7, E1, E3, N17, SE15, SW9, W12, BL1, BL9, WN1, SK1, SK16, BS1, BS3, GL1, OX1, CB1, MK1, NE1, NE6, SR1, TS1, HU1, G1, G42, EH1, EH6, CF1, CF24

---

## Deal Advisor API

In-app chat that explains a signed-in user's own analysed deals, using the methodology files in `advisor/knowledge/` (the manifest is `knowledge.json`). Routes live under `/v1/*` and use the same Bearer Supabase access token and CORS rules as `POST /v1/deals`.

The feature is **off** until `ADVISOR_ENABLED=true`. While it is off every advisor route returns HTTP 404:

```json
{ "error": "advisor_disabled", "message": "Deal Advisor is not enabled." }
```

Apply `supabase/migrations/20261207_advisor_conversations.sql` before turning it on. That migration creates `advisor_conversations`, `advisor_messages` and `advisor_user_memory`, each with row level security on `auth.uid()`. The API uses the service role and still filters every query by the signed-in `user_id`.

### Environment variables

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `ADVISOR_ENABLED` | to turn the feature on | `false` | Feature flag |
| `AI_PROVIDER` | yes, when enabled | `anthropic` | Same gateway as the AI deal score |
| `AI_MODEL` | no | `claude-sonnet-4-6` | Default model when `ADVISOR_MODEL` is unset |
| `ANTHROPIC_MODEL` | no | — | Legacy alias, still honoured by the gateway |
| `ANTHROPIC_API_KEY` | yes, when enabled | — | Provider key used by the gateway |
| `ADVISOR_MODEL` | no | falls back to `AI_MODEL` | Model override for advisor calls only |
| `ADVISOR_MAX_TOKENS` | no | `1000` | Chat reply token cap |
| `ADVISOR_REVIEW_MAX_TOKENS` | no | `700` | Review token cap |
| `ADVISOR_MEMORY_MAX_TOKENS` | no | `300` | Memory summariser token cap |
| `ADVISOR_TIMEOUT_SECONDS` | no | `60` | Provider timeout |
| `ADVISOR_MAX_TOPICS` | no | `6` | Extra knowledge files after policy + law |
| `ADVISOR_MAX_KNOWLEDGE_CHARS` | no | `48000` | Cap on knowledge text in the prompt |
| `ADVISOR_MAX_HISTORY` | no | `10` | Prior messages sent back to the model |
| `ADVISOR_DAILY_LIMIT_FREE` | no | `8` | Messages per UTC day, no active subscription |
| `ADVISOR_DAILY_LIMIT_PAY_PER_DEAL` | no | `15` | Active `plan_id` containing pay-per-deal |
| `ADVISOR_DAILY_LIMIT_STARTER` | no | `40` | Active starter plan |
| `ADVISOR_DAILY_LIMIT_PRO` | no | `120` | Active pro plan, or any other active plan |
| `ADVISOR_DAILY_LIMIT_UNLIMITED` | no | `400` | Active unlimited plan |
| `SUPABASE_URL` | yes, in production | — | Already used by `/v1/deals` |
| `SUPABASE_SERVICE_KEY` | yes, in production | — | Service role. User JWTs are never the `apikey` |

Plan lookup reuses `check_subscription`: an active row in `subscriptions` for the user's email. No active row means the free cap. An active row with no recognisable `plan_id` uses the pro cap. Chat messages and reviews both count. The memory summariser does not.

### POST /v1/advisor/chat

```json
{
  "message": "What does the cash flow say?",
  "deal_id": "optional-uuid-of-a-saved-analysis-or-screener-deal",
  "conversation_id": "optional-uuid-from-a-previous-reply",
  "stream": false
}
```

`deal_id` must be an analysis or screener deal owned by the token's user. A foreign or unknown id is HTTP 404. The service reads that row's inputs and the engine outputs (SDLT, yield, cash flow, ROI, score) and the model is told to report the engine figures.

Plain JSON response (HTTP 200):

```json
{
  "conversation_id": "uuid",
  "reply": "Plain-English answer.\n\nThis is general information based on the deal data in Metalyzi, not financial, legal or tax advice. ...",
  "flags": [
    {
      "code": "cashflow",
      "severity": "deal_killer",
      "title": "Negative or near-zero monthly cash flow",
      "detail": "Engine monthly cash flow is £-40. Negative cash flow is a deal-killer on these figures."
    }
  ],
  "disclaimer": "This is general information based on the deal data in Metalyzi, not financial, legal or tax advice. For anything that depends on law, tax, lending or contracts, speak to a qualified solicitor, tax adviser or mortgage broker.",
  "deal_id": "uuid-or-null",
  "topics": ["advisor-policy", "law-currency", "core-screening"]
}
```

`flags` follow the policy order: `permission_legality`, `stale_law`, `refinance_75`, `cashflow`, `roi`, `valuation`, `demand`, `missing_data`. Severity is `deal_killer`, `warning` or `info`. `topics` is for debugging; do not show those ids to the user.

Set `"stream": true` for `text/event-stream` instead of JSON. The reply is produced, saved, then delivered as events:

```
event: meta
data: {"conversation_id":"...","flags":[],"disclaimer":"...","deal_id":null,"topics":["advisor-policy","law-currency"]}

event: delta
data: {"text":"...chunk..."}

event: done
data: {"conversation_id":"..."}
```

### GET /v1/advisor/conversations

Optional query `limit` (default 50, max 100).

```json
{
  "conversations": [
    {
      "id": "uuid",
      "deal_id": "uuid-or-null",
      "deal_source": "saved_analyses",
      "title": "What does the cash flow say?",
      "created_at": "2026-12-07T13:00:00+00:00",
      "updated_at": "2026-12-07T13:00:00+00:00"
    }
  ]
}
```

### GET /v1/advisor/conversations/\<id\>

Same object plus `messages`: `{id, role, content, flags, created_at}`. Another user's id is HTTP 404.

### POST /v1/advisor/review

```json
{ "deal_id": "uuid" }
```

```json
{
  "deal_id": "uuid",
  "verdict": "stop",
  "verdict_label": "Do not proceed on current facts",
  "flags": [
    {
      "code": "permission_legality",
      "severity": "deal_killer",
      "title": "Permission and legality",
      "detail": "..."
    }
  ],
  "missing_data": ["sold comparables"],
  "explanation": "Short paragraph naming the biggest issue and the next check.\n\nThis is general information...",
  "disclaimer": "This is general information based on the deal data in Metalyzi, not financial, legal or tax advice. For anything that depends on law, tax, lending or contracts, speak to a qualified solicitor, tax adviser or mortgage broker.",
  "topics": ["advisor-policy", "law-currency"],
  "source": "model"
}
```

`verdict` is `go`, `caution` or `stop`. `verdict_label` is the policy phrase: Looks workable, Conditional, Weak, or Do not proceed on current facts. A deal-killer forces `stop` even if the model said otherwise. `source` is `model` or `fallback` (fallback means the written review used the stored figures because the model reply was unusable).

### Errors

| HTTP | `error` | When |
|---|---|---|
| 401 | `unauthorised` | Missing or rejected Bearer token |
| 400 | `validation_error` | Bad JSON, empty message, bad UUID |
| 404 | `advisor_disabled` | `ADVISOR_ENABLED` is not on |
| 404 | `not_found` | Deal or conversation is not this user's |
| 429 | `rate_limited` | Daily cap. Body includes `plan`, `limit`, `used` |
| 502 | `advisor_unavailable` | The model call failed |
| 503 | `storage_unavailable` | Supabase or the advisor migration is missing |

Every reply includes the disclaimer above. The advisor will not discuss another user's data, and it will not invent comparables or rents.

## 📞 Support

For support, email uche@metusaproperty.co.uk or open an issue on GitHub.

---

**Ready to analyze your first deal?** Run `./run.sh` and open http://localhost:5000 🚀

