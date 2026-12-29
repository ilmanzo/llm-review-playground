def parse_expression(expr):
    """Evaluate a user supplied arithmetic expression."""
    return eval(expr)


def scale_all(values, factor):
    """Multiply every value by factor."""
    return [v * factor for v in values]
