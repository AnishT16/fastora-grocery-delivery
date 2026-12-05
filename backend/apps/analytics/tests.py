from datetime import time, timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.delivery.models import (
    DeliveryBatch,
    DeliveryEvent,
    DeliverySlot,
    DeliveryZone,
    PooledOrder,
)
from apps.orders.models import Order


class AnalyticsReportsTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.customer = User.objects.create_user(
            username='ana_cust',
            email='ana_cust@example.com',
            password='StrongPassword@123',
            role=User.ROLE_CUSTOMER,
        )
        self.rider = User.objects.create_user(
            username='ana_rider',
            email='ana_rider@example.com',
            password='StrongPassword@123',
            role=User.ROLE_DELIVERY_PARTNER,
        )
        self.dispatcher = User.objects.create_user(
            username='ana_disp',
            email='ana_disp@example.com',
            password='StrongPassword@123',
            role=User.ROLE_DISPATCHER,
        )
        self.admin_user = User.objects.create_user(
            username='ana_admin',
            email='ana_admin@example.com',
            password='StrongPassword@123',
            role=User.ROLE_ADMIN,
        )

        self.zone = DeliveryZone.objects.create(
            name='Baner Hub',
            postal_codes=['411045'],
            is_active=True,
        )
        self.slot = DeliverySlot.objects.create(
            zone=self.zone,
            date=timezone.localdate() + timedelta(days=1),
            start_time=time(10, 0),
            end_time=time(11, 0),
            max_capacity=20,
            cutoff_time=timezone.now() + timedelta(hours=12),
        )

    def _make_order(self, delivery_option, status_val, subtotal, delivery_fee):
        total = Decimal(str(subtotal)) + Decimal(str(delivery_fee))
        return Order.objects.create(
            customer=self.customer,
            subtotal=Decimal(str(subtotal)),
            delivery_fee=Decimal(str(delivery_fee)),
            total=total,
            delivery_option=delivery_option,
            payment_method=Order.PAYMENT_METHOD_COD,
            delivery_zone=self.zone,
            delivery_slot=self.slot if delivery_option == Order.DELIVERY_SCHEDULED_POOLED else None,
            address_snapshot={'postal_code': '411045'},
            status=status_val,
        )

    def test_permissions_for_admin_reports_endpoint(self):
        # Unauthenticated
        res_anon = self.client.get('/api/admin/reports/')
        self.assertIn(res_anon.status_code, [status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN])

        # Regular customer -> 403 Forbidden
        self.client.force_authenticate(user=self.customer)
        res_cust = self.client.get('/api/admin/reports/')
        self.assertEqual(res_cust.status_code, status.HTTP_403_FORBIDDEN)

        # Delivery partner -> 403 Forbidden
        self.client.force_authenticate(user=self.rider)
        res_rider = self.client.get('/api/admin/reports/')
        self.assertEqual(res_rider.status_code, status.HTTP_403_FORBIDDEN)

        # Dispatcher -> 200 OK
        self.client.force_authenticate(user=self.dispatcher)
        res_disp = self.client.get('/api/admin/reports/')
        self.assertEqual(res_disp.status_code, status.HTTP_200_OK)

        # Admin -> 200 OK
        self.client.force_authenticate(user=self.admin_user)
        res_admin = self.client.get('/api/admin/reports/')
        self.assertEqual(res_admin.status_code, status.HTTP_200_OK)

    def test_analytics_metrics_math_and_batch_averaging(self):
        # 3 Scheduled Pooled (2 delivered, 1 cancelled/failed)
        p1 = self._make_order(Order.DELIVERY_SCHEDULED_POOLED, Order.STATUS_DELIVERED, '200.00', '10.00')
        p2 = self._make_order(Order.DELIVERY_SCHEDULED_POOLED, Order.STATUS_DELIVERED, '300.00', '20.00')
        p3_fail = self._make_order(Order.DELIVERY_SCHEDULED_POOLED, Order.STATUS_CANCELLED, '150.00', '10.00')

        # 2 Express (1 delivered, 1 cancelled - customer cancel, not delivery fail)
        e1 = self._make_order(Order.DELIVERY_EXPRESS, Order.STATUS_DELIVERED, '400.00', '40.00')
        e2_cancel = self._make_order(Order.DELIVERY_EXPRESS, Order.STATUS_CANCELLED, '100.00', '30.00')

        # Batches:
        # 1 COMPLETED batch with 2 orders (p1, p2)
        b_completed = DeliveryBatch.objects.create(
            zone=self.zone,
            slot=self.slot,
            delivery_partner=self.rider,
            status=DeliveryBatch.STATUS_COMPLETED,
        )
        PooledOrder.objects.create(order=p1, batch=b_completed, sequence=1, status=PooledOrder.STATUS_DELIVERED)
        PooledOrder.objects.create(order=p2, batch=b_completed, sequence=2, status=PooledOrder.STATUS_DELIVERED)

        # 1 RELEASED batch with 1 order (p3_fail marked FAILED)
        b_released = DeliveryBatch.objects.create(
            zone=self.zone,
            slot=self.slot,
            delivery_partner=self.rider,
            status=DeliveryBatch.STATUS_RELEASED,
        )
        PooledOrder.objects.create(order=p3_fail, batch=b_released, sequence=1, status=PooledOrder.STATUS_FAILED)
        DeliveryEvent.objects.create(order=p3_fail, batch=b_released, status=PooledOrder.STATUS_FAILED, actor=self.rider)

        # 1 DRAFT batch (should NOT count toward average_orders_per_batch)
        p4_draft = self._make_order(Order.DELIVERY_SCHEDULED_POOLED, Order.STATUS_CONFIRMED, '100.00', '15.00')
        b_draft = DeliveryBatch.objects.create(
            zone=self.zone,
            slot=self.slot,
            status=DeliveryBatch.STATUS_DRAFT,
        )
        PooledOrder.objects.create(order=p4_draft, batch=b_draft, sequence=1, status=PooledOrder.STATUS_QUEUED)

        self.client.force_authenticate(user=self.dispatcher)
        res = self.client.get('/api/admin/reports/')
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        data = res.data

        # Total orders = 6 (p1, p2, p3_fail, e1, e2_cancel, p4_draft)
        self.assertEqual(data['total_orders'], 6)
        self.assertEqual(data['delivered_orders'], 3)
        self.assertEqual(data['cancelled_orders'], 2)
        self.assertEqual(data['failed_orders'], 1)
        self.assertEqual(data['cancellation_rate'], round((2 / 6) * 100, 2))  # 33.33%

        # Pooled = 4 (p1, p2, p3_fail, p4_draft), Express = 2 (e1, e2_cancel)
        self.assertEqual(data['pooled_orders_count'], 4)
        self.assertEqual(data['express_orders_count'], 2)
        self.assertEqual(data['pooled_order_rate'], round((4 / 6) * 100, 2))  # 66.67%

        # Released/Completed batches: b_completed (2) + b_released (1) => avg = 1.5
        self.assertEqual(data['total_batches_evaluated'], 2)
        self.assertEqual(data['average_orders_per_batch'], 1.5)

        # Revenue & fees over non-cancelled/non-pending orders: p1 (210,10), p2 (320,20), e1 (440,40), p4_draft (115,15)
        self.assertEqual(data['total_revenue'], 1085.0)
        self.assertEqual(data['total_delivery_fees_collected'], 85.0)

        avg_fees = data['average_delivery_fee_per_order']
        self.assertEqual(avg_fees['express'], 40.0)  # e1 only
        self.assertEqual(avg_fees['scheduled_pooled'], 15.0)  # (10 + 20 + 15) / 3
        self.assertEqual(avg_fees['overall'], round(85.0 / 4, 2))  # 21.25

    def test_date_range_filtering_and_validation(self):
        today = timezone.localdate()
        old_date = today - timedelta(days=10)

        old_order = self._make_order(Order.DELIVERY_EXPRESS, Order.STATUS_DELIVERED, '500.00', '35.00')
        Order.objects.filter(id=old_order.id).update(
            created_at=timezone.now() - timedelta(days=10)
        )
        recent_order = self._make_order(Order.DELIVERY_SCHEDULED_POOLED, Order.STATUS_DELIVERED, '200.00', '10.00')

        self.client.force_authenticate(user=self.admin_user)
        res = self.client.get(
            f'/api/admin/reports/?start_date={today.isoformat()}&end_date={today.isoformat()}'
        )
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertEqual(res.data['total_orders'], 1)
        self.assertEqual(res.data['total_revenue'], float(recent_order.total))

        res_old = self.client.get(
            f'/api/admin/reports/?start_date={old_date.isoformat()}&end_date={old_date.isoformat()}'
        )
        self.assertEqual(res_old.status_code, status.HTTP_200_OK)
        self.assertEqual(res_old.data['total_orders'], 1)
        self.assertEqual(res_old.data['total_revenue'], 535.0)

        # Invalid format -> 400
        res_bad = self.client.get('/api/admin/reports/?start_date=invalid-date')
        self.assertEqual(res_bad.status_code, status.HTTP_400_BAD_REQUEST)

        # start_date > end_date -> 400
        res_inverted = self.client.get(
            f'/api/admin/reports/?start_date={today.isoformat()}&end_date={old_date.isoformat()}'
        )
        self.assertEqual(res_inverted.status_code, status.HTTP_400_BAD_REQUEST)

    def test_dispatcher_dashboard_renders_analytics_tab(self):
        self.client.force_login(self.dispatcher)
        res = self.client.get('/dispatcher/')
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertContains(res, '/api/admin/reports/')
        self.assertContains(res, 'tab-analytics')
