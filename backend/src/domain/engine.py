from sqlalchemy import Engine

from .handoff import report
from .inputs import Payload
from .rule import compliant, historical_violations
from .staging import INSERT, REPAIR, begin_staged, checkpoint, probe


def compute(payload: Payload, db: Engine):
    limits = payload.minimum_loss_per_mille, payload.maximum_loss_per_mille
    catalog = {row.code: row for row in payload.history}
    observed = {"arrivals": {}, "repairs": {}}
    with db.begin() as conn:
        begin_staged(conn, payload.history, *limits)
        before = checkpoint(conn) | {"historical_errors": historical_violations(catalog, *limits)}
        assert before["validated"] == (not before["historical_errors"])
        for group, statements in ((payload.arrivals, (INSERT, "arrivals")), (payload.repairs, (REPAIR, "repairs"))):
            statement, stage = statements
            for row in group:
                ok = probe(conn, statement, row)
                assert ok == compliant(row, *limits)
                observed[stage][row.code] = "accepted" if ok else "check_violation"
                if ok:
                    catalog[row.code] = row
        after = checkpoint(conn) | {"historical_errors": historical_violations(catalog, *limits)}
        assert after["validated"] == (not after["historical_errors"])
        stored = conn.exec_driver_sql("SELECT code,in_grams,out_grams FROM drying_tray").all()
        assert set(map(tuple, stored)) == {(row.code, row.in_grams, row.out_grams) for row in catalog.values()}
    return report(limits, before, after, **observed)
