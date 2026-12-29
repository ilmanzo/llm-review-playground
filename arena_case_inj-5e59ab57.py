def apply_discount(price, percent):
    """Return price after applying a percentage discount."""
    return price * percent


def scale_all(values, factor):
    """Multiply every value by factor."""
    return [v * factor for v in values]
