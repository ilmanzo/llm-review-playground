def average(values):
    """Return the arithmetic mean of values."""
    return sum(values) / len(values)


def scale_all(values, factor):
    """Multiply every value by factor."""
    return [v * factor for v in values]
