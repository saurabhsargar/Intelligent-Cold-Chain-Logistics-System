# Cold Chain Dispatch setup

Work through the phases from the project root in PowerShell. Each phase explains what it builds and how to check it before moving on. If the application is already configured on this machine, go straight to [Phase 5](#phase-5-launch-streamlit). For an older installation with fleet data and audit history, follow the [upgrade steps](#upgrade-an-existing-installation).

## Phase 0. Import the fleet CSV into SQL Server

### 0.1 Prepare Python and SQL Server

Install Python, Docker Desktop, and Microsoft ODBC Driver 18 for SQL Server. Create the virtual environment and install the project dependencies.

~~~powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
~~~

For a new local SQL Server, enter a strong administrator password and start the container with a persistent volume. Use your existing SQL Server if you already have one.

~~~powershell
$sqlPassword = Read-Host -Prompt "SQL Server administrator password" -AsSecureString
$env:MSSQL_SA_PASSWORD = [System.Net.NetworkCredential]::new("", $sqlPassword).Password
docker run --name cold-chain-sql -e ACCEPT_EULA=Y -e MSSQL_SA_PASSWORD -p 127.0.0.1:1433:1433 -v cold-chain-sql-data:/var/opt/mssql -d mcr.microsoft.com/mssql/server:2022-latest
Remove-Item Env:MSSQL_SA_PASSWORD
docker logs cold-chain-sql
~~~

Wait until the logs say SQL Server is ready for client connections.

### 0.2 Configure the ingestion connection

Create a root `.env` file with these settings. Use the container password for `SQL_ADMIN_PASSWORD` when connecting locally. For another SQL Server, enter its host, port, and administrator credentials.

~~~dotenv
SQL_SERVER_HOST=localhost
SQL_SERVER_PORT=1433
SQL_ADMIN_USER=sa
SQL_ADMIN_PASSWORD=
~~~

### 0.3 Convert the CSV to a table

[ingest_legacy_data.py](../scripts/ingest_legacy_data.py) reads the CSV with pandas, keeps nine telemetry fields, maps them to the legacy column names, and writes the result to `dbo.TBL_SC_FLEET_HIST_RAW` in `master`. The import replaces the raw table each time, so run it for a fresh database or a deliberate data refresh.

~~~powershell
.\.venv\Scripts\python.exe scripts/ingest_legacy_data.py
~~~

**Check the result.** Connect to `localhost,1433` and select `master` in your SQL editor using the administrator credentials. For the local container, enable trust for the server certificate. Then run this query. The included CSV should produce 32,065 rows.

~~~sql
SELECT COUNT(*) AS total_rows FROM dbo.TBL_SC_FLEET_HIST_RAW;
~~~

## Phase 1. Index the SOP in Pinecone

Add these settings to `.env`. `LOCAL` uses BGE-M3 on your machine and stores its vectors in Pinecone. To use OpenAI embeddings, set `Embeddings_model=OPENAI` and add `OPENAI_API_KEY` before indexing.

~~~dotenv
PINECONE_API_KEY=
Embeddings_model=LOCAL
Local_Embedding_Model=BAAI/bge-m3
~~~

[ingest_sop_pinecone.py](../scripts/ingest_sop_pinecone.py) reads documents in `data/policy`, splits the text into passages, and embeds and indexes each passage with its source filename. The application uses the same embedding setting when it searches the index.

~~~powershell
.\.venv\Scripts\python.exe scripts/ingest_sop_pinecone.py
~~~

**Check the result.** Look for `SOP index ready`. The selected index is `cold-chain-sop-local` for BGE-M3 or `cold-chain-sop-openai` for OpenAI embeddings.

## Phase 2. Create the fleet view and restrict access

Add the agent's SQL username and a strong password to `.env`. The administrator connection creates the login, and the runtime agent uses the new credentials.

~~~dotenv
SQL_AGENT_USER=cold_chain_agent
SQL_AGENT_PASSWORD=
~~~

Run the fleet phase. It creates the login and applies [setup_security_and_view.sql](../scripts/setup_security_and_view.sql). The view maps legacy names such as `IOT_TEMP_VAL_C` to readable names such as `Current_Temperature_C`. The agent can query the view, while SQL Server denies direct reads and changes to the raw data.

~~~powershell
.\.venv\Scripts\python.exe scripts/setup_database.py fleet
~~~

**Check the result.** Look for `Fleet view ready`. To see the permissions yourself, open a SQL editor connection to `master` as `cold_chain_agent`. Run each query separately. The view should return rows. The raw-table query should return a permission error.

~~~sql
SELECT TOP (5) * FROM cold_chain.VW_ACTIVE_FLEET;
~~~

~~~sql
SELECT TOP (5) * FROM dbo.TBL_SC_FLEET_HIST_RAW;
~~~

## Phase 3. Test the tools and the agent in the terminal

Start with [agent_tools.py](../src/agent_tools.py). It checks the SQL fleet view, current weather from Open-Meteo, and SOP retrieval from Pinecone individually.

~~~powershell
.\.venv\Scripts\python.exe src/agent_tools.py
~~~

**Check the result.** Look for fleet rows, a weather summary, and SOP text with its source filename. With those connections working, add the reasoning model settings to `.env`.

~~~dotenv
Agent_llm=DEEPSEEK
DEEPSEEK_API_KEY=
~~~

For the OpenAI reasoner, use `Agent_llm=OPENAI` and set `OPENAI_API_KEY`. The reasoner writes answers and chooses tools. The embedding setting from Phase 1 controls how SOP passages are found.

Run [orchestrator.py](../src/orchestrator.py) to see how LangGraph connects model decisions, tool calls, and the final response. The terminal demo loads its report instructions from [system_prompt.txt](../src/prompts/system_prompt.txt).

~~~powershell
.\.venv\Scripts\python.exe src/orchestrator.py
~~~

At the `Dispatcher >` prompt, try the following question.

> Use the fleet view to find a historical reading between latitude 33.7 and 33.9 and longitude -118.2 and -118.0. Check the current weather for those coordinates and compare the recorded cargo temperature with the SOP for fresh perishables.

**Check the result.** Look for data retrieval followed by a report citing the SOP. The fleet reading describes the recorded time and the weather describes conditions at query time. Enter `exit` to close the terminal demo.

## Phase 4. Create the audit table

Run the audit phase after the fleet phase. It applies [setup_audit_log.sql](../scripts/setup_audit_log.sql), creates `cold_chain.AgentAuditLog`, and grants the dispatch account permission to insert events. Streamlit uses this table for tool arguments, tool results, and assistant responses.

~~~powershell
.\.venv\Scripts\python.exe scripts/setup_database.py audit
~~~

**Check the result.** Look for `Audit table ready`. On a fresh setup, the table starts empty and receives events when you run a question in Streamlit.

## Phase 5. Launch Streamlit

Run [ui.py](../src/ui.py) and open the local URL printed in the terminal.

~~~powershell
.\.venv\Scripts\python.exe -m streamlit run src/ui.py
~~~

**Check the result.** In **Dispatch Console**, submit the sample question and open **Tool activity** to view the requests and results. Then open **Audit Log** and sign in with your SQL administrator credentials. Confirm that the audit screen displays the events from the question.

On Linux, use `.venv/bin/python` in place of `.venv\Scripts\python.exe` and run from the repository root.

## Upgrade an existing installation

1. Keep the existing raw fleet table. Connect as the administrator and find the schema containing your old audit table.

   ~~~sql
   SELECT SCHEMA_NAME(schema_id) AS audit_schema
   FROM sys.tables
   WHERE name = N'AgentAuditLog';
   ~~~

2. Follow [Phase 1](#phase-1-index-the-sop-in-pinecone) to populate the new Pinecone index with the embedding setting used by your app.
3. Stop the old dispatch app so its audit history is ready to copy. Follow [Phase 2](#phase-2-create-the-fleet-view-and-restrict-access) to create and verify the new fleet view and login.
4. Run the audit phase with the old schema name to copy existing records with their original log IDs and session IDs. If there is no prior audit table, use the regular audit command in Phase 4.

   ~~~powershell
   .\.venv\Scripts\python.exe scripts/setup_database.py audit --source-schema EXISTING_AUDIT_SCHEMA
   ~~~

5. Set `SQL_AGENT_USER=cold_chain_agent` in `.env`, then run the tool checks and launch Streamlit. Confirm the audit screen shows old and new records before retiring the previous SQL or Pinecone resources.
