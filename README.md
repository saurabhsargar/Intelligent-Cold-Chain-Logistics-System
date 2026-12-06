# Intelligent Cold Chain Logistics System

Cold Chain Dispatch Console helps dispatchers investigate temperature anomalies, route disruptions, and escalation rules with a single natural-language question. The console shows the SQL query, weather result, and policy passages behind each answer so dispatchers can check the evidence.

## How it works

| Source | What it provides |
| --- | --- |
| SQL Server | GPS coordinates, temperature, and risk indicators imported from the fleet CSV |
| Open-Meteo | Current weather at a requested location |
| Pinecone | Relevant passages from the cold-chain standard operating procedure |

## Build and run in order

0. [Import the fleet CSV](docs/instructions.md#phase-0-import-the-fleet-csv-into-sql-server) into a historical SQL Server table.
1. [Index the SOP in Pinecone](docs/instructions.md#phase-1-index-the-sop-in-pinecone) so the agent can retrieve policy passages.
2. [Create and secure the fleet view](docs/instructions.md#phase-2-create-the-fleet-view-and-restrict-access) for the dispatch account.
3. [Test the tools and agent](docs/instructions.md#phase-3-test-the-tools-and-the-agent-in-the-terminal) in the terminal before opening the web app.
4. [Create the audit table](docs/instructions.md#phase-4-create-the-audit-table) to record activity from the dispatch console.
5. [Launch Streamlit](docs/instructions.md#phase-5-launch-streamlit) and follow a question from the tool calls to the audit record.

## Try a dispatch question

> Find a historical fleet reading near latitude 33.8 and longitude -118.1. Compare its cargo temperature with the SOP for fresh perishables and check whether its risk rating and delay probability meet the Tier 2 escalation rule.

The fleet records are historical. The weather tool returns conditions at query time and derives a demo corridor score from wind speed. The console provides advisory findings for the dispatcher to act on.

See the [upgrade steps](docs/instructions.md#upgrade-an-existing-installation) if you already have fleet data and audit history.

The fleet dataset comes from the [Logistics and Supply Chain Dataset on Kaggle](https://www.kaggle.com/datasets/datasetengineer/logistics-and-supply-chain-dataset).
