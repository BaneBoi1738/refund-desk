"""
AI layer. Used only where the input is messy human language:
  1. read_request()  - turn a raw email / WhatsApp (English or Hinglish) into a structured refund request
  2. draft_reply()   - write the message to the travel agent from facts the engine already checked

Guardrails:
  - The model never decides amounts, matches or status. It only reads text and writes text.
  - draft_reply() is checked: every rupee figure in the draft must come from the facts, else we fall back
    to a plain template. No invented money.
  - No API key? Everything still runs on simple rules, so the demo never breaks.
"""
import json, os, re

# Tried in order. gemini-3.5-flash-lite is what Google's API recommends for new free keys (Dec 2026).
MODELS = [m for m in [os.environ.get("GEMINI_MODEL"), "gemini-3.5-flash-lite", "gemini-flash-lite-latest",
                      "gemini-3.5-flash", "gemini-flash-latest"] if m]

READ_PROMPT = """You log refund requests for BharatTrip, a B2B travel company. Travel agents send requests
by email or WhatsApp, sometimes in Hinglish. Read the message and return ONLY a JSON object:

{{
  "agent_name": string or null,          // travel agency that sent it
  "route": string or null,               // airport codes as XXX-YYY, e.g. "BLR-MAA"
  "amount_inr": number or null,          // only if a rupee amount is written in the message
  "rf_reference": string or null,        // an existing RF number if one is quoted, e.g. "RF-1098"
  "cancelled_when": string or null,      // as written, e.g. "last week"
  "days_waiting": number or null,        // only if stated, e.g. "2 hafte" -> 14
  "language": "English" | "Hinglish" | "Hindi" | "Other",
  "urgency": "high" | "medium" | "low",  // high if the end customer is chasing or it has waited 2+ weeks
  "summary": string,                     // one plain-English line
  "missing_info": [string]               // what Support must ask the agent, in plain words,
                                         // e.g. "refund amount", "booking / PNR reference", "cancellation date"
}}

Rules: do not guess values that are not in the message; use null. The sender field may contain the agency name.
Sender: {sender}
Channel: {channel}
Received: {received}
Message:
\"\"\"{message}\"\"\""""

REPLY_PROMPT = """Write a short reply from BharatTrip Support to a travel agent about their refund.
Use ONLY these facts. Do not add any amount, date, reason or promise that is not in the facts.
Copy amounts exactly as written in the facts (e.g. "₹26,800").
{language_rule}
Channel: {channel} (WhatsApp: max 4 short lines, no subject. Email: greeting, 3-5 lines, sign off "BharatTrip Support").
Always include the RF number. If a deduction applies: say the deduction, its reason (from deduction_reason, word for
word in meaning) and what the agent will receive, in one or two simple sentences.

Facts:
{facts}

Return only the message text."""


def _client(api_key):
    if not api_key:
        return None
    try:
        from google import genai
        return genai.Client(api_key=api_key)
    except Exception:
        return None


def _call(client, prompt, json_mode=False):
    from google.genai import types
    cfg = types.GenerateContentConfig(temperature=0.2,
                                      response_mime_type="application/json" if json_mode else "text/plain")
    errors = []
    for m in dict.fromkeys(MODELS):           # try each model once, in order
        try:
            resp = client.models.generate_content(model=m, contents=prompt, config=cfg)
            return resp.text, m
        except Exception as e:                # model not available on this key / quota: try next
            errors.append(f"{m}: {str(e)[:120]}")
    raise RuntimeError("all models failed -> " + " | ".join(errors))


# ---------------- 1. read a raw request ----------------
ROUTE_RE = re.compile(r"\b([A-Z]{3})\s*[-–/]\s*([A-Z]{3})\b")   # airport codes are written in capitals
RF_RE = re.compile(r"\bRF[\s\-_]*\d{3,5}\b", re.I)
AMT_RE = re.compile(r"(?:₹|rs\.?|inr)\s*([\d,]+)", re.I)


def read_request_rules(message, sender, channel, received):
    """No-AI fallback: pattern matching. Works on clean messages, misses nuance."""
    route = ROUTE_RE.search(message)
    rf = RF_RE.search(message)
    amt = AMT_RE.search(message)
    hinglish = bool(re.search(r"\b(kya|hua|bhai|nahi|ho gaye|hafte|wala|jawab|kab)\b", message, re.I))
    wk = re.search(r"(\d+)\s*(hafte|weeks?)", message, re.I)
    days = int(wk.group(1)) * 7 if wk else None
    missing = []
    if not route: missing.append("route")
    if not amt: missing.append("refund amount")
    missing.append("booking / PNR reference")
    return {
        "agent_name": sender or None,
        "route": f"{route.group(1)}-{route.group(2)}" if route else None,
        "amount_inr": float(amt.group(1).replace(",", "")) if amt else None,
        "rf_reference": rf.group(0).upper().replace(" ", "-") if rf else None,
        "cancelled_when": None,
        "days_waiting": days,
        "language": "Hinglish" if hinglish else "English",
        "urgency": "high" if (days and days >= 14) or re.search(r"client|customer", message, re.I) else "medium",
        "summary": message.strip().split("\n")[0][:140],
        "missing_info": missing,
    }


def read_request(message, sender, channel, received, api_key=None):
    client = _client(api_key)
    if client is None:
        return read_request_rules(message, sender, channel, received), "rules (no API key)", None
    prompt = READ_PROMPT.format(message=message, sender=sender, channel=channel, received=received)
    try:
        text, model = _call(client, prompt, json_mode=True)
        data = json.loads(re.sub(r"^```(json)?|```$", "", text.strip()).strip())
        return data, f"Gemini ({model})", prompt
    except Exception as e:
        return read_request_rules(message, sender, channel, received), f"rules (Gemini error: {e})", prompt


# ---------------- 2. draft the reply to the agent ----------------
def _money(n):
    return f"₹{n:,.0f}"


def draft_reply_template(f):
    lines = [f"Hi {f['agent']}, update on your refund {f['rf']} ({f['route']}):", f["status_line"]]
    if f.get("deduction"):
        lines.append(f"A cancellation fee of {_money(f['deduction'])} applies on international routes (the larger of ₹1,500 or 8%), "
                     f"so you will receive {_money(f['agent_gets'])} of the {_money(f['refund_amount'])} refund.")
    if f.get("next_step"):
        lines.append(f["next_step"])
    lines.append("BharatTrip Support")
    return "\n".join(lines)


def _numbers_ok(draft, facts):
    """Every rupee figure / big number in the draft must exist in the facts."""
    allowed = {int(round(v)) for v in facts.values() if isinstance(v, (int, float)) and v}
    for v in facts.values():                       # numbers inside text facts (dates, years) are fine too
        if isinstance(v, str):
            allowed |= {int(n.replace(",", "")) for n in re.findall(r"\d[\d,]*", v)}
    found = [int(n.replace(",", "")) for n in re.findall(r"(?<![\w-])(\d{1,3}(?:,\d{2,3})+|\d{4,})(?![\w-])", draft)]
    return all(n in allowed for n in found)


def draft_reply(facts, language, channel, api_key=None, agent_message=""):
    client = _client(api_key)
    if client is None:
        return draft_reply_template(facts), "template (no API key)", None
    # the model sees amounts already formatted and the real reason for any deduction, so it has nothing to guess
    llm_facts = {k: (_money(v) if k in ("refund_amount", "deduction", "agent_gets") and isinstance(v, (int, float)) else v)
                 for k, v in facts.items() if not (k in ("refund_amount", "deduction", "agent_gets") and not v)}
    if facts.get("deduction"):
        llm_facts["deduction_reason"] = ("BharatTrip's cancellation fee on international routes, "
                                         "the larger of ₹1,500 or 8% of the refund")
    if language == "Hinglish":
        rule = ("Write the whole message in Hinglish: Hindi words in Latin script mixed with English, the way the agent "
                f"wrote to us (their message: {agent_message!r}). Polite and warm, use 'aap'.")
    else:
        rule = "Write the whole message in plain, polite English. No Hindi words."
    prompt = REPLY_PROMPT.format(facts=json.dumps(llm_facts, indent=2, ensure_ascii=False), language_rule=rule,
                                 channel=channel)
    try:
        text, model = _call(client, prompt)
        text = text.strip()
        if not _numbers_ok(text, {**facts, **llm_facts}):
            return draft_reply_template(facts), f"template (Gemini draft had an amount not in the facts - blocked)", prompt
        return text, f"Gemini ({model})", prompt
    except Exception as e:
        return draft_reply_template(facts), f"template (Gemini error: {e})", prompt
