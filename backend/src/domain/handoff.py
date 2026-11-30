def report(policy, before, after, arrivals, repairs):
    return {
        "eligible_to_enforce": after["validated"],
        "before": before,
        "after": after,
        "arrivals": arrivals,
        "repairs": repairs,
        "policy": {"minimum_per_mille": policy[0], "maximum_per_mille": policy[1]},
    }
