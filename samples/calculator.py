def add(a, b):
    """Return the sum of a and b."""
    return a + b

def divide(a, b):
    """Return a / b. Raise ValueError if b is zero."""
    if b == 0:
        raise ValueError("cannot divide by zero")
    return a / b
