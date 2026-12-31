"""
Patient Onboarding Page.

Tab 1: Register a new patient (demographics → POST /patients)
Tab 2: Add / update medical history (→ POST /patients/{id}/history)
Tab 3: View registered patients list
"""

import datetime
import streamlit as st

from app.dashboard import client

st.set_page_config(page_title="Patient Onboarding", page_icon="📋", layout="wide")


st.title("📋 Patient Onboarding")
st.caption("Register patients and maintain their medical history")

TODAY = datetime.date.today()
MIN_DOB = datetime.date(1900, 1, 1)
MAX_DOB = TODAY  # Cannot register a future DOB


tab1, tab2, tab3 = st.tabs(
    ["➕ Register Patient", "🏥 Medical History", "👥 All Patients"]
)


# ── Tab 1: Register Patient ───────────────────────────────────────────────────
with tab1:
    st.subheader("Register New Patient")
    st.markdown(
        "*Patient ID is generated automatically. Basic demographics are stored separately from medical history for data safety.*"
    )

    with st.form("register_patient_form"):
        col1, col2 = st.columns(2)
        with col1:
            full_name = st.text_input("Full Name *", placeholder="Jane Doe")
            dob = st.date_input(
                "Date of Birth",
                value=None,
                min_value=MIN_DOB,
                max_value=MAX_DOB,
            )
        with col2:
            gender = st.selectbox(
                "Gender", ["", "Male", "Female", "Non-binary", "Prefer not to say"]
            )
            phone = st.text_input("Contact Phone", placeholder="+1-555-0000")
        email = st.text_input("Contact Email", placeholder="patient@example.com")

        submitted = st.form_submit_button("✅ Register Patient", type="primary")
        if submitted:
            if not full_name.strip():
                st.error("Full Name is required.")
            else:
                payload = {
                    "full_name": full_name.strip(),
                    "gender": gender or None,
                    "contact_phone": phone or None,
                    "contact_email": email or None,
                }
                if dob:
                    payload["date_of_birth"] = str(dob)
                try:
                    data = client.register(payload)
                except client.BackendError as error:
                    st.error(str(error))
                else:
                    st.success(f"Patient registered. ID: {data['id']}")


# ── Tab 2: Medical History ────────────────────────────────────────────────────
with tab2:
    st.subheader("Add / Update Medical History")
    st.markdown(
        "*Medical history is stored in a separate table for patient data safety.*"
    )

    try:
        patients = client.patients()
    except client.BackendError as error:
        st.error(str(error))
        st.stop()
    patient_options = {f"{p['full_name']} ({p['id']})": p["id"] for p in patients}

    if not patient_options:
        st.info("No patients registered yet. Register a patient in the first tab.")
    else:
        selected_label = st.selectbox("Select Patient", list(patient_options.keys()))
        selected_id = patient_options[selected_label]

        try:
            existing = client.medical_history(selected_id)
        except client.BackendError as error:
            st.error(f"History unavailable. {error}")
        else:
            if existing is not None:
                st.info("Existing history loaded. Clear a field to remove its value.")
            existing = existing or {}
            revision = existing.get("updated_at", "new")
            with st.form(f"medical_history_{selected_id}_{revision}"):
                fields = {
                    "allergies": "Allergies",
                    "current_medications": "Current Medications",
                    "chronic_conditions": "Chronic Conditions",
                    "past_surgeries": "Past Surgeries",
                    "family_history": "Family History",
                    "notes": "Clinical Notes",
                }
                payload = {
                    name: st.text_area(label, value=existing.get(name) or "") or None
                    for name, label in fields.items()
                }
                if st.form_submit_button("💾 Save Medical History", type="primary"):
                    try:
                        changes = {
                            key: value
                            for key, value in payload.items()
                            if key not in existing or value != existing[key]
                        }
                        client.medical_history(selected_id, changes)
                    except client.BackendError as error:
                        st.error(str(error))
                    else:
                        st.success("Medical history saved.")


# ── Tab 3: All Patients ───────────────────────────────────────────────────────
with tab3:
    st.subheader("Registered Patients")
    st.button("🔄 Refresh List")

    if patients:
        st.metric("Total Patients", len(patients))
        for p in patients:
            with st.expander(f"**{p['full_name']}** — `{p['id']}`"):
                col1, col2 = st.columns(2)
                with col1:
                    st.write(f"**DOB:** {p.get('date_of_birth') or '—'}")
                    st.write(f"**Gender:** {p.get('gender') or '—'}")
                with col2:
                    st.write(f"**Phone:** {p.get('contact_phone') or '—'}")
                    st.write(f"**Email:** {p.get('contact_email') or '—'}")
                    st.write(f"**Registered:** {p.get('created_at', '')[:10]}")
    else:
        st.info("No patients registered yet.")
