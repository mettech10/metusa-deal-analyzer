"""Parse a PropertyFormData object, apply methodology defaults, and record assumptions."""

from __future__ import annotations

from methodology import ENGINE_VERSION, METHODOLOGY_VERSION, load_params

_STRATEGY = {
    "btl": "btl",
    "buy-to-let": "btl",
    "hmo": "hmo",
    "brr": "brr",
    "brrr": "brr",
    "brrrr": "brr",
    "flip": "flip",
    "r2sa": "r2sa",
    "sa": "r2sa",
    "r2r": "r2r",
    "rent-to-rent": "r2r",
    "development": "development",
    "dev": "development",
}
_BUYER = {
    "investment": "additional",
    "additional": "additional",
    "first-time": "first-time",
    "first-time-buyer": "first-time",
    "standard": "standard",
    "company": "company",
    "non-resident": "non-resident",
    "nonresident": "non-resident",
}
_KEEP = {
    "address", "postcode", "purchasePrice", "propertyType", "propertyTypeDetail", "tenureType",
    "leaseYears", "investmentType", "sqft", "bedrooms", "condition", "epcBand", "buyerType",
    "refurbishmentBudget", "legalFees", "surveyCosts", "purchaseType", "depositPercentage",
    "interestRate", "mortgageTerm", "mortgageType", "bridgingLTV", "bridgingMonthlyRate",
    "bridgingTermMonths", "bridgingArrangementFee", "bridgingExitFee", "arv", "arvBasis",
    "brrrExitStrategy", "refurbContingencyPercent", "refurbHoldingMonths", "refurbHoldingCostPerMonth",
    "refinanceLTV", "refinanceRate", "refinanceTermYears", "refinanceArrangementFeePercent",
    "refinanceValuationFee", "flipHoldingMonths", "flipCouncilTaxMonthly", "flipInsuranceMonthly",
    "flipUtilitiesMonthly", "flipServiceChargeMonthly", "flipAgentFeePercent", "flipSaleLegalFees",
    "flipMarketingCosts", "flipSaleMonths", "flipOwnershipStructure", "flipTaxBand",
    "flipCGTAllowanceRemaining", "flipCorporationTaxRate", "flipOtherGainsThisYear", "roomCount",
    "avgRoomRate", "hmoLicenceCost", "hmoLicenceTermYears", "hmoRoomVoidWeeks", "saMonthlySARevenue",
    "saSetupCosts", "saOwnershipType", "saNightlyRate", "saOccupancyRate", "saPlatformFeePercent",
    "saCleaningCostPerStay", "saAvgStayLengthNights", "saAvgStaysPerMonth", "saMonthlyLease",
    "saUtilitiesMonthly", "saInsuranceAnnual", "saManagementFeePercent", "saMaintenancePercent",
    "sdltRateType", "monthlyRent", "annualRentIncrease", "voidWeeks", "managementFeePercent",
    "insurance", "maintenance", "maintenancePercent", "groundRent", "bills", "capitalGrowthRate",
    "furnishing", "councilTax", "otherBuyingCosts", "jurisdiction", "taxBand", "r2rMonthlyRevenue",
    "r2rRent", "r2rRepairs", "r2rCouncilTax", "r2rBills", "r2rInternet", "r2rMoneyIn",
    "structureUncertain", "dampUncertain", "wiringUncertain", "saChannelManagerMonthly",
    "floorAreaSqm",
}


def _num(value):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        cleaned = value.strip().replace("£", "").replace(",", "").replace("%", "")
        if cleaned == "":
            return None
        try:
            return float(cleaned)
        except ValueError:
            return None
    return None


def _assume(assumptions, key, label, value, source):
    assumptions.append({"key": key, "label": label, "value": value, "source": source})


def parse_input(raw: dict | None) -> tuple[dict, list[dict]]:
    """Return ``(data, assumptions)``. Unknown keys are dropped."""
    raw = raw or {}
    if not isinstance(raw, dict):
        raw = {}
    defaults = load_params()["defaults"]
    data = {}
    for key, value in raw.items():
        if key in _KEEP:
            data[key] = value
        elif key in {"dealType", "strategy", "investment_type"} and "investmentType" not in raw:
            data["investmentType"] = value
        elif key == "endValue" and "arv" not in raw:
            data["arv"] = value
        elif key == "deposit" and "depositPercentage" not in raw:
            data["depositPercentage"] = value
        elif key in {"mortgageRate", "interest_rate"} and "interestRate" not in raw:
            data["interestRate"] = value
    kind_raw = str(data.get("investmentType") or "btl").strip().lower().replace("_", "-")
    kind = _STRATEGY.get(kind_raw, "btl")
    data["investmentType"] = kind
    assumptions: list[dict] = []

    def take_number(key, label, default, *, source_default="default"):
        if key in raw or key in data and data.get(key) is not None and not (key not in raw and key in {"depositPercentage", "interestRate"} and key not in raw):
            pass
        present = key in raw and raw.get(key) is not None
        # Also treat a value copied from an alias as user-supplied.
        if key in data and data.get(key) is not None and (key in raw or key in {"depositPercentage", "interestRate", "arv", "investmentType"}):
            number = _num(data.get(key))
            if number is None and key not in {"investmentType"}:
                number = default
                source = source_default
            else:
                source = "user" if (key in raw or key in {"depositPercentage", "interestRate", "arv"}) else source_default
            if number is None:
                number = default
            data[key] = number
            _assume(assumptions, key, label, number, "user" if present or key in {"depositPercentage", "interestRate"} and ("deposit" in raw or "mortgageRate" in raw or "interestRate" in raw) else source)
            return number
        data[key] = default
        _assume(assumptions, key, label, default, source_default)
        return default

    price = take_number("purchasePrice", "Purchase price", 0)
    buyer = str(data.get("buyerType") or raw.get("buyerType") or "additional").strip().lower().replace("_", "-")
    buyer = _BUYER.get(buyer, buyer if buyer in _BUYER.values() or buyer in {"company", "non-resident"} else "additional")
    data["buyerType"] = buyer
    _assume(assumptions, "buyerType", "Buyer", buyer, "user" if raw.get("buyerType") else "default")

    if "purchaseType" not in raw or not raw.get("purchaseType"):
        data["purchaseType"] = "mortgage"
        _assume(assumptions, "purchaseType", "Purchase finance", "mortgage", "default")
    else:
        data["purchaseType"] = raw["purchaseType"]
        _assume(assumptions, "purchaseType", "Purchase finance", data["purchaseType"], "user")

    if "mortgageType" not in raw or not raw.get("mortgageType"):
        repayment = str(raw.get("repaymentType") or "").lower()
        data["mortgageType"] = "repayment" if repayment in {"repayment", "capital-and-interest"} else "interest-only"
        _assume(assumptions, "mortgageType", "Mortgage type", data["mortgageType"], "user" if raw.get("repaymentType") or raw.get("mortgageType") else "default")
    else:
        token = str(raw["mortgageType"]).lower()
        data["mortgageType"] = "interest-only" if "interest" in token else "repayment"
        _assume(assumptions, "mortgageType", "Mortgage type", data["mortgageType"], "user")

    if data.get("depositPercentage") is None:
        data["depositPercentage"] = defaults["depositPct"]
        _assume(assumptions, "depositPercentage", "Deposit", defaults["depositPct"], "default")
    else:
        data["depositPercentage"] = float(_num(data["depositPercentage"]) or defaults["depositPct"])
        _assume(assumptions, "depositPercentage", "Deposit", data["depositPercentage"], "user")

    if data.get("interestRate") is None:
        rate = defaults["shortStayInterestRatePct"] if kind == "r2sa" else defaults["interestRatePct"]
        data["interestRate"] = rate
        _assume(assumptions, "interestRate", "Interest rate", rate, "default")
    else:
        data["interestRate"] = float(_num(data["interestRate"]) or 0)
        _assume(assumptions, "interestRate", "Interest rate", data["interestRate"], "user")

    if data.get("mortgageTerm") is None:
        data["mortgageTerm"] = defaults["mortgageTermYears"]
        _assume(assumptions, "mortgageTerm", "Mortgage term (years)", defaults["mortgageTermYears"], "default")
    else:
        data["mortgageTerm"] = float(_num(data["mortgageTerm"]) or defaults["mortgageTermYears"])

    if data.get("managementFeePercent") is None:
        pct = defaults["managementHmoPct"] if kind == "hmo" else defaults["managementSingleLetPct"]
        data["managementFeePercent"] = pct
        _assume(assumptions, "managementFeePercent", "Management", pct, "default")
    else:
        data["managementFeePercent"] = float(_num(data["managementFeePercent"]) or 0)
        _assume(assumptions, "managementFeePercent", "Management", data["managementFeePercent"], "user")

    if data.get("maintenancePercent") is None or float(_num(data.get("maintenancePercent")) or 0) <= 0 and not data.get("maintenance"):
        if data.get("maintenancePercent") is None or float(_num(data.get("maintenancePercent")) or 0) <= 0:
            data["maintenancePercent"] = defaults["maintenanceAndVoidsPct"]
            _assume(assumptions, "maintenancePercent", "Maintenance and voids", defaults["maintenanceAndVoidsPct"], "default" if "maintenancePercent" not in raw else "default")
    else:
        data["maintenancePercent"] = float(_num(data.get("maintenancePercent")) or 0)
        _assume(assumptions, "maintenancePercent", "Maintenance and voids", data["maintenancePercent"], "user")

    if "insurance" not in raw or raw.get("insurance") is None:
        annual = defaults["insuranceBasicLetMonthly"] * 12 if kind == "btl" else 0
        data["insurance"] = annual
        _assume(assumptions, "insurance", "Insurance per year", annual, "default")
    else:
        data["insurance"] = float(_num(raw.get("insurance")) or 0)
        _assume(assumptions, "insurance", "Insurance per year", data["insurance"], "user")

    if "legalFees" not in raw or raw.get("legalFees") is None:
        data["legalFees"] = defaults["legalFees"]
        _assume(assumptions, "legalFees", "Legal fees", defaults["legalFees"], "default")
    else:
        data["legalFees"] = float(_num(raw.get("legalFees")) or 0)
        _assume(assumptions, "legalFees", "Legal fees", data["legalFees"], "user")

    for key, label, default in (
        ("surveyCosts", "Survey", 0),
        ("refurbishmentBudget", "Refurbishment", 0),
        ("monthlyRent", "Monthly rent", 0),
        ("voidWeeks", "Void weeks", defaults["voidWeeks"]),
        ("bills", "Bills per month", 0),
        ("groundRent", "Ground rent per year", 0),
        ("bedrooms", "Bedrooms", 0),
        ("furnishing", "Furnishing", 0),
        ("councilTax", "Council tax per month", 0),
        ("otherBuyingCosts", "Other buying costs", 0),
    ):
        if key not in data or data.get(key) is None:
            data[key] = default
            if key in {"voidWeeks", "furnishing", "councilTax", "otherBuyingCosts"} or default:
                _assume(assumptions, key, label, default, "default")
        else:
            data[key] = float(_num(data.get(key)) or 0)

    if kind == "hmo":
        rooms = _num(data.get("roomCount"))
        rate = _num(data.get("avgRoomRate"))
        if rooms:
            data["roomCount"] = rooms
        if rate:
            data["avgRoomRate"] = rate
        if (not data.get("monthlyRent")) and rooms and rate:
            data["monthlyRent"] = rooms * rate
            _assume(assumptions, "monthlyRent", "Monthly rent", data["monthlyRent"], "default")
    if data.get("arv") is not None:
        data["arv"] = float(_num(data.get("arv")) or 0)
    if kind in {"flip", "brr"} and data.get("refurbContingencyPercent") is None:
        uncertain = bool(data.get("structureUncertain") or data.get("dampUncertain") or data.get("wiringUncertain"))
        pct = defaults["contingencyUncertainPct"] if uncertain else defaults["contingencyPct"]
        data["refurbContingencyPercent"] = pct
        _assume(assumptions, "refurbContingencyPercent", "Contingency", pct, "default")
    elif data.get("refurbContingencyPercent") is not None:
        data["refurbContingencyPercent"] = float(_num(data["refurbContingencyPercent"]) or 0)
        _assume(assumptions, "refurbContingencyPercent", "Contingency", data["refurbContingencyPercent"], "user")

    if kind == "r2sa" and "saChannelManagerMonthly" not in raw:
        data["saChannelManagerMonthly"] = defaults["channelManagerMonthly"]
        _assume(assumptions, "saChannelManagerMonthly", "Channel manager", defaults["channelManagerMonthly"], "default")
    data["purchasePrice"] = float(_num(data.get("purchasePrice")) or 0)
    data.setdefault("address", "")
    data.setdefault("postcode", "")
    data.setdefault("condition", data.get("condition") or "unknown")
    data.setdefault("annualRentIncrease", float(_num(data.get("annualRentIncrease")) or 0))
    data["_methodologyVersion"] = METHODOLOGY_VERSION
    data["_engineVersion"] = ENGINE_VERSION
    # price is recorded so callers can see a parsed deal even when it is zero
    _ = price
    return data, assumptions
