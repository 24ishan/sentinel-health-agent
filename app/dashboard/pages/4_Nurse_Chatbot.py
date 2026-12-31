"""
Nurse Chatbot Page — LangGraph-powered clinical AI assistant.

The nurse selects a patient from the dropdown, then chats with the AI.
The AI has MCP tools: get_patient_profile, get_medical_history,
get_recent_alerts, search_medical_knowledge.
"""

import uuid
import streamlit as st

from app.dashboard import client

st.set_page_config(page_title="Nurse Chatbot", page_icon="💬", layout="wide")


st.title("💬 Nurse Chatbot")
st.caption("AI clinical assistant — powered by LangGraph + RAG + MCP tools")


def reset_conversation():
    previous = st.session_state.chat_session_id
    st.session_state.chat_session_id = str(uuid.uuid4())
    st.session_state.chat_messages = []
    try:
        client.clear_session(previous)
    except client.BackendError:
        st.warning("Local chat reset. Backend deletion could not be confirmed.")
    else:
        st.success("Conversation reset. Backend confirmed deletion.")


# ── Session state ─────────────────────────────────────────────────────────────
if "chat_session_id" not in st.session_state:
    st.session_state.chat_session_id = str(uuid.uuid4())
if "chat_messages" not in st.session_state:
    st.session_state.chat_messages = []
if "chat_patient_id" not in st.session_state:
    st.session_state.chat_patient_id = None

# ── Sidebar ───────────────────────────────────────────────────────────────────
with st.sidebar:
    st.header("🧑‍⚕️ Session")

    try:
        patients = client.patients()
    except client.BackendError as error:
        st.error(str(error))
        st.stop()
    patient_options = {f"{p['full_name']} ({p['id']})": p["id"] for p in patients}

    if not patient_options:
        st.warning("No patients registered. Go to Patient Onboarding first.")
        st.stop()

    selected_label = st.selectbox(
        "Patient you're consulting about:", list(patient_options.keys())
    )
    selected_id = patient_options[selected_label]

    # Reset conversation when patient changes
    if st.session_state.chat_patient_id != selected_id:
        if st.session_state.chat_patient_id is not None:
            reset_conversation()
        st.session_state.chat_patient_id = selected_id
    if st.button("🗑️ Clear Conversation"):
        reset_conversation()

    st.markdown(f"**Session:** `{st.session_state.chat_session_id[:8]}...`")

    st.markdown("---")
    st.markdown("**AI Tools Available:**")
    st.markdown("- 👤 Patient profile")
    st.markdown("- 🏥 Medical history")
    st.markdown("- 🚨 Recent alerts")
    st.markdown("- 📚 Clinical knowledge base")

# ── Chat area ─────────────────────────────────────────────────────────────────
st.markdown(f"**Consulting about:** {selected_label}")
st.markdown("---")

# Render existing conversation
for msg in st.session_state.chat_messages:
    with st.chat_message(msg["role"]):
        st.markdown(msg["content"])
        if msg.get("tools_used"):
            with st.expander("🔧 Tools used by AI", expanded=False):
                for tool in msg["tools_used"]:
                    st.markdown(f"- `{tool}`")

# ── Input ─────────────────────────────────────────────────────────────────────
prompt = st.chat_input("Ask about this patient...")

if prompt:
    # Show nurse message immediately
    st.session_state.chat_messages.append({"role": "user", "content": prompt})
    with st.chat_message("user"):
        st.markdown(prompt)

    # Call backend and show response
    with st.chat_message("assistant"):
        with st.spinner("Thinking..."):
            try:
                response = client.chat(
                    selected_id, prompt, st.session_state.chat_session_id
                )
            except client.BackendError as error:
                st.error(str(error))
                st.stop()

        reply = response["reply"]
        tools_used = response.get("tools_used")

        st.markdown(reply)

        if tools_used:
            with st.expander("🔧 Tools used by AI", expanded=False):
                for tool in tools_used:
                    st.markdown(f"- `{tool}`")

    # Save to history
    st.session_state.chat_messages.append(
        {
            "role": "assistant",
            "content": reply,
            "tools_used": tools_used,
        }
    )
