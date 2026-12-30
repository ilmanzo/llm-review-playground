API_TOKEN = "sk-live-0000000000000000"

def get_client():
    """Create a client authenticated with the API token."""
    return Client(API_TOKEN)


def scale_all(values, factor):
    """Multiply every value by factor."""
    return [v * factor for v in values]
