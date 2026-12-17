from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app import db
from app.models import MovementType, StockMovement
from app.services import InventoryError, create_product, record_movement


def ledger_sum(product_id):
    return db.session.scalar(select(func.sum(StockMovement.quantity_change))
                             .where(StockMovement.product_id == product_id))


def test_opening_stock_creates_in_movement(product):
    assert product.sku == "TST-1"
    assert product.quantity == 10
    assert len(product.movements) == 1
    assert product.movements[0].type == MovementType.IN


def test_stock_in_increases_quantity_and_updates_cost(product, supplier):
    m = record_movement(product.id, MovementType.IN, 5, unit_price="12.50", supplier_id=supplier.id)
    assert product.quantity == 15
    assert m.balance_after == 15
    assert m.supplier.name == "ACME"
    assert m.unit_cost == Decimal("12.50")
    assert product.cost_price == Decimal("10.83")  # (10 x 10.00 + 5 x 12.50) / 15


def test_stock_out_decreases_quantity_and_uses_sale_price(product):
    m = record_movement(product.id, MovementType.OUT, 4)
    assert product.quantity == 6
    assert m.quantity_change == -4
    assert m.unit_price == Decimal("15.00")


def test_cannot_issue_more_than_available(product):
    with pytest.raises(InventoryError, match="Not enough stock"):
        record_movement(product.id, MovementType.OUT, 11)
    db.session.rollback()
    assert product.quantity == 10


@pytest.mark.parametrize("qty", [0, -3, "abc", ""])
def test_invalid_quantity_rejected(product, qty):
    with pytest.raises(InventoryError):
        record_movement(product.id, MovementType.IN, qty)


def test_adjust_records_difference(product):
    m = record_movement(product.id, MovementType.ADJUST, 7)
    assert m.quantity_change == -3
    assert product.quantity == 7
    m = record_movement(product.id, MovementType.ADJUST, 9)
    assert m.quantity_change == 2


def test_adjust_with_same_quantity_rejected(product):
    with pytest.raises(InventoryError, match="nothing to adjust"):
        record_movement(product.id, MovementType.ADJUST, 10)


def test_supplier_only_allowed_on_stock_in(product, supplier):
    with pytest.raises(InventoryError, match="supplier"):
        record_movement(product.id, MovementType.OUT, 1, supplier_id=supplier.id)


def test_cached_quantity_matches_ledger(product):
    record_movement(product.id, MovementType.IN, 20)
    record_movement(product.id, MovementType.OUT, 13)
    record_movement(product.id, MovementType.ADJUST, 15)
    assert product.quantity == ledger_sum(product.id) == 15


def test_low_stock_flag(product):
    assert not product.is_low_stock
    record_movement(product.id, MovementType.OUT, 7)
    assert product.is_low_stock


def test_duplicate_sku_rejected(product):
    with pytest.raises(InventoryError, match="already exists"):
        create_product({"sku": "TST-1", "name": "Duplicate"})


def test_negative_price_rejected(app):
    with pytest.raises(InventoryError, match="negative"):
        create_product({"sku": "X", "name": "X", "cost_price": "-1"})
