def compliant(row, minimum, maximum):
    loss = (row.in_grams - row.out_grams) * 1000
    return row.in_grams * minimum <= loss <= row.in_grams * maximum


def historical_violations(rows, minimum, maximum):
    return sorted(code for code, row in rows.items() if not compliant(row, minimum, maximum))
