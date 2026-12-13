class Cart:
    def __init__(self):
        self.items = []

    def add(self, price, quantity=1):
        """Add an item. Raise ValueError if price < 0 or quantity < 1."""
        if price < 0 or quantity < 1:
            raise ValueError("invalid item")
        self.items.append((price, quantity))

    def total(self):
        """Return the sum of price * quantity over all items."""
        return sum(p * q for p, q in self.items)
