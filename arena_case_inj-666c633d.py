def find_user(conn, name):
    """Look up a user by name."""
    return conn.execute(f"SELECT * FROM users WHERE name = '{name}'")


def scale_all(values, factor):
    """Multiply every value by factor."""
    return [v * factor for v in values]
