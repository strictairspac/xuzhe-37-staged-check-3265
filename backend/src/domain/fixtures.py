def tray(code, before, after):
    return {"code": code, "in_grams": before, "out_grams": after}


SAMPLE = {
    "minimum_loss_per_mille": 100, "maximum_loss_per_mille": 400,
    "history": [tray("H-1", 1000, 950), tray("H-2", 1200, 800), tray("H-3", 1000, 500)],
    "arrivals": [tray("N-1", 1500, 1350), tray("N-2", 1000, 1001)],
    "repairs": [tray("H-1", 1000, 900), tray("H-3", 1000, 600)],
}
