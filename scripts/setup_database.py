import argparse
import os
import re
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL

SCRIPT_DIR = Path(__file__).resolve().parent
AUDIT_COLUMNS = "LogID, [Timestamp], SessionID, NodeExecuted, ToolName, Content"


def database_engine(user: str, password: str):
    return create_engine(
        URL.create(
            "mssql+pyodbc",
            username=user,
            password=password,
            host=os.getenv("SQL_SERVER_HOST", "localhost"),
            port=int(os.getenv("SQL_SERVER_PORT", "1433")),
            database="master",
            query={
                "driver": "ODBC Driver 18 for SQL Server",
                "Encrypt": "no",
                "TrustServerCertificate": "yes",
            },
        ),
        hide_parameters=True,
    )


def create_dispatch_login(connection, password: str):
    if not password or len(password.encode("utf-16-le")) > 256:
        raise ValueError("SQL_AGENT_PASSWORD must be between 1 and 128 characters")

    connection.execute(
        text("""
            IF SUSER_ID(N'cold_chain_agent') IS NULL
            BEGIN
                DECLARE @password nvarchar(258) = QUOTENAME(:password, NCHAR(39));
                DECLARE @statement nvarchar(max) =
                    N'CREATE LOGIN cold_chain_agent WITH PASSWORD = ' + @password;
                EXEC sp_executesql @statement;
            END;
        """),
        {"password": password},
    )


def migrate_audit_history(connection, source_schema: str):
    if source_schema.casefold() == "cold_chain":
        raise ValueError("Choose the audit schema from the existing installation")

    quoted_schema = connection.dialect.identifier_preparer.quote_identifier(source_schema)
    source_table = f"{quoted_schema}.AgentAuditLog"
    source_columns = ", ".join(f"source.{column}" for column in AUDIT_COLUMNS.split(", "))
    target_columns = ", ".join(f"target.{column}" for column in AUDIT_COLUMNS.split(", "))
    # Matching IDs must represent the same record before a rerun can skip them.
    connection.execute(text(f"""
        IF EXISTS (
            SELECT 1
            FROM {source_table} AS source WITH (HOLDLOCK)
            INNER JOIN cold_chain.AgentAuditLog AS target WITH (UPDLOCK, HOLDLOCK)
                ON target.LogID = source.LogID
            WHERE EXISTS (SELECT {source_columns} EXCEPT SELECT {target_columns})
        )
        BEGIN
            THROW 50000, 'Audit history contains conflicting log IDs.', 1;
        END;

        BEGIN TRY
            SET IDENTITY_INSERT cold_chain.AgentAuditLog ON;
            INSERT INTO cold_chain.AgentAuditLog ({AUDIT_COLUMNS})
            SELECT {source_columns}
            FROM {source_table} AS source WITH (HOLDLOCK)
            WHERE NOT EXISTS (
                SELECT 1 FROM cold_chain.AgentAuditLog AS target WITH (UPDLOCK, HOLDLOCK)
                WHERE target.LogID = source.LogID
            );
            SET IDENTITY_INSERT cold_chain.AgentAuditLog OFF;
        END TRY
        BEGIN CATCH
            SET IDENTITY_INSERT cold_chain.AgentAuditLog OFF;
            THROW;
        END CATCH;
    """))


def run_sql_script(connection, script_name: str):
    sql = (SCRIPT_DIR / script_name).read_text(encoding="utf-8")
    for batch in re.split(r"^GO\s*$", sql, flags=re.MULTILINE | re.IGNORECASE):
        if batch.strip():
            connection.exec_driver_sql(batch)


def setup_fleet(engine, agent_engine, agent_password: str):
    with engine.begin() as connection:
        create_dispatch_login(connection, agent_password)
        run_sql_script(connection, "setup_security_and_view.sql")

    with agent_engine.connect() as connection:
        connection.exec_driver_sql("SELECT TOP (1) * FROM cold_chain.VW_ACTIVE_FLEET")
        can_read_raw = connection.exec_driver_sql(
            "SELECT HAS_PERMS_BY_NAME(N'dbo.TBL_SC_FLEET_HIST_RAW', N'OBJECT', N'SELECT')"
        ).scalar_one()
        if can_read_raw == 1:
            raise RuntimeError("The dispatch account must use the fleet view for reads")

    print("Fleet view ready. The dispatch account can read the view and is denied raw table access.")


def setup_audit(engine, agent_engine, source_schema: str | None):
    with engine.begin() as connection:
        if connection.exec_driver_sql("SELECT USER_ID(N'cold_chain_agent')").scalar_one() is None:
            raise RuntimeError("Run the fleet setup before setting up the audit log.")
        run_sql_script(connection, "setup_audit_log.sql")
        if source_schema:
            migrate_audit_history(connection, source_schema)

    with agent_engine.connect() as connection:
        can_insert = connection.exec_driver_sql(
            "SELECT HAS_PERMS_BY_NAME(N'cold_chain.AgentAuditLog', N'OBJECT', N'INSERT')"
        ).scalar_one()
        if can_insert != 1:
            raise RuntimeError("The dispatch account needs INSERT access to the audit table")

    print("Audit table ready. The dispatch account can insert audit events.")


def main():
    parser = argparse.ArgumentParser(description="Set up one Cold Chain Dispatch database phase")
    parser.add_argument("stage", choices=("fleet", "audit"),
                        help="Create the fleet view and account, or create the audit table")
    parser.add_argument("--source-schema", help="Existing audit schema to copy during the audit phase")
    args = parser.parse_args()
    if args.source_schema and args.stage != "audit":
        parser.error("--source-schema requires the audit stage")

    load_dotenv(SCRIPT_DIR.parent / ".env")
    agent_password = os.environ["SQL_AGENT_PASSWORD"]
    engine = database_engine(os.environ["SQL_ADMIN_USER"], os.environ["SQL_ADMIN_PASSWORD"])
    agent_engine = database_engine("cold_chain_agent", agent_password)

    if args.stage == "fleet":
        setup_fleet(engine, agent_engine, agent_password)
    else:
        setup_audit(engine, agent_engine, args.source_schema)


if __name__ == "__main__":
    main()
