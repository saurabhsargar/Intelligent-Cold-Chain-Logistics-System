-- Phase 2: Expose readable telemetry through a restricted fleet view.
-- Run scripts/setup_database.py fleet from PowerShell after importing the CSV.
-- The Python command creates the server login before applying this file.
IF SCHEMA_ID(N'cold_chain') IS NULL
    EXEC(N'CREATE SCHEMA cold_chain AUTHORIZATION dbo');
GO

CREATE OR ALTER VIEW cold_chain.VW_ACTIVE_FLEET AS
SELECT
    TS_UTC AS [Timestamp],
    V_LAT AS Latitude,
    V_LON AS Longitude,
    CAST(IOT_TEMP_VAL_C AS FLOAT) AS Current_Temperature_C,
    CGO_COND_CD AS Cargo_Condition_Code,
    RISK_CLS_TXT AS Risk_Classification,
    DELAY_PROB_DEC AS Delay_Probability,
    PRT_CNG_LVL AS Port_Congestion_Level,
    RT_RSK_IDX AS Route_Risk_Index
FROM dbo.TBL_SC_FLEET_HIST_RAW;
GO

IF USER_ID(N'cold_chain_agent') IS NULL
    CREATE USER cold_chain_agent FOR LOGIN cold_chain_agent;

GRANT SELECT ON cold_chain.VW_ACTIVE_FLEET TO cold_chain_agent;
DENY SELECT ON dbo.TBL_SC_FLEET_HIST_RAW TO cold_chain_agent;
DENY INSERT, UPDATE, DELETE, ALTER ON SCHEMA::dbo TO cold_chain_agent;
