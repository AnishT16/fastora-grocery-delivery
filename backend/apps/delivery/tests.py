from concurrent.futures import ThreadPoolExecutor
from datetime import time, timedelta
from decimal import Decimal
import threading
from django.db import connections
from django.test import TestCase, TransactionTestCase
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.delivery.models import (
    DeliveryBatch,
    DeliveryFeeRule,
    DeliveryPartner,
    DeliverySlot,
    DeliveryZone,
)
from apps.delivery.services.pricing_service import calculate_delivery_quote
from apps.delivery.services.pooling_service import release_batch, run_batch_matching
from apps.delivery.services.slot_service import reserve_slot_capacity
from apps.delivery.services.zone_service import get_serviceable_zone
from apps.inventory.models import Inventory
from apps.inventory.services import reserve_stock
from apps.orders.models import Order, OrderItem
from apps.payment.models import Payment
from apps.products.models import Category, Product
from common.exceptions import SlotNotAvailableError, ZoneNotServiceableError


class DeliveryPoolingAndFulfillmentTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.customer = User.objects.create_user(
            username='del_cust',
            email='del_cust@example.com',
            password='StrongPassword@123',
            role=User.ROLE_CUSTOMER,
        )
        self.dispatcher = User.objects.create_user(
            username='del_disp',
            email='del_disp@example.com',
            password='StrongPassword@123',
            role=User.ROLE_DISPATCHER,
        )
        self.rider_user = User.objects.create_user(
            username='del_rider',
            email='del_rider@example.com',
            password='StrongPassword@123',
            role=User.ROLE_DELIVERY_PARTNER,
        )
        self.partner = DeliveryPartner.objects.create(
            user=self.rider_user,
            availability_status=DeliveryPartner.STATUS_AVAILABLE,
        )
        self.zone = DeliveryZone.objects.create(
            name='Kothrud Hub',
            postal_codes=['411038'],
            center_lat='18.507400',
            center_lng='73.807700',
            radius_km='5.00',
            is_active=True,
        )
        DeliveryFeeRule.objects.create(
            zone=self.zone,
            delivery_option=DeliveryFeeRule.OPTION_SCHEDULED_POOLED,
            base_fee=Decimal('25.00'),
            per_km_fee=Decimal('5.00'),
            min_order_for_discount=Decimal('349.00'),
            pooled_discount_amount=Decimal('20.00'),
        )
        DeliveryFeeRule.objects.create(
            zone=self.zone,
            delivery_option=DeliveryFeeRule.OPTION_EXPRESS,
            base_fee=Decimal('35.00'),
            per_km_fee=Decimal('5.00'),
            min_order_for_discount=Decimal('499.00'),
            pooled_discount_amount=Decimal('0.00'),
        )
        self.slot = DeliverySlot.objects.create(
            zone=self.zone,
            date=timezone.localdate() + timedelta(days=1),
            start_time=time(11, 0),
            end_time=time(12, 0),
            max_capacity=10,
            current_bookings=1,
            cutoff_time=timezone.now() + timedelta(hours=12),
        )
        category = Category.objects.create(name='Staples', slug='staples')
        self.product = Product.objects.create(category=category, name='Atta', unit='5 Kg')
        self.inventory = Inventory.objects.create(
            product=self.product,
            quantity_available=10,
            price=Decimal('250.00'),
        )

    def test_zone_lookup_and_pricing_quote(self):
        self.assertEqual(get_serviceable_zone('411038'), self.zone)
        with self.assertRaises(ZoneNotServiceableError):
            get_serviceable_zone('999999')

        q_exp = calculate_delivery_quote({'postal_code': '411038'}, 150, 'EXPRESS')
        q_pool = calculate_delivery_quote({'postal_code': '411038'}, 150, 'SCHEDULED_POOLED')
        self.assertLess(q_pool['final_fee'], q_exp['final_fee'])

    def test_pooled_delivery_deducts_stock_and_failed_releases_stock(self):
        reserve_stock(self.product.id, 3)
        order_ok = Order.objects.create(
            customer=self.customer,
            subtotal=Decimal('250.00'),
            delivery_fee=Decimal('10.00'),
            total=Decimal('260.00'),
            delivery_option=Order.DELIVERY_SCHEDULED_POOLED,
            payment_method=Order.PAYMENT_METHOD_COD,
            delivery_zone=self.zone,
            delivery_slot=self.slot,
            address_snapshot={'postal_code': '411038', 'latitude': 18.5085, 'longitude': 73.8110},
            status=Order.STATUS_CONFIRMED,
        )
        OrderItem.objects.create(
            order=order_ok,
            product=self.product,
            product_name_snapshot=self.product.name,
            quantity=1,
            unit_price_snapshot=Decimal('250.00'),
            total_price=Decimal('250.00'),
        )
        Payment.objects.create(
            order=order_ok,
            payment_method=Payment.METHOD_COD,
            amount=order_ok.total,
            status=Payment.STATUS_COD_PENDING,
        )

        order_fail = Order.objects.create(
            customer=self.customer,
            subtotal=Decimal('500.00'),
            delivery_fee=Decimal('0.00'),
            total=Decimal('500.00'),
            delivery_option=Order.DELIVERY_SCHEDULED_POOLED,
            payment_method=Order.PAYMENT_METHOD_COD,
            delivery_zone=self.zone,
            delivery_slot=self.slot,
            address_snapshot={'postal_code': '411038', 'latitude': 18.5100, 'longitude': 73.8150},
            status=Order.STATUS_CONFIRMED,
        )
        OrderItem.objects.create(
            order=order_fail,
            product=self.product,
            product_name_snapshot=self.product.name,
            quantity=2,
            unit_price_snapshot=Decimal('250.00'),
            total_price=Decimal('500.00'),
        )
        Payment.objects.create(
            order=order_fail,
            payment_method=Payment.METHOD_COD,
            amount=order_fail.total,
            status=Payment.STATUS_COD_PENDING,
        )

        batches = run_batch_matching(zone_id=self.zone.id, slot_id=self.slot.id)
        self.assertEqual(len(batches), 1)
        batch = release_batch(batches[0].id, self.rider_user.id)

        self.partner.refresh_from_db()
        self.assertEqual(self.partner.availability_status, DeliveryPartner.STATUS_BUSY)

        self.client.force_authenticate(user=self.rider_user)
        res_del = self.client.patch(
            f'/api/delivery/orders/{order_ok.id}/status/',
            {'status': 'DELIVERED'},
            format='json',
        )
        self.assertEqual(res_del.status_code, status.HTTP_200_OK)

        res_fail = self.client.patch(
            f'/api/delivery/orders/{order_fail.id}/status/',
            {'status': 'FAILED', 'notes': 'Customer unreachable'},
            format='json',
        )
        self.assertEqual(res_fail.status_code, status.HTTP_200_OK)

        batch.refresh_from_db()
        self.partner.refresh_from_db()
        self.inventory.refresh_from_db()
        self.slot.refresh_from_db()
        order_fail.refresh_from_db()

        self.assertEqual(batch.status, DeliveryBatch.STATUS_COMPLETED)
        self.assertEqual(self.partner.availability_status, DeliveryPartner.STATUS_AVAILABLE)
        self.assertEqual(self.inventory.quantity_available, 9)
        self.assertEqual(self.inventory.reserved_quantity, 0)
        self.assertEqual(self.slot.current_bookings, 0)
        self.assertEqual(order_fail.status, Order.STATUS_CANCELLED)

    def test_express_order_dispatch_and_rider_completion(self):
        reserve_stock(self.product.id, 1)
        express_order = Order.objects.create(
            customer=self.customer,
            subtotal=Decimal('250.00'),
            delivery_fee=Decimal('35.00'),
            total=Decimal('285.00'),
            delivery_option=Order.DELIVERY_EXPRESS,
            payment_method=Order.PAYMENT_METHOD_COD,
            delivery_zone=self.zone,
            address_snapshot={'postal_code': '411038'},
            status=Order.STATUS_CONFIRMED,
        )
        OrderItem.objects.create(
            order=express_order,
            product=self.product,
            product_name_snapshot=self.product.name,
            quantity=1,
            unit_price_snapshot=Decimal('250.00'),
            total_price=Decimal('250.00'),
        )
        Payment.objects.create(
            order=express_order,
            payment_method=Payment.METHOD_COD,
            amount=express_order.total,
            status=Payment.STATUS_COD_PENDING,
        )

        self.client.force_authenticate(user=self.dispatcher)
        res_dispatch = self.client.post(
            f'/api/admin/express-orders/{express_order.id}/dispatch/',
            {'delivery_partner_id': self.rider_user.id},
            format='json',
        )
        self.assertEqual(res_dispatch.status_code, status.HTTP_200_OK)

        self.partner.refresh_from_db()
        self.assertEqual(self.partner.availability_status, DeliveryPartner.STATUS_BUSY)

        self.client.force_authenticate(user=self.rider_user)
        res_pick = self.client.patch(
            f'/api/delivery/orders/{express_order.id}/status/',
            {'status': 'PICKED_UP'},
            format='json',
        )
        self.assertEqual(res_pick.status_code, status.HTTP_200_OK)
        self.assertEqual(res_pick.data['order_status'], Order.STATUS_DISPATCHED)

        res_done = self.client.patch(
            f'/api/delivery/orders/{express_order.id}/status/',
            {'status': 'DELIVERED'},
            format='json',
        )
        self.assertEqual(res_done.status_code, status.HTTP_200_OK)

        self.partner.refresh_from_db()
        self.inventory.refresh_from_db()
        self.assertEqual(self.partner.availability_status, DeliveryPartner.STATUS_AVAILABLE)
        self.assertEqual(self.inventory.reserved_quantity, 0)
        self.assertEqual(self.inventory.quantity_available, 9)


class ConcurrentSlotReservationTests(TransactionTestCase):
    def setUp(self):
        self.zone = DeliveryZone.objects.create(
            name='Slot Concurrency Hub',
            postal_codes=['411038'],
            is_active=True,
        )
        self.slot = DeliverySlot.objects.create(
            zone=self.zone,
            date=timezone.localdate() + timedelta(days=1),
            start_time=time(16, 0),
            end_time=time(17, 0),
            max_capacity=2,
            current_bookings=1,
            cutoff_time=timezone.now() + timedelta(hours=12),
        )

    def test_simultaneous_reservations_for_last_slot_prevent_overbooking(self):
        barrier = threading.Barrier(2)
        connections.close_all()

        def attempt_reserve(_idx):
            try:
                barrier.wait(timeout=5)
                reserved = reserve_slot_capacity(self.slot.id)
                return ('BOOKED', reserved.current_bookings)
            except SlotNotAvailableError as exc:
                return ('REJECTED', str(exc))
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = list(executor.map(attempt_reserve, [1, 2]))

        booked = [o for o in outcomes if o[0] == 'BOOKED']
        rejected = [o for o in outcomes if o[0] == 'REJECTED']

        self.assertEqual(len(booked), 1, msg=f"Unexpected outcomes: {outcomes}")
        self.assertEqual(len(rejected), 1, msg=f"Unexpected outcomes: {outcomes}")

        self.slot.refresh_from_db()
        self.assertEqual(self.slot.current_bookings, 2)
        self.assertEqual(self.slot.status, DeliverySlot.STATUS_FULL)
