-- Phase 4: Record dispatch tool activity and responses.
-- Run scripts/setup_database.py audit from PowerShell after the fleet setup.
-- The dispatch database user receives permission to insert audit events.
IF OBJECT_ID(N'cold_chain.AgentAuditLog', N'U') IS NULL
BEGIN
    CREATE TABLE cold_chain.AgentAuditLog (
        LogID INT IDENTITY(1,1) PRIMARY KEY,
        [Timestamp] DATETIME DEFAULT GETDATE(),
        SessionID VARCHAR(50),
        NodeExecuted VARCHAR(50),
        ToolName VARCHAR(100),
        Content NVARCHAR(MAX)
    );
END;
GRANT INSERT ON cold_chain.AgentAuditLog TO cold_chain_agent;
