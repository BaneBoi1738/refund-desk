"""
Refund Desk engine: clean the two trackers, match them into one record per RF number,
calculate the deduction, and raise the daily-check flags.

Deliberately NO AI in this file. Matching money records must be exact and repeatable,
so it is plain rules. AI is used only where the input is messy human text (see ai.py).
"""
import re
import pandas as pd
import numpy as np

# ---------------- policy & SLA assumptions (the brief gives none; inferred from the data) ----------------
DOMESTIC_AIRPORTS = {"DEL", "BOM", "MAA", "CCU", "BLR", "HYD", "GOI", "PNQ", "AMD", "COK"}
DEDUCTION_START = pd.Timestamp("2026-05-03")   # first deduction seen in Finance data
DEDUCTION_MIN = 1500                           # ₹ floor
DEDUCTION_RATE = 0.08                          # 8% of refund
APPROVAL_LIMIT = 20000                         # 94% of refunds above this got a sign-off Feb-May, none below
SLA_HANDOFF_DAYS = 2                           # Support -> Finance (observed median 2)
SLA_PAYOUT_DAYS = 5                            # Finance received -> paid (observed p75 4)
SLA_APPROVAL_DAYS = 2                          # waiting for a sign-off

# ---------------- cleaning helpers ----------------
def norm_id(v):
    if pd.isna(v):
        return None
    m = re.search(r"RF[\s\-_]*0*(\d+)", str(v).upper())
    return f"RF-{m.group(1)}" if m else None


def parse_date(v):
    if pd.isna(v):
        return pd.NaT
    if hasattr(v, "year"):
        return pd.Timestamp(v)
    s = str(v).strip()
    for f in ("%d-%m-%Y", "%d/%m/%y", "%d/%m/%Y", "%Y-%m-%d", "%d-%m-%y"):
        try:
            return pd.to_datetime(s, format=f)
        except Exception:
            pass
    return pd.to_datetime(s, dayfirst=True, errors="coerce")


def agent_key(v):
    return re.sub(r"[^a-z0-9]", "", str(v).lower())


def is_international(route):
    if not isinstance(route, str) or "-" not in route:
        return False
    return route.split("-")[1].strip().upper() not in DOMESTIC_AIRPORTS


def expected_deduction(amount, route, request_date=None):
    """Written-down version of the rule found in the data:
    international route -> the larger of ₹1,500 or 8% (rounded to ₹100); domestic -> 0."""
    if pd.isna(amount) or not is_international(route):
        return 0.0
    if request_date is not None and not pd.isna(request_date) and pd.Timestamp(request_date) < DEDUCTION_START:
        return 0.0
    return float(max(DEDUCTION_MIN, round(amount * DEDUCTION_RATE, -2)))


# ---------------- load + clean ----------------
def load(path_or_file):
    x = pd.ExcelFile(path_or_file)
    sup = x.parse("Support_Tracker")
    fin = x.parse("Finance_Tracker")
    esc = x.parse("Escalations")
    sup.columns = ["Ticket_Raw", "Agent_Raw", "Route", "Refund_Amount", "Request_Date", "Last_Updated",
                   "Status", "Handled_By", "Channel", "Notes"]
    fin.columns = ["Ref_Raw", "Agent_Raw", "Route", "Amount_Paid", "Deduction", "Received_On", "Processed_On",
                   "Payout_Status", "Approved_By", "Remarks"]
    esc.columns = ["Escalation_ID", "Raised_On", "Ref_Raw", "Raised_By", "Agent_Raw", "Channel", "Complaint",
                   "Status", "Resolved_On", "Days_Open"]

    names = pd.concat([sup.Agent_Raw, fin.Agent_Raw, esc.Agent_Raw]).astype(str)
    canon = {}
    for k, g in names.groupby(names.map(agent_key)):
        g = g.str.strip().str.replace(r"\s+", " ", regex=True)
        mixed = g[g.str.contains(r"[a-z]") & g.str.contains(r"[A-Z]")]
        canon[k] = (mixed if len(mixed) else g).value_counts().index[0]

    for df, idc, dates in ((sup, "Ticket_Raw", ["Request_Date", "Last_Updated"]),
                           (fin, "Ref_Raw", ["Received_On", "Processed_On"]),
                           (esc, "Ref_Raw", ["Raised_On", "Resolved_On"])):
        df["RF"] = df[idc].map(norm_id)
        df["Agent"] = df.Agent_Raw.map(lambda v: canon[agent_key(v)])
        for c in dates:
            df[c] = df[c].map(parse_date)
    sup["Status"] = sup.Status.astype(str).str.strip()
    fin["Deduction"] = np.where(fin.Deduction.isna() & (fin.Payout_Status == "Refund Done"), 0, fin.Deduction)

    # duplicates: Support keeps the latest-updated row per ticket (remember the ones that disagreed);
    # Finance keeps the row with a real payment remark over "re-entry"/"duplicate check pending".
    sup = sup.sort_values(["RF", "Last_Updated"])
    conflicting = set(sup[sup.duplicated("RF", keep=False)].groupby("RF").Refund_Amount.nunique()
                      .loc[lambda s: s > 1].index)
    sup = sup.drop_duplicates("RF", keep="last")
    fin["_pref"] = fin.Remarks.astype(str).str.strip().isin(["re-entry", "duplicate check pending"]).astype(int)
    fin = fin.sort_values(["RF", "_pref"]).drop_duplicates("RF", keep="first").drop(columns="_pref")
    return sup, fin, esc, sorted(canon.values()), conflicting


# ---------------- one record per RF ----------------
def build_record(sup, fin, conflicting=()):
    s = sup.set_index("RF")[["Agent", "Route", "Refund_Amount", "Request_Date", "Last_Updated", "Status",
                             "Handled_By", "Channel", "Notes"]]
    f = fin.set_index("RF")[["Agent", "Route", "Amount_Paid", "Deduction", "Received_On", "Processed_On",
                             "Payout_Status", "Approved_By", "Remarks"]]
    r = s.join(f, how="outer", rsuffix="_F")
    r["In_Support"] = r.index.isin(s.index)
    r["In_Finance"] = r.index.isin(f.index)
    r["Agent"] = r.Agent.fillna(r.Agent_F)
    r["Route"] = r.Route.fillna(r.Route_F)
    r = r.drop(columns=["Agent_F", "Route_F"])
    r.index.name = "RF"

    # --- deduction: what the agent will actually get ---
    gross = r.Refund_Amount.fillna(r.Amount_Paid + r.Deduction.fillna(0))
    start = r.Received_On.fillna(r.Request_Date)   # rule dated from when Finance gets it
    r["Refund_Amount_Gross"] = gross
    r["Deduction_Expected"] = [expected_deduction(a, rt, d) for a, rt, d in zip(gross, r.Route, start)]
    paid = r.Payout_Status == "Refund Done"
    r["Agent_Gets"] = np.where(paid, r.Amount_Paid, gross - r.Deduction_Expected)
    r["Agent_Gets_Basis"] = np.where(paid, "Paid (actual)", "Expected (rule)")
    r["Conflicting_Entries"] = r.index.isin(list(conflicting))
    return r


# ---------------- daily check ----------------
FLAG_RULES = [
    # code, title, owner, action
    ("F1", "Closed by Support, never reached Finance", "Support lead",
     "Send to Finance today; correct what the agent was told"),
    ("F2", "Closed by Support, Finance not paid yet", "Support lead",
     "Reopen the ticket; tell the agent the real status"),
    ("F3", "Closed by Support as paid, Finance declined", "Support lead",
     "Tell the agent it was declined, with the reason"),
    ("F4", "In Finance with no Support ticket", "Support lead",
     "Create the Support ticket so the agent has a reference"),
    ("F5", "Over ₹20k, waiting for sign-off too long", "Finance lead / backup approver",
     "Approve or decline today"),
    ("F6", "Payout overdue", "Finance lead", "Pay or record the blocker"),
    ("F7", "Agent quoted full amount, deduction applies", "Support (ticket owner)",
     "Tell the agent the net amount and why"),
    ("F8", "Paid by Finance, Support ticket still open", "Support (ticket owner)",
     "Close and send the payment confirmation"),
    ("F9", "Support never recorded the amount", "Support (ticket owner)",
     "Fill in the refund amount"),
    ("F10", "Ticket logged twice with different amounts", "Support (ticket owner)",
     "Confirm the right amount; delete the other entry"),
    ("F11", "Escalation with no RF number", "Support lead",
     "Find or create the ticket; reply to the agent"),
]
FLAG_META = {c: (t, o, a) for c, t, o, a in FLAG_RULES}


def daily_check(r, esc, today):
    today = pd.Timestamp(today)
    flags = []

    def add(rf, code, days_late=0, detail=""):
        title, owner, action = FLAG_META[code]
        row = r.loc[rf] if (rf is not None and rf in r.index) else None
        flags.append(dict(
            RF=rf, Flag=code, Problem=title, Owner=owner, Action=action,
            Agent=None if row is None else row.Agent,
            Route=None if row is None else row.Route,
            Refund_Amount=None if row is None else row.Refund_Amount_Gross,
            Deduction=None if row is None else row.Deduction_Expected,
            Agent_Gets=None if row is None else row.Agent_Gets,
            Days_Late=int(max(days_late, 0)), Detail=detail))

    for rf, x in r.iterrows():
        closed = x.Status == "Closed"
        if x.In_Support and not x.In_Finance:
            age = (today - x.Request_Date).days - SLA_HANDOFF_DAYS
            if closed:
                add(rf, "F1", age, f"Closed {x.Last_Updated:%d %b} with note '{x.Notes}'")
        if x.In_Finance and not x.In_Support:
            add(rf, "F4", (today - x.Received_On).days, f"Finance status: {x.Payout_Status}")
        if x.In_Support and x.In_Finance:
            if closed and x.Payout_Status == "Pending Payout":
                add(rf, "F2", (today - x.Last_Updated).days, f"Finance: {x.Remarks}")
            if closed and x.Payout_Status == "Declined":
                add(rf, "F3", (today - x.Last_Updated).days, f"Finance: {x.Remarks}")
            if not closed and x.Payout_Status == "Refund Done":
                add(rf, "F8", (today - x.Processed_On).days, f"Paid {x.Processed_On:%d %b}")
        if x.In_Finance and x.Payout_Status == "Pending Payout":
            waited = (today - x.Received_On).days
            if x.Refund_Amount_Gross > APPROVAL_LIMIT and waited > SLA_APPROVAL_DAYS:
                add(rf, "F5", waited - SLA_APPROVAL_DAYS, f"Waiting {waited} days; Finance: {x.Remarks}")
            elif waited > SLA_PAYOUT_DAYS:
                add(rf, "F6", waited - SLA_PAYOUT_DAYS, f"Waiting {waited} days; Finance: {x.Remarks}")
        # deduction not reflected in what Support quoted (open refunds only: it can still be fixed before payout)
        if x.In_Support and x.Deduction_Expected > 0 and x.Payout_Status != "Refund Done" and x.Status != "Not Eligible" \
                and x.Payout_Status != "Declined":
            add(rf, "F7", 0, f"Quoted ₹{x.Refund_Amount:,.0f}; agent gets ₹{x.Agent_Gets:,.0f}")
        if x.In_Support and pd.isna(x.Refund_Amount):
            add(rf, "F9", 0, "")
        if x.Conflicting_Entries:
            add(rf, "F10", 0, "Two Support rows with different amounts")

    for _, e in esc.iterrows():
        if pd.isna(e.RF) and e.Status == "Open":
            add(None, "F11", (today - e.Raised_On).days,
                f"{e.Escalation_ID} from {e.Agent} via {e.Channel}: {e.Complaint}")

    out = pd.DataFrame(flags)
    if out.empty:
        return out
    order = {c: i for i, (c, *_rest) in enumerate(FLAG_RULES)}
    out["_o"] = out.Flag.map(order)
    return out.sort_values(["_o", "Days_Late"], ascending=[True, False]).drop(columns="_o").reset_index(drop=True)


def next_rf(r, also_taken=()):
    nums = [int(i.split("-")[1]) for i in list(r.index) + list(also_taken) if isinstance(i, str)]
    return f"RF-{max(nums) + 1}"
