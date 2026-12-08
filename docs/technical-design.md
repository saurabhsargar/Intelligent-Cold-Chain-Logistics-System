# Technical Design Document — Intelligent Cold Chain Logistics System

The Cold Chain Dispatch Console helps a dispatcher investigate a recorded fleet condition, check current weather at a location, and find the applicable Standard Operating Procedure (SOP). It combines data from SQL Server, Open-Meteo, and Pinecone into a response with inspectable tool evidence. The dispatcher decides whether to contact a driver, escalate an incident, or divert a vehicle.

## Contents

1. [System architecture](#1-system-architecture)
2. [Data ingestion and policy retrieval](#2-data-ingestion-and-policy-retrieval)
3. [Agent orchestration](#3-agent-orchestration)
4. [Data access and auditing](#4-data-access-and-auditing)
5. [Streamlit interface](#5-streamlit-interface)
6. [Worked incident example](#6-worked-incident-example)
7. [Verification and implementation boundaries](#7-verification-and-implementation-boundaries)

## 1. System architecture

### 1.1 High-level design

The application has two data preparation paths and one interactive request path. Fleet observations are stored as structured rows for filtering and aggregation. SOP passages are embedded for semantic retrieval. During a dispatch request, LangGraph lets the reasoning model call these sources and look up weather when coordinates are available.

![System architecture. The fleet CSV feeds a SQL Server view, SOP documents feed Pinecone, and Streamlit exchanges messages with LangGraph. The tool node looks up fleet, weather, and policy data. Streamlit writes and reads the audit log.](images/system-architecture.png)

### 1.2 Component responsibilities

| Component | Responsibility | Implementation |
| --- | --- | --- |
| Presentation | Collect questions, show streamed progress and tool evidence, maintain visible chat history, and display authorized audit results | [Streamlit UI](../src/ui.py) |
| Orchestration | Maintain message state, route tool calls, return results to the model, and end completed turns | [LangGraph orchestrator](../src/orchestrator.py) |
| Tool integration | Execute fleet queries, request current weather, and retrieve SOP passages | [Agent tools](../src/agent_tools.py) |
| Fleet data | Store imported observations and expose the columns the assistant uses | [CSV importer](../scripts/ingest_legacy_data.py) · [Fleet view](../scripts/setup_security_and_view.sql) |
| Policy data | Extract, embed, and update searchable passages | [SOP indexer](../scripts/ingest_sop_pinecone.py) · [Current SOP](../data/policy/Cold_Chain_Incident_SOP_v2.md) |
| Audit | Store tool requests, tool results, and reasoner text by session | [Audit table](../scripts/setup_audit_log.sql) · [Streamlit audit writer](../src/ui.py#L51) |

The three evidence sources have different time and measurement semantics. SQL Server returns historical cargo readings and recorded risk indicators. Open-Meteo supplies query-time external weather. The SOP supplies rules to interpret observations against the conditions stated in the policy.

## 2. Data ingestion and policy retrieval

### 2.1 Fleet CSV to SQL Server

The included CSV has **32,065 observations and 26 source columns**. Timestamps range from January 1, 2021 to August 29, 2024. The importer uses pandas to select nine columns, renames them to simulate a legacy fleet schema, and adds `SYS_INGEST_FLAG = 'Y'`. SQLAlchemy and `pyodbc` write the DataFrame to `dbo.TBL_SC_FLEET_HIST_RAW`. The importer replaces that table on each run and omits the pandas index. [Source dataset](../data/raw/dynamic_supply_chain_logistics_dataset.csv) · [Import implementation](../scripts/ingest_legacy_data.py#L21)

The view `cold_chain.VW_ACTIVE_FLEET` exposes understandable column names and casts cargo temperature to `FLOAT`. The ingestion flag stays in the raw table. The following mapping is also the field contract available to the SQL tool. [View definition](../scripts/setup_security_and_view.sql#L8)

| CSV field | Raw SQL column | Fleet view column |
| --- | --- | --- |
| `timestamp` | `TS_UTC` | `Timestamp` |
| `vehicle_gps_latitude` | `V_LAT` | `Latitude` |
| `vehicle_gps_longitude` | `V_LON` | `Longitude` |
| `iot_temperature` | `IOT_TEMP_VAL_C` | `Current_Temperature_C` |
| `cargo_condition_status` | `CGO_COND_CD` | `Cargo_Condition_Code` |
| `risk_classification` | `RISK_CLS_TXT` | `Risk_Classification` |
| `delay_probability` | `DELAY_PROB_DEC` | `Delay_Probability` |
| `port_congestion_level` | `PRT_CNG_LVL` | `Port_Congestion_Level` |
| `route_risk_level` | `RT_RSK_IDX` | `Route_Risk_Index` |

The view selects all imported observations. `Current_Temperature_C` is the temperature at the row's timestamp. Shipment identity, active status, cargo type, and ETA are outside the view's field contract. Ask the dispatcher for any of those inputs when they are needed to apply a policy.

### 2.2 SOP indexing

The policy pipeline discovers `.md`, `.txt`, `.pdf`, `.csv`, and `.xlsx` files in `data/policy`. It splits Markdown on headers before applying character-based chunking. Text and extractable PDF pages use the character splitter directly. The splitter targets 600 characters with 60 characters of overlap. For spreadsheets and CSV policy files, each populated row becomes a passage. The index stores the passage and metadata, including the source filename and format. [Document parsing](../scripts/ingest_sop_pinecone.py#L95)

Each vector has an ID of the form `<filename>-chunk-<number>`. The script upserts batches of up to 100 passages and uses a per-index content-hash cache to skip unchanged files. For an updated file already in the cache, it parses the replacement before removing the old vectors. It removes indexed passages for files deleted from the policy directory. A file's new hash is recorded after its batches succeed. [Incremental indexing](../scripts/ingest_sop_pinecone.py#L159)

| Embedding configuration | Encoder | Index | Expected dimensions |
| --- | --- | --- | --- |
| Local | `BAAI/bge-m3` by default, running on CPU | `cold-chain-sop-local` | 1,024 |
| OpenAI | `OpenAIEmbeddings` using the wrapper's default model | `cold-chain-sop-openai` | 1,536 |

Both indexes use cosine similarity. Ingestion and retrieval use the same embedding configuration so a question is compared with passages in the same vector space. At runtime the retriever returns up to two passages. It passes the retrieved text and source filenames to the reasoning model. This is the system's retrieval-augmented generation (RAG) path. [Index configuration](../scripts/ingest_sop_pinecone.py#L33) · [Runtime retrieval](../src/agent_tools.py#L151)

## 3. Agent orchestration

### 3.1 State and execution loop

`AgentState` contains an ordered list of LangChain messages. The `add_messages` reducer merges graph updates into that state. The compiled graph uses `MemorySaver` to checkpoint messages by `thread_id` in process memory. Follow-up questions can reuse earlier messages on the same thread while that process is running. [State and graph wiring](../src/orchestrator.py#L26)

![Agent execution loop. The reasoner checks for tool calls. If it requests tools, their results are appended to message state and returned to the reasoner. A response without tool calls ends the turn.](images/agent-execution-loop.png)

The `reasoner` invokes a model with the tool definitions bound to it. LangGraph evaluates the resulting message with `tools_condition`. `ToolNode` runs any requested functions, then routes their results back to the reasoner for another pass. A response without tool calls ends the graph turn. The graph specifies routing. The model chooses which tools to call, their arguments, and the order in which it requests them. [Model binding and graph](../src/orchestrator.py#L62)

`Agent_llm` selects the reasoner. The code defines branches for `gpt-4o`, `deepseek-v4-flash`, and local Ollama `qwen2.5:7b`. Reasoner selection is independent of the embedding configuration. The terminal entry point loads the business report prompt as a `SystemMessage`. That prompt requests telemetry, weather, and SOP checks and a structured answer. Streamlit imports the compiled graph and sends the user message directly, so its turns depend on the question, conversation history, and tool descriptions. [Reasoner configuration](../src/orchestrator.py#L33) · [Terminal prompt](../src/prompts/system_prompt.txt) · [Streamlit graph call](../src/ui.py#L196)

### 3.2 Tool contracts

| Tool | Input | Result and decisions |
| --- | --- | --- |
| `query_telemetry_db` | `sql_query` as T-SQL text | Requires a `SELECT` prefix, executes under the dispatch login, and returns column names and up to 10 rows. The row cap limits the tool response. |
| `fetch_corridor_conditions` | Numeric `latitude` and `longitude` | Calls Open-Meteo with a six-second request timeout and returns external temperature and wind speed. The demo corridor score is `8.5` above 10 km/h wind and `2.5` otherwise. |
| `search_compliance_sop` | Natural-language `query` | Searches the selected Pinecone index and returns up to two matching passages with their source filenames and formats. |

The wind-derived corridor score is a contextual heuristic. The port diversion SOP uses the `Port_Congestion_Level` from SQL Server. Use the wind-derived score to interpret current weather and the recorded port level to apply the port SOP. [Tool implementations](../src/agent_tools.py#L80) · [Port congestion rule](../data/policy/Cold_Chain_Incident_SOP_v2.md#2-route-congestion--diversion-tactics)

### 3.3 Degraded results

The tools return diagnostic text for database, weather, and vector retrieval failures. Empty SQL results and empty policy results also have explicit messages. These become tool messages the model can interpret on a later graph pass. A model may try another query, but the tool wrappers define no application-level retry or stale-weather fallback. Streamlit shows an incomplete status when a graph run finishes without response text. [Tool error handling](../src/agent_tools.py#L103) · [Streamlit response handling](../src/ui.py#L237)

## 4. Data access and auditing

### 4.1 SQL authorization

| Database identity | Authorized operations |
| --- | --- |
| SQL administrator | Import fleet data, manage database objects and permissions, and read audit records through the authenticated audit screen |
| `cold_chain_agent` | Read the fleet view and insert audit events into `cold_chain.AgentAuditLog` |

The grant gives the agent `SELECT` on the view. SQL Server explicitly denies that account `SELECT` on the raw fleet table and `INSERT`, `UPDATE`, `DELETE`, and `ALTER` on the `dbo` schema. The tool's `SELECT` prefix check provides an application-level guard. SQL Server permissions enforce the access boundary. Application connection settings and secret values come from environment variables. [Fleet permissions](../scripts/setup_security_and_view.sql#L22) · [Audit grant](../scripts/setup_audit_log.sql#L15) · [Connection setup](../scripts/setup_database.py#L14)

### 4.2 Audit record and write path

| Column | SQL type | Meaning |
| --- | --- | --- |
| `LogID` | `INT IDENTITY` | Primary key assigned to each event |
| `Timestamp` | `DATETIME` | Database timestamp with `GETDATE()` as its default |
| `SessionID` | `VARCHAR(50)` | Streamlit thread identifier |
| `NodeExecuted` | `VARCHAR(50)` | Recorded graph activity, such as `reasoner`, `tools`, or `reasoner_final` |
| `ToolName` | `VARCHAR(100)` | Tool name or `LLM Text Synthesis` |
| `Content` | `NVARCHAR(MAX)` | Serialized tool arguments, returned output, or reasoner text |

The Streamlit event handler writes audit rows using parameterized `INSERT` statements and commits each write. One user turn can produce several rows. The user prompt stays in chat and graph state. Audit writes are best effort. A failed write is reported to the application console while response rendering continues. The dispatch login has an insert-only audit grant and the administrator retains database privileges. The terminal demo streams graph updates without the Streamlit audit writer. [Audit table definition](../scripts/setup_audit_log.sql) · [Audit writer](../src/ui.py#L51) · [Event handling](../src/ui.py#L196)

The SQL preparation script has separate fleet and audit stages. It verifies view access and the raw-table restriction in the fleet stage and checks insert permission in the audit stage. For existing installations, the audit stage can copy records from an earlier schema while preserving IDs and rejecting conflicting IDs. [Database setup and migration](../scripts/setup_database.py)

## 5. Streamlit interface

| Screen | Workflow |
| --- | --- |
| **Dispatch Console** | Start with a typed question or a suggested fleet, weather, or SOP question. Follow progress during the run. Read the answer and open **Tool activity** to inspect raw requests and results. |
| **Audit Log** | Enter SQL administrator credentials to load the audit records. Review event and session counts, the latest event, and the underlying payloads ordered newest first. |

Streamlit stores the displayed conversation and its UUID in `st.session_state`. The same UUID keys the LangGraph checkpoint and relates audit rows to the conversation. Moving between screens preserves the thread. **New conversation** clears the displayed history and creates a new UUID. [Dispatch and session handling](../src/ui.py#L98) · [Audit screen](../src/ui.py#L278)

The interface uses native Streamlit widgets with a shared theme and responsive CSS. The welcome view presents suggested questions, and the live conversation gives the answer and evidence separate visual treatments. [Theme configuration](../.streamlit/config.toml) · [Layout styles](../src/ui.css)

## 6. Worked incident example

> Find the historical fleet reading between latitude 33.7 and 33.9 and longitude −118.2 and −118.0. Assume the cargo was fresh perishables. Check current weather at the returned coordinates and identify the applicable temperature and escalation rules.

The sequence below illustrates one tool order the model may choose. Coordinates from SQL feed the weather lookup, and the SOP passages provide the thresholds used to interpret the record.

![Incident request sequence. Streamlit sends the dispatcher’s message to LangGraph. The agent looks up the historical fleet record, current weather, and SOP passages. Streamlit displays the findings and records the tool and reasoner events.](images/incident-request-sequence.png)

The included CSV has one match for this range. The observation was recorded on **March 31, 2021 at 13:00**, near **33.86553, −118.06232**, with a cargo temperature of **−8.29°C**, a classification of **High Risk**, and a delay probability of **0.937**. [Fleet CSV](../data/raw/dynamic_supply_chain_logistics_dataset.csv)

Under the stated fresh-perishables assumption, the reading falls below the SOP's **0°C to 4°C** range. The SOP defines a separate immediate breach response for temperatures **above 4°C**. The example meets the **Tier 2 escalation** rule because the classification is High Risk and the delay probability exceeds **0.65**. Weather retrieved at those coordinates describes conditions at query time, years after this historical reading. [Temperature and escalation clauses](../data/policy/Cold_Chain_Incident_SOP_v2.md)

## 7. Verification and implementation boundaries

| Check | Expected result |
| --- | --- |
| Fleet ingestion | The included CSV yields 32,065 fleet rows. The view exposes the nine mapped columns. |
| SQL permissions | The dispatch login can query the view, receives a permission error on a direct raw-table query, and can append audit events. |
| SOP retrieval | A question about fresh perishables returns the relevant temperature passage with its source filename. |
| Weather lookup | A coordinate request returns external weather and the wind-based demo score, or a diagnostic when the service call fails. |
| Full dispatch turn | An evidence-based answer appears alongside inspectable tool requests and results. Audit rows share the conversation's session ID. |
| Session controls and audit sign-in | Switching views preserves chat history. Starting a new conversation creates a new thread. Invalid admin credentials leave the audit table hidden. |

The data is snapshot-based, and the project uses imported risk and delay values for analysis. LangGraph checkpoints live in process memory, while audit events persist in SQL Server. The assistant supports decisions about escalation and diversion. Those decisions and their execution remain with the dispatcher.
