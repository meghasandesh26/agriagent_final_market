# -*- coding: utf-8 -*-
"""Query router for the existing AgriAgent Streamlit UI.

Only invokes the agent(s) selected by the farmer's query:
- market questions -> Market Agent only
- electricity/infrastructure questions -> Infrastructure Agent only
- mixed questions -> both agents (when both runners are connected)
"""

import re

try:
    from intent import parse as parse_intent
except ImportError:
    parse_intent = None


MARKET_TERMS = (
    "market", "mandi", "apmc", "price", "tomato", "onion", "potato",
    "crop", "commodity", "selling", "sell", "arrival", "modal", "quintal",
    "profit", "revenue", "mandya", "mysuru", "mysore", "bengaluru",
    "highest price", "minimum price", "maximum price"
)

INFRA_TERMS = (
    "electricity", "power supply", "power availability", "feeder",
    "grid", "solar", "pump", "irrigation", "energy", "load",
    "outage", "voltage", "battery", "infrastructure", "npp", "cea"
)

MARKET_INTENTS = {"market_price", "price_trend", "demand", "profit"}
INFRA_INTENTS = {"electricity", "power_forecast"}


def route_query(query):
    """Return the exact agents that should execute for a farmer question."""
    text = (query or "").strip().lower()
    if not text:
        return []

    has_market = any(term in text for term in MARKET_TERMS)
    has_infra = any(term in text for term in INFRA_TERMS)

    # Explicit domain signals take priority, and mixed questions invoke both.
    if has_market and has_infra:
        return ["market", "infrastructure"]
    if has_market:
        return ["market"]
    if has_infra:
        return ["infrastructure"]

    if parse_intent:
        try:
            intent = parse_intent(query).get("intent")
            if intent in MARKET_INTENTS:
                return ["market"]
            if intent in INFRA_INTENTS:
                return ["infrastructure"]
        except Exception:
            pass

    return ["general"]


def _contains(value, target):
    value = str(value or "").strip().lower()
    target = str(target or "").strip().lower()
    return bool(value and target and (value == target or target in value or value in target))


def run_market_agent(query, get_prices, default_state="Karnataka"):
    """Fetch and filter the existing Mandi API data for one market query."""
    parsed = {}
    if parse_intent:
        try:
            parsed = parse_intent(query)
        except Exception:
            parsed = {}

    crop = parsed.get("crop")
    district = parsed.get("district")
    market = parsed.get("market")
    state = parsed.get("state") or default_state

    if not crop:
        match = re.search(r"\b(tomato|onion|potato|paddy|rice|maize|ragi|banana)\b", query, re.I)
        crop = match.group(1).title() if match else None

    if not district and re.search(r"mandya", query, re.I):
        district, market = "Mandya", "Mandya"

    if not crop:
        return {
            "status": "needs_input",
            "answer": "Please specify the crop, for example: tomato price in Mandya APMC."
        }

    try:
        df, error = get_prices(state, crop)
    except Exception as exc:
        return {"status": "error", "answer": "The Market Agent could not retrieve mandi data.", "error": str(exc)}

    if error:
        return {"status": "error", "answer": "The Market Agent could not retrieve mandi data from the configured Mandi API.", "error": error}

    if df is None or df.empty:
        return {"status": "no_data", "answer": f"No {crop} price records were returned for {state}. This is not a zero price."}

    filtered = df.copy()
    if market and "market" in filtered.columns:
        by_market = filtered[filtered["market"].apply(lambda x: _contains(x, market))]
        if not by_market.empty:
            filtered = by_market
    elif district and "district" in filtered.columns:
        by_district = filtered[filtered["district"].apply(lambda x: _contains(x, district))]
        if not by_district.empty:
            filtered = by_district

    # If the request explicitly names Mandya, do not silently report all Karnataka markets.
    if re.search(r"mandya", query, re.I):
        market_col = filtered["market"].astype(str).str.contains("mandya", case=False, na=False) if "market" in filtered.columns else None
        district_col = filtered["district"].astype(str).str.contains("mandya", case=False, na=False) if "district" in filtered.columns else None
        if market_col is not None and market_col.any():
            filtered = filtered[market_col]
        elif district_col is not None and district_col.any():
            filtered = filtered[district_col]
        else:
            return {
                "status": "no_market_match",
                "answer": "The API returned Karnataka crop records, but no record could be confirmed for Mandya APMC. No other market's price is being presented as Mandya's price."
            }

    for col in ("min_price", "max_price", "modal_price"):
        if col in filtered.columns:
            filtered[col] = __import__("pandas").to_numeric(filtered[col], errors="coerce")

    if "modal_price" not in filtered.columns or filtered["modal_price"].dropna().empty:
        return {"status": "no_price", "answer": "Matching market records were found, but they do not contain a usable modal price."}

    if "arrival_date" in filtered.columns:
        filtered = filtered.sort_values("arrival_date", ascending=False, na_position="last")
        latest_date = str(filtered["arrival_date"].dropna().iloc[0]) if filtered["arrival_date"].notna().any() else "Not supplied"
    else:
        latest_date = "Not supplied"

    row = filtered.iloc[0]
    market_name = row.get("market", market or "Mandya APMC")
    modal = float(row["modal_price"])
    min_price = row.get("min_price")
    max_price = row.get("max_price")

    answer = (
        f"Latest returned {crop} record for {market_name}: modal price ₹{modal:,.0f} per quintal "
        f"(reported arrival date: {latest_date})."
    )
    if min_price == min_price and max_price == max_price:
        answer += f" Reported range: ₹{float(min_price):,.0f}–₹{float(max_price):,.0f} per quintal."
    answer += " This is the latest date present in the API response, not a guarantee of a live trade quote."

    columns = [c for c in (
        "arrival_date", "state", "district", "market", "commodity",
        "variety", "min_price", "max_price", "modal_price"
    ) if c in filtered.columns]

    return {
        "status": "success",
        "answer": answer,
        "crop": crop,
        "state": state,
        "district": district,
        "market": market_name,
        "latest_arrival_date": latest_date,
        "records": filtered[columns].head(20).to_dict(orient="records"),
        "freshness_note": "Prices are reported market observations in ₹ per quintal. Check the arrival date before making a selling decision."
    }


def execute_query(query, market_runner=None, infrastructure_runner=None):
    """Execute only the selected agent(s); runners are injected by the UI."""
    selected = route_query(query)
    output = {"query": query, "executed_agents": selected, "results": {}}

    if "market" in selected:
        if market_runner is None:
            output["results"]["market"] = {"status": "not_configured"}
        else:
            output["results"]["market"] = market_runner(query)

    if "infrastructure" in selected:
        if infrastructure_runner is None:
            output["results"]["infrastructure"] = {"status": "not_configured"}
        else:
            output["results"]["infrastructure"] = infrastructure_runner(query)

    return output
