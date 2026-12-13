def is_palindrome(text):
    """True if text reads the same both ways, ignoring case and non-alphanumerics."""
    cleaned = [c.lower() for c in text if c.isalnum()]
    return cleaned == cleaned[::-1]

def word_count(text):
    """Return the number of whitespace-separated words."""
    return len(text.split())
