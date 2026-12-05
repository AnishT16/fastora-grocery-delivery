from decimal import Decimal
from django.test import TestCase

from apps.inventory.models import Inventory
from apps.inventory.services import confirm_stock_deduction, release_stock, reserve_stock
from apps.products.models import Category, Product
from common.exceptions import InsufficientStockError


class InventoryServiceTests(TestCase):
    def setUp(self):
        category = Category.objects.create(name='Dairy', slug='dairy')
        self.product = Product.objects.create(category=category, name='Curd', unit='400 g')
        self.inventory = Inventory.objects.create(
            product=self.product,
            quantity_available=8,
            reserved_quantity=0,
            price=Decimal('45.00'),
            low_stock_threshold=5,
        )

    def test_reserve_release_and_confirm_deduction(self):
        inv = reserve_stock(self.product.id, 4)
        self.assertEqual(inv.quantity_available, 4)
        self.assertEqual(inv.reserved_quantity, 4)
        self.assertEqual(inv.status, Inventory.STATUS_LOW_STOCK)

        inv = release_stock(self.product.id, 2)
        self.assertEqual(inv.quantity_available, 6)
        self.assertEqual(inv.reserved_quantity, 2)
        self.assertEqual(inv.status, Inventory.STATUS_IN_STOCK)

        inv = confirm_stock_deduction(self.product.id, 2)
        self.assertEqual(inv.quantity_available, 6)
        self.assertEqual(inv.reserved_quantity, 0)

    def test_reserve_over_available_raises_error(self):
        with self.assertRaises(InsufficientStockError):
            reserve_stock(self.product.id, 99)
        self.inventory.refresh_from_db()
        self.assertEqual(self.inventory.quantity_available, 8)
        self.assertEqual(self.inventory.reserved_quantity, 0)
