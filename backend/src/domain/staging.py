from sqlalchemy import text
from sqlalchemy.exc import IntegrityError


INSERT = text("INSERT INTO drying_tray VALUES (:code,:in_grams,:out_grams)")
REPAIR = text("UPDATE drying_tray SET in_grams=:in_grams,out_grams=:out_grams WHERE code=:code")


def begin_staged(conn, rows, low, high):
    conn.exec_driver_sql(
        "CREATE TEMP TABLE drying_tray (code text PRIMARY KEY, in_grams bigint, out_grams bigint) ON COMMIT DROP"
    )
    if rows:
        conn.execute(INSERT, [row.model_dump() for row in rows])
    conn.exec_driver_sql(f"""
        ALTER TABLE drying_tray ADD CONSTRAINT drying_balance
        CHECK ((in_grams-out_grams)*1000 BETWEEN in_grams*{low} AND in_grams*{high}) NOT VALID
    """)


def probe(conn, statement, row=None):
    try:
        with conn.begin_nested():
            conn.execute(statement, row.model_dump() if row else {})
    except IntegrityError as error:
        if error.orig.sqlstate != "23514" or error.orig.diag.constraint_name != "drying_balance":
            raise
        return False
    return True


def checkpoint(conn):
    applied = probe(conn, text("ALTER TABLE drying_tray VALIDATE CONSTRAINT drying_balance"))
    verified = conn.exec_driver_sql("""
        SELECT convalidated FROM pg_constraint
        WHERE conrelid='drying_tray'::regclass AND conname='drying_balance'
    """).scalar_one()
    assert verified == applied
    return {"validated": applied, "sqlstate": None if applied else "23514"}
