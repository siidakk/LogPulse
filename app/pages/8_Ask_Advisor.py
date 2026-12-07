"""Ask the Advisor: chat over pipeline outputs, Gemini with rule-based fallback (owner: Claude Pro B)."""
from __future__ import annotations

import json
import os

import streamlit as st

import ui
from agents.advisor import Advisor, GeminiError

ui.setup_page("Ask the Advisor", "💬")
source = ui.sidebar()
ui.page_header("💬 Ask the Advisor", f"Ask about source **{source}** in plain English. Answers cite anomaly ids, incidents and log lines.")

# ------------------------------------------------------------------ settings
env_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
with st.sidebar:
    st.markdown("#### Advisor")
    mode = st.radio("Mode", ["auto", "gemini", "rules"], horizontal=True,
                    help="auto = Gemini if a key is set, else rules · gemini = Gemini only · rules = offline keyword router")
    key = env_key
    if not env_key:
        key = st.text_input("Gemini API key", type="password", help="Kept only in this browser session. Or set GEMINI_API_KEY before launching.") or None
    else:
        st.caption("🔑 Gemini key loaded from environment")
    model = st.text_input("Gemini model (optional)", value=os.environ.get("GEMINI_MODEL", ""),
                          help="Blank = newest stable Flash model available to your key") or None
    if st.button("Clear chat", width="stretch"):
        st.session_state["advisor_chat"] = []

cfg = (source, ui.data_mode(), mode, bool(key), key[-4:] if key else "", model)
if st.session_state.get("advisor_cfg") != cfg:
    st.session_state["advisor"] = Advisor(source=source, data_mode=ui.data_mode(), mode=mode, api_key=key, model=model)
    st.session_state["advisor_cfg"] = cfg
advisor: Advisor = st.session_state["advisor"]
chat: list[dict] = st.session_state.setdefault("advisor_chat", [])

badge = "🤖 Gemini" if advisor.llm_ready else "📏 Rules (offline)"
have = [n for n in ("anomalies", "incidents", "predictions", "recommendations") if ui.available(n)]
st.caption(f"Mode: **{badge}** · data `{ui.data_mode()}` · outputs available: {', '.join(have) or 'none'}")

# ------------------------------------------------------------------ suggested questions
SUGGESTED = [
    "Summarise what's going on in the logs",
    "Why is CPU high on auth-service?",
    "What's the root cause of the latest incident?",
    "Which services are at risk?",
    "What should I do?",
    "Was the 10am traffic spike a problem?",
]
cols = st.columns(3)
clicked = None
for i, q in enumerate(SUGGESTED):
    if cols[i % 3].button(q, key=f"sugg{i}", width="stretch"):
        clicked = q


def render_answer(msg: dict) -> None:
    st.markdown(msg["text"])
    meta = [f"mode: {msg.get('mode')}"]
    if msg.get("note"):
        st.caption(f"ℹ️ {msg['note']}")
    if msg.get("tool_calls"):
        with st.expander(f"Evidence trail: {len(msg['tool_calls'])} tool call(s)"):
            for c in msg["tool_calls"]:
                st.markdown(f"- `{c['tool']}({json.dumps(c['args'])})` → {c['chars']:,} chars")
    st.caption(" · ".join(meta))


# ------------------------------------------------------------------ chat history
for m in chat:
    with st.chat_message(m["role"], avatar="🧑‍💻" if m["role"] == "user" else "🛰️"):
        render_answer(m) if m["role"] == "assistant" else st.markdown(m["text"])

question = st.chat_input("Ask e.g. “Why is order-service slow?”") or clicked
if question:
    with st.chat_message("user", avatar="🧑‍💻"):
        st.markdown(question)
    history = [{"role": m["role"], "text": m["text"]} for m in chat]
    chat.append({"role": "user", "text": question})
    with st.chat_message("assistant", avatar="🛰️"):
        with st.spinner("Investigating logs, anomalies and incidents…"):
            try:
                ans = advisor.answer(question, history=history)
                msg = {"role": "assistant", "text": ans.text, "mode": ans.mode, "note": ans.note, "tool_calls": ans.tool_calls}
            except GeminiError as e:
                msg = {"role": "assistant", "text": f"⚠️ Gemini call failed: `{e}`\n\nSwitch mode to **auto** or **rules** to get an offline answer.",
                       "mode": "gemini (error)"}
        render_answer(msg)
    chat.append(msg)
