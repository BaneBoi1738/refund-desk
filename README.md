# Refund Desk: BharatTrip refund daily check + AI intake

Prototype for the Travclan AI Operations Associate task.

**The problem it targets:** Support and Finance keep separate trackers with no shared reference.
Tickets get closed as "refund done" before Finance ever sees them, a new deduction on international
refunds was never passed on to Support, sign-offs over ₹20k stalled, and email/WhatsApp requests
never get an RF number. Together these drove escalations from 23 (Mar) to 75 (Jun) on flat volume.

## What it does

| Tab | What happens | AI or rules? |
|---|---|---|
| **Daily check** | Cleans both trackers, joins them into one record per RF number, and flags every refund that needs action, with an owner, an action and days late. Shows the **deduction** and **what the agent actually gets** for each refund. | Rules only. Matching money records must be exact and repeatable. |
| **New request** | Paste a raw email or WhatsApp (English or Hinglish). Gemini pulls out agent, route, amount, urgency and what's missing. The app then checks it against the record (existing ticket? open escalation?), works out the deduction, and assigns an RF number. | Gemini reads the text; rules do the checking. |
| **Agent update** | Pick any refund. The app builds the facts (status, amount, deduction, next step) and Gemini writes the message to the agent. **If the draft contains an amount that isn't in the facts, it is blocked** and a template is used. | Gemini writes; rules decide what's true. |

No API key, or Gemini is down? Everything still runs on simple rules, so the demo never breaks.

## Run it

**Hosted:** https://refund-desk-ak3xwwcbvowyugcredaz4l.streamlit.app/

**Locally:**
```bash
pip install -r requirements.txt
export GEMINI_API_KEY=your_key        # optional, free at aistudio.google.com
streamlit run app.py
```

**Deploy (free, ~5 min):** push this folder to GitHub → share.streamlit.io → New app → pick the repo,
main file `app.py` → Advanced settings → Secrets: `GEMINI_API_KEY = "your_key"` → Deploy.

## Rules the app uses (inferred from the data; the brief has no policy documents)

- **Deduction:** international routes, from 3 May 2026, the larger of ₹1,500 or 8% (rounded to ₹100).
  Domestic: none. Matches Finance's deduction exactly on 79 of the 81 refunds that carry one (paid and pending);
  the other 2 (RF-1552, RF-1700) can't be checked because no sheet has their refund amount. 39 of 94 paid
  international refunds since 3 May had no deduction: to verify with Finance.
- **Sign-off:** refunds over ₹20,000 (94% of them were signed off Feb–May, none at or below).
- **Time limits:** Support → Finance 2 days, sign-off 2 days, payout 5 days (how fast it ran Feb–Apr).
- Duplicate Support rows: latest update wins. Finance "re-entry" rows are one payout, not two.

## Files
- `engine.py`: cleaning, matching, deduction rule, daily-check flags (no AI)
- `ai.py`: Gemini prompts, rules fallback, amount guardrail
- `app.py`: Streamlit UI
- `data/`: the task workbook
