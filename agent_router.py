# -*- coding: utf-8 -*-
"""Selective query routing for the existing AgriAgent Streamlit application.

Market -> Market Agent only.
Electricity/solar/irrigation -> Infrastructure Agent only.
Mixed query -> both relevant agents.
Questions about AgriAgent/its agents -> Agent Knowledge response.
"""

import re
import requests
import pandas as pd

MARKET_TERMS = (
    "market", "mandi", "apmc", "price", "tomato", "onion", "potato",
    "crop", "commodity", "selling", "sell", "arrival", "modal", "quintal",
    "profit", "revenue", "mandya", "mysuru", "mysore", "bengaluru",
    "highest price", "minimum price", "maximum price", "market rate",
)
INFRA_TERMS = (
    "electricity", "power supply", "power availability", "feeder",
    "grid", "solar", "pump", "irrigation", "energy", "load",
    "outage", "voltage", "battery", "infrastructure", "npp", "cea",
    "renewable", "electricity hours",
)
AGENT_INFO_TERMS = (
    "your agent", "your agents", "which agent", "what agents", "all agents",
    "agent list", "agent architecture", "agent workflow", "how many agents",
    "about agent", "about agents", "agriagent", "supervisor agent",
    "market agent", "infrastructure agent", "agent capabilities",
)

CEA_BASE = "https://cea.nic.in/api"
CEA_ENDPOINTS = {
    "peak_supply": "/psp_peak.php",
    "energy_supply": "/psp_energy.php",
    "installed_capacity_all": "/installed_capacity_allindia.php",
    "installed_capacity_state": "/installed_capacity_statewise.php",
    "installed_capacity_region": "/installed_capacity.php",
    "installed_capacity_renewable": "/instcap_allindia_res.php",
}
NPP_REPORTS = "https://npp.gov.in/publishedReports"
NPP_DAILY_REPORTS = "https://npp.gov.in/dgrReports"


def route_query(query):
    """Return selected agents; do not run unrelated agents."""
    q = (query or "").strip().lower()
    if not q:
        return []
    asks_about_agents = any(term in q for term in AGENT_INFO_TERMS)
    # If the user asks about agent capabilities, answer that request directly.
    if asks_about_agents and not any(x in q for x in ("current price", "market price", "electricity supply", "solar pump sizing", "irrigation schedule")):
        return ["agent_info"]
    market = any(term in q for term in MARKET_TERMS)
    infra = any(term in q for term in INFRA_TERMS)
    if market and infra:
        return ["market", "infrastructure"]
    if market:
        return ["market"]
    if infra:
        return ["infrastructure"]
    if asks_about_agents:
        return ["agent_info"]
    return ["general"]


def _contains(value, target):
    value = str(value or "").strip().lower()
    target = str(target or "").strip().lower()
    return bool(value and target and (value == target or target in value or value in target))


def run_market_agent(query, get_prices, default_state="Karnataka"):
    """Run the existing Mandi data function and summarize only matching rows."""
    try:
        from intent import parse as parse_intent
        parsed = parse_intent(query)
    except Exception:
        parsed = {}

    crop = parsed.get("crop")
    district = parsed.get("district")
    market = parsed.get("market")
    state = parsed.get("state") or default_state

    if not crop:
        match = re.search(r"\b(tomato|onion|potato|paddy|rice|maize|ragi|banana|arecanut|coconut|groundnut|sugarcane)\b", query, re.I)
        crop = match.group(1).title() if match else None
    if not district and re.search(r"mandya", query, re.I):
        district, market = "Mandya", "Mandya"
    if not crop:
        return {"status": "needs_input", "answer": "Please specify the crop, for example: current tomato price in Mandya APMC."}

    try:
        df, error = get_prices(state, crop)
    except Exception as exc:
        return {"status": "error", "answer": "Market Agent could not retrieve mandi data.", "error": str(exc)}
    if error:
        return {"status": "error", "answer": "Market Agent could not retrieve data from the configured Mandi API.", "error": error}
    if df is None or df.empty:
        return {"status": "no_data", "answer": f"No {crop} price records were returned for {state}."}

    filtered = df.copy()
    if "commodity" in filtered.columns:
        filtered = filtered[filtered["commodity"].astype(str).str.contains(crop, case=False, na=False)]
    if market and "market" in filtered.columns:
        m = filtered["market"].astype(str).str.contains(market, case=False, na=False)
        if m.any():
            filtered = filtered[m]
    elif district:
        masks = []
        if "district" in filtered.columns:
            masks.append(filtered["district"].astype(str).str.contains(district, case=False, na=False))
        if "market" in filtered.columns:
            masks.append(filtered["market"].astype(str).str.contains(district, case=False, na=False))
        if masks:
            m = masks[0]
            for mask in masks[1:]:
                m = m | mask
            if m.any():
                filtered = filtered[m]

    # Never label a different market's row as Mandya.
    if re.search(r"mandya", query, re.I):
        masks = []
        if "market" in filtered.columns:
            masks.append(filtered["market"].astype(str).str.contains("mandya", case=False, na=False))
        if "district" in filtered.columns:
            masks.append(filtered["district"].astype(str).str.contains("mandya", case=False, na=False))
        if masks:
            m = masks[0]
            for mask in masks[1:]:
                m = m | mask
            if not m.any():
                return {"status": "no_market_match", "answer": "No returned record could be confirmed for Mandya APMC. No other market is substituted."}
            filtered = filtered[m]

    for col in ("min_price", "max_price", "modal_price"):
        if col in filtered.columns:
            filtered[col] = pd.to_numeric(filtered[col], errors="coerce")
    if "modal_price" not in filtered.columns or filtered["modal_price"].dropna().empty:
        return {"status": "no_price", "answer": "Matching records were found, but no usable modal price was returned."}

    if "arrival_date" in filtered.columns:
        filtered = filtered.sort_values("arrival_date", ascending=False, na_position="last")
        latest = str(filtered["arrival_date"].dropna().iloc[0]) if filtered["arrival_date"].notna().any() else "Not supplied"
    else:
        latest = "Not supplied"
    row = filtered.iloc[0]
    market_name = row.get("market", market or district or "Karnataka market")
    answer = f"Latest returned {crop} record for {market_name}: modal price ₹{float(row['modal_price']):,.0f} per quintal (reported date: {latest})."
    if pd.notna(row.get("min_price")) and pd.notna(row.get("max_price")):
        answer += f" Reported range: ₹{float(row['min_price']):,.0f}–₹{float(row['max_price']):,.0f} per quintal."
    answer += " This is the latest date in the API response, not a guaranteed live trade quote."
    columns = [c for c in ("arrival_date", "state", "district", "market", "commodity", "variety", "min_price", "max_price", "modal_price") if c in filtered.columns]
    return {
        "status": "success", "answer": answer, "crop": crop, "state": state,
        "market": market_name, "latest_arrival_date": latest,
        "records": filtered[columns].head(30).to_dict(orient="records"),
        "freshness_note": "Prices are reported observations in ₹ per quintal. Check the arrival date before selling."
    }


def run_infrastructure_agent(query, timeout=35):
    """Fetch CEA machine-readable power data; NPP report links are provided separately."""
    q = (query or "").lower()
    if any(t in q for t in ("energy requirement", "energy availability", "energy supply", "mu")):
        dataset = "energy_supply"
    elif "renewable" in q or "solar capacity" in q:
        dataset = "installed_capacity_renewable"
    elif "installed capacity" in q:
        dataset = "installed_capacity_state" if "state" in q or "karnataka" in q else "installed_capacity_all"
    else:
        dataset = "peak_supply"
    url = CEA_BASE + CEA_ENDPOINTS[dataset]
    try:
        response = requests.get(url, timeout=timeout, headers={"User-Agent": "AgriAgent/1.0"})
        response.raise_for_status()
        try:
            payload = response.json()
            if isinstance(payload, list):
                df = pd.json_normalize(payload)
            elif isinstance(payload, dict):
                rows = next((payload[k] for k in ("data", "records", "result") if isinstance(payload.get(k), list)), None)
                df = pd.json_normalize(rows) if rows is not None else pd.json_normalize(payload)
            else:
                df = pd.DataFrame()
        except ValueError:
            from io import StringIO
            try:
                df = pd.read_csv(StringIO(response.text))
            except Exception:
                df = pd.DataFrame({"raw_response": [response.text[:3000]]})
        answer = f"CEA {dataset.replace('_', ' ')} data was retrieved. The returned fields are displayed below; verify the reporting period and state before using a value."
        if df.empty:
            return {"status": "no_data", "answer": "CEA endpoint responded but no tabular records were parsed.", "source": url, "npp_reports": NPP_REPORTS, "note": "NPP report links are provided; farm feeder timings are not inferred from state-level statistics."}
        return {
            "status": "success", "answer": answer, "source": url,
            "dataset": dataset, "records": df.head(100).to_dict(orient="records"),
            "npp_reports": NPP_REPORTS, "npp_daily_reports": NPP_DAILY_REPORTS,
            "note": "CEA system/state-level data does not confirm a particular farm's feeder schedule. NPP reports are downloadable official reports, not an assumed JSON API."
        }
    except Exception as exc:
        return {
            "status": "error", "answer": "Infrastructure Agent could not retrieve the CEA dataset in this run.",
            "error": str(exc), "source": url, "npp_reports": NPP_REPORTS,
            "npp_daily_reports": NPP_DAILY_REPORTS,
            "note": "Check the CEA endpoint and reporting availability. No farm-level supply hours are fabricated."
        }


def answer_agent_info(query):
    """Answer questions about the available AgriAgent modules and their responsibilities."""
    return {
        "status": "success",
        "answer": (
            "AgriAgent's query workflow currently exposes these connected modules:\n"
            "1. Market Agent – Mandi API crop prices, market records, reported min/max/modal prices, and market comparisons.\n"
            "2. Infrastructure Agent – CEA power-supply/energy/installed-capacity data and official NPP report links.\n"
            "3. Intent/Query Router – detects the question domain and selects only the required agent(s).\n"
            "4. Supervisor/UI layer – displays the selected agent's result in the existing Streamlit Ask AgriAgent page.\n"
            "5. Existing dashboard analytics – farmer profile, market-price intelligence, best-market ranking, electricity calculator, farm-profit analysis, decision support, and reports.\n"
            "Some advanced prototype agents in the legacy notebook are not yet independently wired as callable services. Ask a market or electricity question to execute the connected data agent."
        ),
        "agents": ["Market Agent", "Infrastructure Agent", "Intent/Query Router", "Supervisor/UI", "Dashboard Analytics"]
    }


def execute_query(query, get_prices, default_state="Karnataka"):
    """Single entry point for query routing and execution."""
    selected = route_query(query)
    output = {"query": query, "selected_agents": selected, "results": {}}
    if "agent_info" in selected:
        output["results"]["agent_info"] = answer_agent_info(query)
    if "market" in selected:
        output["results"]["market"] = run_market_agent(query, get_prices, default_state)
    if "infrastructure" in selected:
        output["results"]["infrastructure"] = run_infrastructure_agent(query)
    if "general" in selected:
        output["results"]["general"] = {
            "status": "needs_clarification",
            "answer": "Ask about crop/APMC prices, farm profit, electricity, solar, irrigation, CEA/NPP reports, or AgriAgent's agents."
        }
    return output
