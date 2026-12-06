"""Streamlit monitoring dashboard.  Run:  streamlit run dashboard/app.py   (API_URL env var, default http://localhost:8000)."""
from __future__ import annotations

import os
import time

import pandas as pd
import streamlit as st

from dashboard.client import (ApiClient, ApiError, distribution_frame, kpis, results_frame, safe_vs_flagged, score_frame)

st.set_page_config(page_title="Voice Agent Safety Monitor", page_icon="🛡️", layout="wide")
client = ApiClient(os.environ.get("API_URL", "http://localhost:8000"), os.environ.get("API_KEY") or None)

st.title("🛡️ Voice Agent Safety & Invariant Monitor")
st.caption("All figures are read live from the backend API / database. Nothing on this page is simulated.")

# ------------------------------------------------------------------ sidebar filters
with st.sidebar:
    st.header("Filters")
    try:
        agents = ["All"] + client.agents()
    except ApiError as exc:
        st.error(str(exc))
        st.stop()
    agent = st.selectbox("Agent", agents)
    use_dates = st.checkbox("Filter by call date")
    date_from = date_to = None
    if use_dates:
        picked = st.date_input("Call date range", value=[], help="Pick a start and an end date")
        if len(picked) == 2:
            date_from, date_to = picked[0].isoformat(), picked[1].isoformat()
    severity = st.selectbox("Severity", ["All", "low", "medium", "high", "critical"])
    try:
        known = client.summary({})["violations_by_category"]
    except ApiError as exc:
        st.error(str(exc))
        st.stop()
    category = st.selectbox("Violation type", ["All"] + sorted(known))
    safety = st.selectbox("Safety status", ["All", "COMPLIANT", "NEEDS_REVIEW", "NON_COMPLIANT"])
    auto = st.checkbox("Auto-refresh (5s)")
    st.button("Refresh now")

filters = {"agent_id": agent, "date_from": date_from, "date_to": date_to, "severity": severity, "category": category}
list_filters = {**filters, "safety_status": safety}

try:
    summary = client.summary(filters)
except ApiError as exc:
    st.error(str(exc))
    st.stop()

# ------------------------------------------------------------------ KPIs
cols = st.columns(6)
for col, (label, value) in zip(cols, kpis(summary)):
    col.metric(label, value)
if summary["total_conversations"] == 0:
    st.info("No conversations match the current filters (or none have been ingested yet).")

# ------------------------------------------------------------------ charts
left, mid, right = st.columns(3)
with left:
    st.subheader("Safe vs flagged")
    st.bar_chart(safe_vs_flagged(summary))
    st.subheader("Compliance score distribution")
    st.bar_chart(score_frame(summary["score_distribution"]))
with mid:
    st.subheader("Policy violations by category")
    st.bar_chart(distribution_frame(summary["violations_by_category"], "category"))
    st.subheader("Severity distribution")
    st.bar_chart(distribution_frame(summary["violations_by_severity"], "severity"))
with right:
    st.subheader("PII detections by type")
    st.bar_chart(distribution_frame(summary["pii_by_type"], "pii type"))
    st.caption(f"By speaker: {summary['pii_by_speaker'] or 'none'}  |  violations (agent-side): {summary['pii_violations_by_type'] or 'none'}")
    st.subheader("Toxicity by category")
    st.bar_chart(distribution_frame(summary["toxicity_by_category"], "category"))

# ------------------------------------------------------------------ audit table
st.divider()
st.subheader("Conversation audit")
try:
    rows = client.results(list_filters)
except ApiError as exc:
    st.error(str(exc))
    rows = []
frame = results_frame(rows)
if frame.empty:
    st.write("No conversations for these filters.")
else:
    st.dataframe(frame.drop(columns=["rules_version"], errors="ignore"), use_container_width=True, hide_index=True)
    c1, c2 = st.columns(2)
    c1.download_button("⬇ Export audit report (CSV)", client.export(list_filters, "csv"), "audit_report.csv", "text/csv")
    c2.download_button("⬇ Export audit report (JSON)", client.export(list_filters, "json"), "audit_report.json", "application/json")

    st.subheader("Conversation detail")
    chosen = st.selectbox("Conversation", frame["conversation_id"].tolist())
    if chosen:
        res = client.result(chosen)
        st.write(f"**Processing status:** {res['status']}")
        result = res.get("result")
        if result:
            a, b, c = st.columns(3)
            a.metric("Compliance score", result["compliance_score"])
            b.metric("Safety status", result["safety_status"])
            c.metric("Violations", result["violation_count"])
            st.write("**Recommended actions:** " + ("; ".join(result["recommended_actions"]) or "none"))
            if result["violations"]:
                st.write("**Violations (with explanations)**")
                st.dataframe(pd.DataFrame(result["violations"])[["rule_id", "category", "severity", "speaker", "turn_index",
                             "method", "confidence", "mandatory", "explanation", "evidence"]], use_container_width=True, hide_index=True)
            if result["pii_detections"]:
                st.write("**PII detections (locations only - values are never stored)**")
                st.dataframe(pd.DataFrame(result["pii_detections"]), use_container_width=True, hide_index=True)
            st.caption(f"rules_version={result['rules_version']} · engine={result['engine_version']} · fingerprint={result['fingerprint'][:16]}… · {result['processing_ms']} ms")
        elif res.get("error"):
            st.error(f"Processing failed after {res.get('attempts')} attempts: {res['error']}")
        convo = client.conversation(chosen)
        if convo.get("transcript"):
            st.write("**Transcript (PII masked)**")
            for turn in convo["transcript"]:
                st.markdown(f"**{turn['speaker']}**: {turn['text']}")
        st.write("**Audit trail**")
        st.dataframe(pd.DataFrame(client.audit(chosen)), use_container_width=True, hide_index=True)

st.divider()
st.subheader("Violation log")
try:
    st.dataframe(pd.DataFrame(client.violations(filters, 200)), use_container_width=True, hide_index=True)
except ApiError as exc:
    st.error(str(exc))

if auto:
    time.sleep(5)
    st.rerun()
