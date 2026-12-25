from decimal import Decimal

def reconcile(rows):
    return sum(Decimal(str(x)) for x in rows)
