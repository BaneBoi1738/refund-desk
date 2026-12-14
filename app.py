"""Refund Desk - BharatTrip refund daily check + AI intake. Run: streamlit run app.py"""
import os
import pandas as pd
import streamlit as st
from rapidfuzz import process, fuzz

import engine as E
import ai

st.set_page_config(page_title="Refund Desk", page_icon="💸", layout="wide")
DEFAULT_DATA = os.path.join(os.path.dirname(__file__), "data", "BharatTrip_Refund_Data.xlsx")

EXAMPLES = {
    "Email: Peak Journeys (5 Jun)": dict(
        sender="Peak Journeys", channel="Email", received="2026-06-05",
        message="Hi, I cancelled booking for DEL-DXB last week and was told I'd get a refund. I haven't received "
                "anything and I don't have any reference number. Please help, my client is asking."),
    "WhatsApp: Nomad Travel (8 Jun)": dict(
        sender="Nomad Travel", channel="WhatsApp", received="2026-06-08",
        message="Bhai refund ka kya hua? BLR-MAA wala. 2 hafte ho gaye, koi jawab nahi."),
    "Internal note: Support agent (11 Jun)": dict(
        sender="Support agent (internal)", channel="Email", received="2026-06-11",
        message="Finance says they never received several of the refunds I closed last month. I marked them done "
                "on my side. Not sure where they went."),
}


def inr(v):
    return "–" if pd.isna(v) else f"₹{v:,.0f}"


@st.cache_data(show_spinner=False)
def run_engine(file_bytes_or_path, today):
    sup, fin, esc, agents, conf = E.load(file_bytes_or_path)
    rec = E.build_record(sup, fin, conf)
    flags = E.daily_check(rec, esc, today)
    return rec, flags, esc, agents


# ---------------- sidebar ----------------
with st.sidebar:
    st.header("Refund Desk")
    st.caption("One refund, one record, one RF number. Only Finance marks it paid. A daily check flags the rest.")
    up = st.file_uploader("Refund workbook (.xlsx)", type="xlsx", help="Leave empty to use the BharatTrip task data")
    today = st.date_input("Run the check as of", pd.Timestamp("2026-06-30"),
                          help="Data snapshot is 30 Jun 2026, so that's the default 'today'")
    try:
        key = st.secrets.get("GEMINI_API_KEY")        # set on Streamlit Cloud
    except Exception:
        key = None
    key = key or os.environ.get("GEMINI_API_KEY")
    if not key:
        key = st.text_input("Gemini API key", type="password",
                            help="Free key from aistudio.google.com. Without one the app uses simple rules.")
    st.markdown("**AI:** " + ("Gemini on" if key else "off (rules fallback)"))
    with st.expander("Assumptions"):
        st.markdown(f"""
- Deduction rule (found in Finance data; matches 79 of 81 deduction cases, 2 can't be checked): **international routes, from 3 May 2026,
  the larger of ₹{E.DEDUCTION_MIN:,} or {E.DEDUCTION_RATE:.0%} (rounded to ₹100)**. Domestic: none.
- Refunds over **₹{E.APPROVAL_LIMIT:,}** need a sign-off (94% of them got one Feb–May, none below).
- Time limits: Support → Finance **{E.SLA_HANDOFF_DAYS} days**, sign-off **{E.SLA_APPROVAL_DAYS} days**,
  payout **{E.SLA_PAYOUT_DAYS} days** (based on how fast it ran Feb–Apr).
- Duplicate Support rows: latest update wins. Finance "re-entry" rows = one payout, not two.
""")

src = up.getvalue() if up else DEFAULT_DATA
rec, flags, esc, agents = run_engine(src, pd.Timestamp(today))

tab1, tab2, tab3 = st.tabs(["📋 Daily check", "📨 New request (email / WhatsApp)", "✉️ Agent update"])

# ---------------- 1. daily check ----------------
with tab1:
    st.subheader(f"Daily check, {pd.Timestamp(today):%d %b %Y}")
    c = st.columns(5)
    c[0].metric("Refunds on record", f"{len(rec):,}")
    c[1].metric("Refunds needing action", f"{flags.RF.nunique() + flags.RF.isna().sum():,}")
    c[2].metric("Closed but never sent to Finance", int((flags.Flag == "F1").sum()))
    c[3].metric("Over ₹20k stuck on sign-off", int((flags.Flag == "F5").sum()))
    owed = flags[flags.Flag.isin(["F1", "F2"])].drop_duplicates("RF").Agent_Gets.sum()
    c[4].metric("Promised to agents, not paid", inr(owed))

    st.markdown("**Who has to act today**")
    by_owner = (flags.groupby(["Owner", "Problem"]).agg(Refunds=("Flag", "size"), Oldest_days_late=("Days_Late", "max"))
                .rename(columns={"Oldest_days_late": "Oldest (days late)"})
                .reset_index().sort_values("Refunds", ascending=False))
    st.dataframe(by_owner, hide_index=True, width="stretch")

    f1, f2 = st.columns(2)
    owner = f1.selectbox("Owner", ["All"] + sorted(flags.Owner.unique()))
    prob = f2.selectbox("Problem", ["All"] + [t for c_, t, *_ in E.FLAG_RULES if t in set(flags.Problem)])
    view = flags.copy()
    if owner != "All":
        view = view[view.Owner == owner]
    if prob != "All":
        view = view[view.Problem == prob]
    show = view[["RF", "Problem", "Agent", "Route", "Refund_Amount", "Deduction", "Agent_Gets", "Days_Late",
                 "Action", "Detail"]].copy()
    for c_ in ["Refund_Amount", "Deduction", "Agent_Gets"]:
        show[c_] = show[c_].map(inr)
    st.dataframe(
        show.rename(columns={"Refund_Amount": "Refund", "Agent_Gets": "Agent gets", "Days_Late": "Days late"}),
        hide_index=True, width="stretch", height=430,
        column_config={"Deduction": st.column_config.TextColumn(help="International: larger of ₹1,500 or 8%. Domestic: none."),
                       "Agent gets": st.column_config.TextColumn(help="Refund minus deduction (actual amount once paid)")})
    st.download_button("Download today's action list (CSV)", view.to_csv(index=False).encode(),
                       f"refund_actions_{pd.Timestamp(today):%Y%m%d}.csv", "text/csv")

    with st.expander("Look up any refund"):
        rf = st.text_input("RF number", "RF-1042").strip().upper()
        rf = E.norm_id(rf)
        if rf in rec.index:
            x = rec.loc[rf]
            a, b, c3 = st.columns(3)
            a.markdown(f"**Support**  \nStatus: {x.Status}  \nNote: {x.Notes}  \nOwner: {x.Handled_By}  \n"
                       f"Requested: {x.Request_Date:%d %b}" if x.In_Support else "**Support**  \n_no ticket_")
            b.markdown(f"**Finance**  \nStatus: {x.Payout_Status}  \nRemark: {x.Remarks}  \n"
                       f"Received: {x.Received_On:%d %b}" if x.In_Finance else "**Finance**  \n_never received_")
            c3.markdown(f"**Money**  \nRefund: {inr(x.Refund_Amount_Gross)}  \nDeduction: {inr(x.Deduction_Expected)}  \n"
                        f"Agent gets: {inr(x.Agent_Gets)} ({x.Agent_Gets_Basis})")
            st.dataframe(flags[flags.RF == rf][["Problem", "Owner", "Action", "Detail"]], hide_index=True,
                         width="stretch")
        elif rf:
            st.warning(f"{rf} is in neither tracker.")

# ---------------- 2. intake ----------------
with tab2:
    st.subheader("Turn an email or WhatsApp into a logged request")
    st.caption("Rule: no RF number, no refund work. Every message that isn't already on record gets one here.")
    pick = st.radio("Try a message from the brief", list(EXAMPLES), horizontal=True)
    ex = EXAMPLES[pick]
    a, b, c3 = st.columns(3)
    sender = a.text_input("From", ex["sender"])
    channel = b.selectbox("Channel", ["WhatsApp", "Email", "Phone note", "Portal"],
                          index=["WhatsApp", "Email", "Phone note", "Portal"].index(ex["channel"]))
    received = c3.date_input("Received", pd.Timestamp(ex["received"]))
    msg = st.text_area("Message, exactly as it arrived", ex["message"], height=110)

    if st.button("Read it", type="primary"):
        data, engine_used, prompt = ai.read_request(msg, sender, channel, str(received), key)
        st.session_state["intake"] = (data, engine_used, prompt, sender, channel, received, msg)

    if "intake" in st.session_state:
        data, engine_used, prompt, sender_, channel_, received_, msg_ = st.session_state["intake"]
        st.caption(f"Read by: {engine_used}")
        if prompt:
            with st.expander("Prompt sent to Gemini"):
                st.code(prompt, language="text")

        # deterministic checks on what the AI read
        name = data.get("agent_name") or sender_
        internal = "internal" in str(sender_).lower()
        agent_list = [g for g in agents if g != "Support"]          # "Support" is a team, not an agency
        match = process.extractOne(name or "", agent_list, scorer=fuzz.WRatio)
        agent = None if internal else (match[0] if match and match[1] >= 85 else None)
        route = (data.get("route") or "").upper() or None
        rf_q = E.norm_id(data.get("rf_reference")) if data.get("rf_reference") else None
        amt = data.get("amount_inr")
        ded = E.expected_deduction(amt, route, pd.Timestamp(received_)) if amt else 0

        l, r_ = st.columns([1, 1])
        with l:
            st.markdown("**What the message says**")
            st.json({k: v for k, v in data.items()})
        with r_:
            st.markdown("**Checked against the record**")
            st.write(f"Agent: **{agent or 'not recognised: ' + str(name)}**"
                     + (f" (matched '{name}')" if agent and agent != name else ""))
            if internal:
                n = int((flags.Flag == "F1").sum())
                st.error(f"This is an internal report, not a refund request. It matches the daily check: "
                         f"**{n} tickets were closed by Support but never reached Finance**. "
                         f"See 'Closed by Support, never reached Finance' in the Daily check tab.")
            elif rf_q and rf_q in rec.index:
                st.success(f"Already on record as **{rf_q}**. Don't log a new one; reply with its status.")
            else:
                cand = rec[(rec.Agent == agent) & (rec.Route == route)] if agent and route else rec.iloc[0:0]
                cand = cand[cand.Request_Date.fillna(cand.Received_On) >= pd.Timestamp(received_) - pd.Timedelta(days=45)]
                if len(cand):
                    st.warning("Possible existing ticket(s) for the same agent and route. Check before logging:")
                    st.dataframe(cand.reset_index()[["RF", "Request_Date", "Status", "Payout_Status", "Refund_Amount"]],
                                 hide_index=True)
                taken = [t["RF"] for t in st.session_state.get("logged", [])]
                new_rf = rf_q or E.next_rf(rec, taken)
                rel = esc[(esc.Agent == agent) & (esc.Status == "Open") &
                          (esc.Raised_On.between(pd.Timestamp(received_) - pd.Timedelta(days=7),
                                                 pd.Timestamp(received_) + pd.Timedelta(days=30)))] if agent else esc.iloc[0:0]
                if len(rel):
                    st.warning("This agent already has open escalations around this date. Link them to the ticket:")
                    st.dataframe(rel[["Escalation_ID", "Raised_On", "Ref_Raw", "Complaint", "Days_Open"]], hide_index=True)
                    # an escalation may already have given this request an RF number that never reached a tracker
                    same = rel[rel.RF.notna() & ~rel.RF.isin(rec.index) &
                               (rel.Raised_On.dt.normalize() == pd.Timestamp(received_).normalize())]
                    if len(same) and not rf_q:
                        rf_q = same.RF.iloc[0]
                        new_rf = rf_q
                        st.info(f"{same.Escalation_ID.iloc[0]} already calls this request **{rf_q}**, but it is in "
                                "neither tracker. Use that number instead of a new one, so there's still one RF per refund.")
                if rf_q and data.get("rf_reference"):
                    st.info(f"The agent quotes **{rf_q}**, but it is in **neither tracker**. Log it under that number.")
                elif not rf_q:
                    st.info(f"Not on record. Log as **{new_rf}**.")
                if amt:
                    st.write(f"Refund {inr(amt)} · deduction {inr(ded)} · **agent gets {inr(amt - ded)}**")
                elif route and E.is_international(route):
                    st.write("International route: the larger of ₹1,500 or 8% will be deducted. Get the amount first.")
                plain = {"amount_inr": "refund amount", "rf_reference": "booking / PNR reference",
                         "cancelled_when": "cancellation date", "route": "route", "agent_name": "agency name"}
                miss = [plain.get(m, m.replace("_", " ")) for m in (data.get("missing_info") or [])]
                if miss:
                    st.write("Ask the agent for: " + ", ".join(miss))
                ticket = dict(RF=new_rf, Agent=agent or name, Route=route, Refund_Amount=amt,
                              Expected_Deduction=ded if amt else None, Agent_Gets=(amt - ded) if amt else None,
                              Request_Date=str(received_), Channel=channel_, Status="Requested",
                              Urgency=data.get("urgency"), Summary=data.get("summary"), Original_Message=msg_)
                if st.button(f"Log {new_rf}"):
                    st.session_state.setdefault("logged", []).append(ticket)

                # acknowledgement to the agent
                facts = dict(rf=new_rf, agent=agent or name, route=route or "your booking",
                             status_line=f"We have logged your refund request as {new_rf}.",
                             next_step=("Please share " + " and ".join(miss) + " so we can send it to Finance.")
                             if miss else "It is now with our Finance team.",
                             refund_amount=amt or 0, deduction=ded, agent_gets=(amt - ded) if amt else 0)
                lang = data.get("language") or "English"
                if st.button("Draft acknowledgement to the agent"):
                    text, used, p2 = ai.draft_reply(facts, lang, channel_, key, msg_)
                    st.text_area(f"Draft ({used})", text, height=150)
                    if p2:
                        with st.expander("Prompt sent to Gemini"):
                            st.code(p2, language="text")

    if st.session_state.get("logged"):
        st.markdown("**Logged this session**")
        lg = pd.DataFrame(st.session_state["logged"])
        st.dataframe(lg, hide_index=True, width="stretch")
        st.download_button("Download new tickets (CSV)", lg.to_csv(index=False).encode(), "new_tickets.csv")

# ---------------- 3. agent update ----------------
with tab3:
    st.subheader("Tell the agent the truth, with the right amount")
    st.caption("The facts come from the record and the rules. Gemini only writes the words. "
               "If its draft contains an amount that isn't in the facts, it is blocked and a template is used.")
    flagged = [f for f in flags.RF.dropna().unique()]
    rf = st.selectbox("Refund", flagged + [i for i in rec.index if i not in set(flagged)])
    x = rec.loc[rf]
    reason = {"supplier not confirmed": "waiting for the airline to confirm the refund",
              "hold - amount mismatch": "being checked because two different amounts were recorded",
              "awaiting approval": "waiting for a manager's sign-off", "pending manager sign-off": "waiting for a manager's sign-off",
              "in queue": "in the payment queue"}
    if x.Payout_Status == "Refund Done":
        status = f"Your refund was paid on {x.Processed_On:%d %b %Y}."
        nxt = "If you can't see it, reply with your bank details and we'll trace it with the payment reference."
    elif x.Payout_Status == "Pending Payout" and str(x.Remarks).strip() == "hold - amount mismatch" and x.Deduction_Expected > 0:
        status = ("Your refund is with our Finance team. It was held because the amount we told you earlier "
                  "did not include the cancellation fee. Sorry for the confusion.")
        nxt = f"We expect to pay it within {E.SLA_PAYOUT_DAYS} working days."
    elif x.Payout_Status == "Pending Payout":
        status = f"Your refund is with our Finance team, {reason.get(str(x.Remarks).strip(), 'being processed')}."
        nxt = f"We expect to pay it within {E.SLA_PAYOUT_DAYS} working days."
    elif x.Payout_Status == "Declined":
        status = f"Your refund was not approved: {x.Remarks}."
        nxt = "Reply if you think this is wrong and we will review it."
    elif x.In_Support and not x.In_Finance:
        status = ("We're sorry: we told you this refund was done, but it had not reached our Finance team. "
                  "It has now been sent to them." if x.Status == "Closed" else "Your refund is being prepared for Finance.")
        nxt = f"We expect to pay it within {E.SLA_PAYOUT_DAYS} working days."
    else:
        status, nxt = "Your refund is being processed.", ""
    facts = dict(rf=rf, agent=x.Agent, route=x.Route, status_line=status, next_step=nxt,
                 refund_amount=float(x.Refund_Amount_Gross or 0),
                 deduction=float(x.Deduction if x.Payout_Status == "Refund Done" and pd.notna(x.Deduction) else x.Deduction_Expected),
                 agent_gets=float(x.Agent_Gets or 0))
    a, b = st.columns(2)
    lang = a.selectbox("Language", ["English", "Hinglish"])
    ch = b.selectbox("Send by", ["WhatsApp", "Email"], index=1)
    st.json(facts)
    if st.button("Draft message", type="primary"):
        text, used, p3 = ai.draft_reply(facts, lang, ch, key)
        st.text_area(f"Draft ({used})", text, height=170)
        if p3:
            with st.expander("Prompt sent to Gemini"):
                st.code(p3, language="text")
