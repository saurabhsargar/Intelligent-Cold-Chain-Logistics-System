import os
import sys
import uuid
import json
import urllib
from html import escape
from pathlib import Path
from dotenv import load_dotenv
import streamlit as st
import pandas as pd
from sqlalchemy import create_engine, text
from langchain_core.messages import HumanMessage, ToolMessage

# ==========================================
# 1. IMMEDIATE PATH & ENVIRONMENT RESOLUTION
# ==========================================
script_dir = Path(__file__).resolve().parent  # points to src/
project_root = script_dir.parent              # climbs to project root

if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

load_dotenv(project_root / ".env")

# Import the dispatch agent graph.
from src.orchestrator import AGENT_LLM_SETTING, dispatch_agent

# ==========================================
# 2. SQL CREDENTIALS MAPPING FROM .ENV
# ==========================================
db_host = os.getenv("SQL_SERVER_HOST", "localhost")
db_port = os.getenv("SQL_SERVER_PORT", "1433")
db_user = os.getenv("SQL_AGENT_USER", "cold_chain_agent")
db_password = os.getenv("SQL_AGENT_PASSWORD")

# Engine for the Agent to write logs using its standard credentials
connection_string = (
    f"DRIVER={{ODBC Driver 18 for SQL Server}};"
    f"SERVER={db_host},{db_port};"
    f"DATABASE=master;"
    f"UID={db_user};"
    f"PWD={db_password};"
    f"Encrypt=no;"
    f"TrustServerCertificate=yes;"
)

log_params = urllib.parse.quote_plus(connection_string)

log_engine = create_engine(f"mssql+pyodbc:///?odbc_connect={log_params}")

def write_audit_log(session_id, node_name, tool_name, content):
    """Silently writes agent execution traces to the SQL audit table using agent permissions."""
    try:
        with log_engine.connect() as conn:
            conn.execute(text("""
                INSERT INTO cold_chain.AgentAuditLog (SessionID, NodeExecuted, ToolName, Content)
                VALUES (:session_id, :node_name, :tool_name, :content)
            """), {
                "session_id": session_id,
                "node_name": node_name,
                "tool_name": tool_name,
                "content": content
            })
            conn.commit()
    except Exception as e:
        print(f"Audit Log Failed (Silent): {e}")

DISPATCH = "Dispatch Console"
AUDIT = "Audit Log"
ASSISTANT_ICON = ":material/support_agent:"
STARTER_QUESTIONS = (
    (
        "Fleet telemetry",
        "Review a historical reading near Los Angeles.",
        ":material/local_shipping:",
        "Use fleet telemetry to find a historical reading between latitude 33.7 and 33.9 "
        "and longitude -118.2 and -118.0. Summarize its recorded time, cargo temperature, "
        "risk classification, and delay probability.",
    ),
    (
        "Corridor weather",
        "Check conditions near the Port of Long Beach.",
        ":material/cloud:",
        "Use the corridor weather tool to check current conditions near the Port of Long Beach "
        "at latitude 33.75 and longitude -118.22. Report the external temperature, wind speed, "
        "and when the weather was checked.",
    ),
    (
        "SOP guidance",
        "Look up the temperature rules for fresh perishables.",
        ":material/fact_check:",
        "Search the cold-chain SOP for the temperature limits for fresh perishables "
        "and the required actions when the upper limit is exceeded. Cite the policy.",
    ),
)


def reset_conversation():
    st.session_state.ui_messages = []
    st.session_state.thread_id = str(uuid.uuid4())


def queue_starter(prompt):
    st.session_state.starter_prompt = prompt


def render_sidebar():
    with st.sidebar:
        st.html("""
            <div class="dispatch-brand">
                <span class="dispatch-mark" aria-hidden="true">❄</span>
                <div><strong>Cold Chain</strong><span>Dispatch Console</span></div>
            </div>
        """)
        mode = st.radio(
            "Workspace",
            (DISPATCH, AUDIT),
            label_visibility="collapsed",
            key="workspace",
        )
        st.button(
            "New conversation",
            icon=":material/add:",
            width="stretch",
            on_click=reset_conversation,
            key="new_conversation",
        )
        with st.container(key="session_details"):
            model = escape(AGENT_LLM_SETTING)
            session = escape(st.session_state.thread_id[:8])
            st.html(f"""
                <dl class="dispatch-session">
                    <div><dt>Model</dt><dd>{model}</dd></div>
                    <div><dt>Session</dt><dd><code>{session}</code></dd></div>
                </dl>
            """)
    return mode


def render_heading(title, description):
    st.html(f"""
        <header class="dispatch-heading">
            <h1>{title}</h1>
            <p>{description}</p>
        </header>
    """)


def render_welcome():
    st.html("""
        <section class="dispatch-hero" aria-labelledby="dispatch-hero-title">
            <div class="dispatch-hero-copy">
                <h2 id="dispatch-hero-title">Investigate a cold&#8209;chain incident</h2>
                <p>Start with a location, a temperature reading, or a question about an operating procedure.</p>
            </div>
        </section>
    """)
    with st.container(key="starter_questions"):
        st.markdown("### Start with a question")
        for index, (column, question) in enumerate(zip(st.columns(3), STARTER_QUESTIONS)):
            title, description, icon, prompt = question
            with column:
                st.button(
                    f"**{title}**\n\n{description}",
                    key=f"starter_{index}",
                    icon=icon,
                    width="stretch",
                    on_click=queue_starter,
                    args=(prompt,),
                )


def render_trace(trace):
    if trace["type"] == "tool_input":
        st.json(trace["args"])
    else:
        st.code(trace["content"], language="text")


def render_tool_activity(traces):
    if not traces:
        return

    requests = [trace for trace in traces if trace["type"] == "tool_input"]
    results = [trace for trace in traces if trace["type"] == "tool_output"]
    with st.expander(f"Tool activity · {len(traces)} events", icon=":material/receipt_long:"):
        for tab, entries in zip(st.tabs(["Requests", "Results"]), (requests, results)):
            with tab:
                if not entries:
                    st.caption("No events in this view.")
                for trace in entries:
                    st.markdown(f"**{trace['name']}**")
                    render_trace(trace)


def stream_dispatch(user_input):
    final_response = ""
    traces = []
    thread_id = st.session_state.thread_id
    thread_config = {"configurable": {"thread_id": thread_id}}
    progress = st.empty()

    with progress.status("Reviewing your question", expanded=False) as status:
        events = dispatch_agent.stream(
            {"messages": [HumanMessage(content=user_input)]},
            config=thread_config,
            stream_mode="updates",
        )
        for event in events:
            for node_name, node_state in event.items():
                if node_name == "reasoner":
                    latest_msg = node_state["messages"][-1]
                    for call in getattr(latest_msg, "tool_calls", []):
                        status.update(label="Preparing a tool request")
                        trace = {"type": "tool_input", "name": call["name"], "args": call["args"]}
                        with st.expander(f"Request · {trace['name']}"):
                            render_trace(trace)
                        traces.append(trace)
                        write_audit_log(thread_id, "reasoner", call["name"], json.dumps(call["args"]))

                    if latest_msg.content:
                        final_response = latest_msg.content
                        status.update(label="Preparing the response")
                        write_audit_log(thread_id, "reasoner_final", "LLM Text Synthesis", final_response)

                elif node_name == "tools":
                    status.update(label="Retrieving data")
                    for msg in node_state.get("messages", []):
                        if isinstance(msg, ToolMessage):
                            trace = {"type": "tool_output", "name": msg.name, "content": msg.content}
                            with st.expander(f"Result · {trace['name']}"):
                                render_trace(trace)
                            traces.append(trace)
                            write_audit_log(thread_id, "tools", msg.name, msg.content)

        if final_response:
            status.update(label="Dispatch review complete", state="complete", expanded=False)
        else:
            status.update(label="Dispatch review incomplete", state="error", expanded=False)

    if final_response:
        progress.empty()
        st.markdown(final_response)
        render_tool_activity(traces)
        st.session_state.ui_messages.append({
            "role": "assistant", "content": final_response, "traces": traces,
        })
    else:
        st.error("The dispatch agent returned no response.")


def render_dispatch_page():
    render_heading(DISPATCH, "Review fleet telemetry, corridor weather, and cold-chain procedures.")
    typed_prompt = st.chat_input(
        "Ask a dispatch question…",
        key="dispatch_prompt",
    )
    starter_prompt = st.session_state.pop("starter_prompt", None)
    user_input = typed_prompt or starter_prompt

    if not st.session_state.ui_messages and not user_input:
        render_welcome()

    for entry in st.session_state.ui_messages:
        avatar = ASSISTANT_ICON if entry["role"] == "assistant" else None
        with st.chat_message(entry["role"], avatar=avatar):
            st.markdown(entry["content"])
            render_tool_activity(entry.get("traces", []))

    if user_input:
        st.session_state.ui_messages.append({"role": "user", "content": user_input})
        with st.chat_message("user"):
            st.markdown(user_input)
        with st.chat_message("assistant", avatar=ASSISTANT_ICON):
            stream_dispatch(user_input)


def load_audit_records(username, password):
    admin_params = urllib.parse.quote_plus(
        "DRIVER={ODBC Driver 18 for SQL Server};"
        f"SERVER={db_host},{db_port};"
        "DATABASE=master;"
        f"UID={username};"
        f"PWD={password};"
        "Encrypt=no;"
        "TrustServerCertificate=yes;"
    )
    admin_engine = create_engine(f"mssql+pyodbc:///?odbc_connect={admin_params}")
    try:
        with admin_engine.connect() as conn:
            return pd.read_sql("""
                SELECT LogID, Timestamp, SessionID, NodeExecuted, ToolName, Content
                FROM cold_chain.AgentAuditLog
                ORDER BY Timestamp DESC
            """, conn)
    finally:
        admin_engine.dispose()


def render_audit_records(records):
    if records.empty:
        st.info("No audit records yet. Submit a question in the Dispatch Console.")
        return

    latest = records["Timestamp"].iloc[0]
    latest_label = latest.strftime("%d %b %Y · %H:%M") if pd.notna(latest) else "—"
    with st.container(key="audit_summary"):
        events, sessions, last_event = st.columns((1, 1, 1.65))
        events.metric("Events", f"{len(records):,}")
        sessions.metric("Sessions", f"{records['SessionID'].nunique():,}")
        last_event.metric("Latest event", latest_label)

    st.markdown("### Recorded activity")
    st.dataframe(
        records,
        column_config={
            "LogID": st.column_config.NumberColumn("ID", format="%d"),
            "Timestamp": st.column_config.DatetimeColumn("Recorded at", format="DD MMM YYYY, HH:mm"),
            "SessionID": "Session",
            "NodeExecuted": "Graph node",
            "ToolName": "Tool or action",
            "Content": "Payload",
        },
        hide_index=True,
        width="stretch",
        height=560,
    )


def render_audit_page():
    render_heading("Dispatch Audit Log", "Review tool requests, returned data, and assistant responses.")

    with st.container(key="audit_sign_in"):
        with st.form("admin_auth_form"):
            st.markdown("### Administrator sign-in")
            st.caption("Enter your SQL administrator credentials to load the audit log.")
            user_column, password_column = st.columns(2)
            with user_column:
                username = st.text_input("Admin username", value=os.getenv("SQL_ADMIN_USER", ""))
            with password_column:
                password = st.text_input("Admin password", type="password")
            submitted = st.form_submit_button(
                "Load audit log", type="primary", icon=":material/lock_open:",
            )

    if not submitted:
        return

    if username != os.getenv("SQL_ADMIN_USER") or password != os.getenv("SQL_ADMIN_PASSWORD"):
        st.error("Invalid administrator credentials.")
        return

    try:
        records = load_audit_records(username, password)
    except Exception as error:
        st.error(f"Database query failed: {error}")
        return

    st.success("Administrator access verified.")
    render_audit_records(records)


st.set_page_config(
    page_title="Cold Chain Dispatch Console",
    page_icon=":material/ac_unit:",
    layout="wide",
    initial_sidebar_state="auto",
)
st.html(script_dir / "ui.css")

if "thread_id" not in st.session_state:
    st.session_state.thread_id = str(uuid.uuid4())

if "ui_messages" not in st.session_state:
    st.session_state.ui_messages = []

if render_sidebar() == DISPATCH:
    render_dispatch_page()
else:
    render_audit_page()
