"""HMO result fields layered on the shared buy-and-hold maths."""

from __future__ import annotations

from engine.money import r2


def hmo_fields(data: dict, *, monthly_income: float, effective_weeks: float, licence_annual: float, term_years: float) -> dict:
    rooms = float(data.get("roomCount") or 0)
    rate = float(data.get("avgRoomRate") or 0)
    price = float(data.get("purchasePrice") or 0)
    per_room = 0
    if rooms and price:
        per_room = r2((rate * 12) / (price / rooms) * 100)
    return {
        "hmoTotalRooms": rooms,
        "hmoAvgRoomRate": rate,
        "hmoContractRentMonthly": rooms * rate,
        "hmoEffectiveRentMonthly": r2(monthly_income),
        "hmoOccupancyRate": r2(effective_weeks / 52 * 100),
        "hmoLicenceCost": float(data.get("hmoLicenceCost") or 0),
        "hmoLicenceTermYears": term_years,
        "hmoLicenceAnnualAmortisation": r2(licence_annual),
        "hmoYieldPerRoom": per_room,
    }
