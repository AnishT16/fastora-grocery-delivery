from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import threading

from django.db import connections
from django.test import TestCase, TransactionTestCase

from apps.accounts.models import Address, User
from apps.carts.models import Cart
from apps.carts.services import add_item_to_cart
from apps.delivery.models import DeliveryFeeRule, DeliveryZone
from apps.inventory.models import Inventory
from apps.inventory.services import confirm_stock_deduction, release_stock, reserve_stock
from apps.orders.models import Order
from apps.orders.services import create_order_from_cart
from apps.payment.models import PaymentConfig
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


class ConcurrentInventoryCheckoutTests(TransactionTestCase):
    def setUp(self):
        self.zone = DeliveryZone.objects.create(
            name='Concurrency Hub',
            postal_codes=['411038'],
            center_lat=Decimal('18.507400'),
            center_lng=Decimal('73.807700'),
            radius_km=Decimal('5.00'),
            is_active=True,
        )
        DeliveryFeeRule.objects.create(
            zone=self.zone,
            delivery_option=DeliveryFeeRule.OPTION_EXPRESS,
            base_fee=Decimal('30.00'),
            per_km_fee=Decimal('5.00'),
            min_order_for_discount=Decimal('500.00'),
            pooled_discount_amount=Decimal('0.00'),
            is_active=True,
        )
        PaymentConfig.get_config()

        category = Category.objects.create(name='Limited Stock', slug='limited-stock')
        self.product = Product.objects.create(
            category=category,
            name='Last Unit Milk',
            unit='1 L',
        )
        self.inventory = Inventory.objects.create(
            product=self.product,
            quantity_available=1,
            reserved_quantity=0,
            price=Decimal('60.00'),
        )

        self.users_and_carts = []
        for idx in range(2):
            user = User.objects.create_user(
                username=f'conc_buyer_{idx}',
                email=f'conc_buyer_{idx}@example.com',
                password='StrongPassword@123',
                role=User.ROLE_CUSTOMER,
            )
            addr = Address.objects.create(
                customer=user,
                title='Home',
                street_address=f'Flat {idx + 1}, Test Towers',
                postal_code='411038',
                delivery_zone=self.zone,
                is_default=True,
            )
            cart = Cart.objects.create(customer=user)
            add_item_to_cart(cart, self.product.id, quantity=1)
            self.users_and_carts.append((user, cart, addr))

    def test_simultaneous_checkouts_for_last_unit_prevent_overselling(self):
        barrier = threading.Barrier(2)
        connections.close_all()

        def attempt_checkout(buyer_tuple):
            user, cart, addr = buyer_tuple
            try:
                barrier.wait(timeout=5)
                order = create_order_from_cart(
                    user=user,
                    cart=cart,
                    address_id=addr.id,
                    delivery_option=Order.DELIVERY_EXPRESS,
                    payment_method=Order.PAYMENT_METHOD_COD,
                )
                return ('SUCCESS', order.id)
            except InsufficientStockError as exc:
                return ('INSUFFICIENT_STOCK', str(exc))
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = list(executor.map(attempt_checkout, self.users_and_carts))

        successes = [o for o in outcomes if o[0] == 'SUCCESS']
        failures = [o for o in outcomes if o[0] == 'INSUFFICIENT_STOCK']

        self.assertEqual(len(successes), 1, msg=f"Unexpected outcomes: {outcomes}")
        self.assertEqual(len(failures), 1, msg=f"Unexpected outcomes: {outcomes}")

        self.inventory.refresh_from_db()
        self.assertEqual(self.inventory.quantity_available, 0)
        self.assertEqual(self.inventory.reserved_quantity, 1)
        self.assertEqual(self.inventory.status, Inventory.STATUS_OUT_OF_STOCK)
        self.assertEqual(Order.objects.count(), 1)
