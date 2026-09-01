def calculate_total(item_price, tax_rate):
    # BUG: Subtracting tax instead of adding
    tax = item_price * tax_rate
    total_price = item_price + tax
    return total_price