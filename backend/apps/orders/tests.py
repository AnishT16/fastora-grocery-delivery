from datetime import time, timedelta
from decimal import Decimal
from django.test import TestCase
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from apps.accounts.models import Address, User
from apps.carts.models import Cart
from apps.carts.services import add_item_to_cart
from apps.delivery.models import (
    DeliveryBatch,
    DeliveryEvent,
    DeliveryFeeRule,
    DeliveryPartner,
    DeliverySlot,
    DeliveryZone,
    PooledOrder,
)
from apps.delivery.services.pooling_service import release_batch, run_batch_matching
from apps.inventory.models import Inventory
from apps.inventory.services import reserve_stock
from apps.orders.models import Order, OrderItem
from apps.payment.models import Payment
from apps.products.models import Category, Product


class OrderCheckoutAndCancellationTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.customer = User.objects.create_user(
            username='order_cust',
            email='order_cust@example.com',
            password='StrongPassword@123',
            role=User.ROLE_CUSTOMER,
        )
        self.client.force_authenticate(user=self.customer)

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
            min_order_for_discount=Decimal('499.00'),
            pooled_discount_amount=Decimal('20.00'),
        )
        self.slot = DeliverySlot.objects.create(
            zone=self.zone,
            date=timezone.localdate() + timedelta(days=1),
            start_time=time(10, 0),
            end_time=time(11, 0),
            max_capacity=10,
            cutoff_time=timezone.now() + timedelta(hours=12),
        )
        self.address = Address.objects.create(
            customer=self.customer,
            title='Home',
            street_address='Flat 402, Green Valley',
            postal_code='411038',
            delivery_zone=self.zone,
            is_default=True,
        )

        category = Category.objects.create(name='Groceries', slug='groceries')
        self.product = Product.objects.create(category=category, name='Basmati Rice', unit='1 Kg')
        self.inventory = Inventory.objects.create(
            product=self.product,
            quantity_available=10,
            price=Decimal('120.00'),
        )

        self.cart = Cart.objects.create(customer=self.customer)
        add_item_to_cart(self.cart, self.product.id, quantity=2)

    def test_scheduled_pooled_requires_slot_id(self):
        res = self.client.post('/api/orders/', {
            'address_id': self.address.id,
            'delivery_option': 'SCHEDULED_POOLED',
            'payment_method': 'COD',
        }, format='json')
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)

    def test_checkout_and_cancel_restores_stock_slot_and_payment(self):
        res = self.client.post('/api/orders/', {
            'address_id': self.address.id,
            'delivery_option': 'SCHEDULED_POOLED',
            'payment_method': 'COD',
            'slot_id': self.slot.id,
        }, format='json')
        self.assertEqual(res.status_code, status.HTTP_201_CREATED)
        order_id = res.data['id']

        self.inventory.refresh_from_db()
        self.slot.refresh_from_db()
        self.assertEqual(self.inventory.quantity_available, 8)
        self.assertEqual(self.inventory.reserved_quantity, 2)
        self.assertEqual(self.slot.current_bookings, 1)
        self.assertEqual(self.cart.items.count(), 0)

        res_cancel = self.client.post(f'/api/orders/{order_id}/cancel/', {
            'reason': 'Changed mind'
        }, format='json')
        self.assertEqual(res_cancel.status_code, status.HTTP_200_OK)

        self.inventory.refresh_from_db()
        self.slot.refresh_from_db()
        order = Order.objects.get(id=order_id)
        self.assertEqual(order.status, Order.STATUS_CANCELLED)
        self.assertEqual(self.inventory.quantity_available, 10)
        self.assertEqual(self.inventory.reserved_quantity, 0)
        self.assertEqual(self.slot.current_bookings, 0)
        self.assertEqual(order.payment.status, Payment.STATUS_FAILED)
        self.assertTrue(DeliveryEvent.objects.filter(order=order, status=Order.STATUS_CANCELLED).exists())

    def _create_order_with_stock_and_slot(self, status_val=Order.STATUS_CONFIRMED, payment_method=Order.PAYMENT_METHOD_COD,
                                          payment_status=Payment.STATUS_COD_PENDING, delivery_option=Order.DELIVERY_SCHEDULED_POOLED,
                                          slot=None, quantity=1, lat=18.5080, lng=73.8080):
        reserve_stock(self.product.id, quantity)
        if slot:
            slot.current_bookings += 1
            slot.save()
        order = Order.objects.create(
            customer=self.customer,
            subtotal=Decimal('120.00') * quantity,
            delivery_fee=Decimal('10.00'),
            total=(Decimal('120.00') * quantity) + Decimal('10.00'),
            delivery_option=delivery_option,
            payment_method=payment_method,
            delivery_zone=self.zone,
            delivery_slot=slot,
            address_snapshot={'postal_code': '411038', 'latitude': lat, 'longitude': lng},
            status=status_val,
        )
        OrderItem.objects.create(
            order=order,
            product=self.product,
            product_name_snapshot=self.product.name,
            unit_snapshot=self.product.unit,
            quantity=quantity,
            unit_price_snapshot=Decimal('120.00'),
            total_price=Decimal('120.00') * quantity,
        )
        Payment.objects.create(
            order=order,
            payment_method=payment_method,
            amount=order.total,
            status=payment_status,
            transaction_reference=f'TXN_{order.id}_{status_val}',
        )
        return order

    def test_cancel_all_pre_dispatch_statuses_allowed(self):
        cancellable_statuses = [
            Order.STATUS_PENDING_PAYMENT,
            Order.STATUS_CONFIRMED,
            Order.STATUS_PREPARING,
            Order.STATUS_READY_FOR_POOLING,
        ]
        for st in cancellable_statuses:
            order = self._create_order_with_stock_and_slot(
                status_val=st,
                delivery_option=Order.DELIVERY_EXPRESS,
                quantity=1,
            )
            res = self.client.post(f'/api/orders/{order.id}/cancel/', {'reason': f'Cancel in {st}'}, format='json')
            self.assertEqual(res.status_code, status.HTTP_200_OK, msg=f"Failed for status {st}: {res.data}")
            order.refresh_from_db()
            self.assertEqual(order.status, Order.STATUS_CANCELLED)
            self.assertFalse(order.is_cancellable)

        self.inventory.refresh_from_db()
        self.assertEqual(self.inventory.quantity_available, 10)
        self.assertEqual(self.inventory.reserved_quantity, 0)

    def test_cancel_online_paid_order_marks_refund_pending(self):
        order = self._create_order_with_stock_and_slot(
            status_val=Order.STATUS_CONFIRMED,
            payment_method=Order.PAYMENT_METHOD_ONLINE,
            payment_status=Payment.STATUS_SUCCESS,
            slot=self.slot,
            quantity=2,
        )

        res = self.client.post(f'/api/orders/{order.id}/cancel/', {'reason': 'Found cheaper elsewhere'}, format='json')
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertEqual(res.data['order']['status'], Order.STATUS_CANCELLED)
        self.assertEqual(res.data['order']['payment_details']['status'], Payment.STATUS_REFUND_PENDING)

        order.refresh_from_db()
        self.assertEqual(order.payment.status, Payment.STATUS_REFUND_PENDING)
        self.inventory.refresh_from_db()
        self.slot.refresh_from_db()
        self.assertEqual(self.inventory.quantity_available, 10)
        self.assertEqual(self.inventory.reserved_quantity, 0)
        self.assertEqual(self.slot.current_bookings, 0)

        # Staff/dispatcher can later process the refund via /api/payment/refund/
        dispatcher = User.objects.create_user(
            username='refund_disp',
            email='refund_disp@example.com',
            password='StrongPassword@123',
            role=User.ROLE_DISPATCHER,
        )
        self.client.force_authenticate(user=dispatcher)
        res_refund = self.client.post('/api/payment/refund/', {'order_id': order.id, 'reason': 'Processed'}, format='json')
        self.assertEqual(res_refund.status_code, status.HTTP_200_OK)
        order.payment.refresh_from_db()
        self.assertEqual(order.payment.status, Payment.STATUS_REFUNDED)

    def test_cancel_reopens_full_slot_before_cutoff(self):
        full_slot = DeliverySlot.objects.create(
            zone=self.zone,
            date=timezone.localdate() + timedelta(days=1),
            start_time=time(14, 0),
            end_time=time(15, 0),
            max_capacity=1,
            current_bookings=0,
            cutoff_time=timezone.now() + timedelta(hours=12),
        )
        order = self._create_order_with_stock_and_slot(slot=full_slot, quantity=1)
        full_slot.refresh_from_db()
        self.assertEqual(full_slot.status, DeliverySlot.STATUS_FULL)
        self.assertEqual(full_slot.current_bookings, 1)

        res = self.client.post(f'/api/orders/{order.id}/cancel/', {}, format='json')
        self.assertEqual(res.status_code, status.HTTP_200_OK)

        full_slot.refresh_from_db()
        self.assertEqual(full_slot.current_bookings, 0)
        self.assertEqual(full_slot.status, DeliverySlot.STATUS_OPEN)

    def test_cancel_removes_from_draft_batch_and_resequences(self):
        o1 = self._create_order_with_stock_and_slot(slot=self.slot, quantity=1, lat=18.5075, lng=73.8078)
        o2 = self._create_order_with_stock_and_slot(slot=self.slot, quantity=1, lat=18.5090, lng=73.8095)
        o3 = self._create_order_with_stock_and_slot(slot=self.slot, quantity=1, lat=18.5120, lng=73.8130)

        batches = run_batch_matching(zone_id=self.zone.id, slot_id=self.slot.id)
        self.assertEqual(len(batches), 1)
        batch = batches[0]
        self.assertEqual(batch.status, DeliveryBatch.STATUS_DRAFT)
        self.assertEqual(batch.pooled_orders.count(), 3)

        middle_po = batch.pooled_orders.order_by('sequence')[1]
        middle_order = middle_po.order

        res = self.client.post(f'/api/orders/{middle_order.id}/cancel/', {'reason': 'No longer needed'}, format='json')
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertIsNone(res.data['order']['batch_tracking'])

        self.assertFalse(PooledOrder.objects.filter(order=middle_order).exists())
        remaining = list(batch.pooled_orders.order_by('sequence'))
        self.assertEqual(len(remaining), 2)
        self.assertEqual([po.sequence for po in remaining], [1, 2])

        self.inventory.refresh_from_db()
        self.slot.refresh_from_db()
        self.assertEqual(self.inventory.quantity_available, 8)
        self.assertEqual(self.inventory.reserved_quantity, 2)
        self.assertEqual(self.slot.current_bookings, 2)

    def test_cancel_blocked_when_batch_already_released(self):
        rider = User.objects.create_user(
            username='batch_rider',
            email='batch_rider@example.com',
            password='StrongPassword@123',
            role=User.ROLE_DELIVERY_PARTNER,
        )
        DeliveryPartner.objects.create(user=rider, availability_status=DeliveryPartner.STATUS_AVAILABLE)

        order = self._create_order_with_stock_and_slot(slot=self.slot, quantity=2)
        batches = run_batch_matching(zone_id=self.zone.id, slot_id=self.slot.id)
        release_batch(batches[0].id, rider.id)

        order.refresh_from_db()
        self.assertEqual(order.status, Order.STATUS_READY_FOR_POOLING)
        self.assertFalse(order.is_cancellable)

        res = self.client.post(f'/api/orders/{order.id}/cancel/', {'reason': 'Too late'}, format='json')
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)

        order.refresh_from_db()
        self.inventory.refresh_from_db()
        self.slot.refresh_from_db()
        self.assertEqual(order.status, Order.STATUS_READY_FOR_POOLING)
        self.assertTrue(PooledOrder.objects.filter(order=order).exists())
        self.assertEqual(self.inventory.quantity_available, 8)
        self.assertEqual(self.inventory.reserved_quantity, 2)
        self.assertEqual(self.slot.current_bookings, 1)

    def test_cancel_rejected_with_400_after_dispatch_or_delivery(self):
        for non_cancellable in [Order.STATUS_DISPATCHED, Order.STATUS_IN_TRANSIT, Order.STATUS_DELIVERED]:
            order = self._create_order_with_stock_and_slot(
                status_val=non_cancellable,
                delivery_option=Order.DELIVERY_EXPRESS,
                quantity=1,
            )
            res = self.client.post(f'/api/orders/{order.id}/cancel/', {'reason': 'Too late'}, format='json')
            self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)
            order.refresh_from_db()
            self.assertEqual(order.status, non_cancellable)

    def test_cancel_ownership_and_staff_permissions(self):
        other_customer = User.objects.create_user(
            username='other_order_cust',
            email='other_order_cust@example.com',
            password='StrongPassword@123',
            role=User.ROLE_CUSTOMER,
        )
        staff_user = User.objects.create_user(
            username='order_staff',
            email='order_staff@example.com',
            password='StrongPassword@123',
            role=User.ROLE_ADMIN,
            is_staff=True,
        )
        order = self._create_order_with_stock_and_slot(
            status_val=Order.STATUS_CONFIRMED,
            delivery_option=Order.DELIVERY_EXPRESS,
            quantity=1,
        )

        self.client.force_authenticate(user=other_customer)
        res_forbidden = self.client.post(f'/api/orders/{order.id}/cancel/', {}, format='json')
        self.assertEqual(res_forbidden.status_code, status.HTTP_403_FORBIDDEN)

        self.client.force_authenticate(user=staff_user)
        res_staff = self.client.post(f'/api/orders/{order.id}/cancel/', {'reason': 'Admin cancel'}, format='json')
        self.assertEqual(res_staff.status_code, status.HTTP_200_OK)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.STATUS_CANCELLED)

    def test_frontend_cancel_button_visibility(self):
        cancellable_order = self._create_order_with_stock_and_slot(
            status_val=Order.STATUS_CONFIRMED,
            delivery_option=Order.DELIVERY_EXPRESS,
            quantity=1,
        )
        dispatched_order = self._create_order_with_stock_and_slot(
            status_val=Order.STATUS_DISPATCHED,
            delivery_option=Order.DELIVERY_EXPRESS,
            quantity=1,
        )

        self.client.force_login(self.customer)
        hist_res = self.client.get('/orders/')
        self.assertEqual(hist_res.status_code, status.HTTP_200_OK)
        hist_html = hist_res.content.decode('utf-8')
        self.assertIn(f'btn-cancel-order-{cancellable_order.id}', hist_html)
        self.assertNotIn(f'btn-cancel-order-{dispatched_order.id}', hist_html)

        det_ok = self.client.get(f'/orders/{cancellable_order.id}/')
        self.assertContains(det_ok, 'id="btn-cancel-order"')

        det_disp = self.client.get(f'/orders/{dispatched_order.id}/')
        self.assertNotContains(det_disp, 'id="btn-cancel-order"')
