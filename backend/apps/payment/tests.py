import hashlib
import hmac
import json
from decimal import Decimal
from django.conf import settings
from django.test import TestCase
from rest_framework import status
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.delivery.models import DeliveryZone
from apps.orders.models import Order
from apps.payment.models import Payment, PaymentConfig


class PaymentSecurityAndConfigTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.customer = User.objects.create_user(
            username='pay_cust',
            email='pay_cust@example.com',
            password='StrongPassword@123',
            role=User.ROLE_CUSTOMER,
        )
        self.other_customer = User.objects.create_user(
            username='other_cust',
            email='other@example.com',
            password='StrongPassword@123',
            role=User.ROLE_CUSTOMER,
        )
        self.dispatcher = User.objects.create_user(
            username='pay_disp',
            email='pay_disp@example.com',
            password='StrongPassword@123',
            role=User.ROLE_DISPATCHER,
        )
        self.zone = DeliveryZone.objects.create(
            name='Central Zone',
            postal_codes=['411038'],
            is_active=True,
        )
        self.order = Order.objects.create(
            customer=self.customer,
            subtotal=Decimal('200.00'),
            delivery_fee=Decimal('25.00'),
            total=Decimal('225.00'),
            delivery_option=Order.DELIVERY_EXPRESS,
            payment_method=Order.PAYMENT_METHOD_ONLINE,
            delivery_zone=self.zone,
            address_snapshot={'postal_code': '411038'},
            status=Order.STATUS_PENDING_PAYMENT,
        )
        self.payment = Payment.objects.create(
            order=self.order,
            payment_method=Payment.METHOD_ONLINE,
            amount=self.order.total,
            status=Payment.STATUS_PENDING,
            transaction_reference='PAY_TEST_1',
        )

    def test_verify_requires_owner_or_staff(self):
        res_anon = self.client.post('/api/payment/verify/', {'order_id': self.order.id}, format='json')
        self.assertIn(res_anon.status_code, [status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN])

        self.client.force_authenticate(user=self.other_customer)
        res_other = self.client.post('/api/payment/verify/', {'order_id': self.order.id}, format='json')
        self.assertEqual(res_other.status_code, status.HTTP_403_FORBIDDEN)

        self.client.force_authenticate(user=self.customer)
        res_owner = self.client.post('/api/payment/verify/', {
            'order_id': self.order.id,
            'payment_status': 'SUCCESS',
            'transaction_reference': 'PAY_VERIFIED_1',
        }, format='json')
        self.assertEqual(res_owner.status_code, status.HTTP_200_OK)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.STATUS_CONFIRMED)

    def test_webhook_requires_valid_hmac_signature(self):
        payload = {'order_id': self.order.id, 'event': 'payment.captured', 'transaction_reference': 'WH_REF_1'}
        res_missing = self.client.post('/api/payment/webhook/', payload, format='json')
        self.assertEqual(res_missing.status_code, status.HTTP_400_BAD_REQUEST)

        body = json.dumps(payload).encode('utf-8')
        secret = getattr(settings, 'PAYMENT_WEBHOOK_SECRET', 'fastora_webhook_secret_key')
        sig = hmac.new(secret.encode('utf-8'), body, hashlib.sha256).hexdigest()

        res_valid = self.client.post(
            '/api/payment/webhook/',
            data=body,
            content_type='application/json',
            HTTP_X_SIGNATURE=sig,
        )
        self.assertEqual(res_valid.status_code, status.HTTP_200_OK)
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, Payment.STATUS_SUCCESS)

    def test_refund_restricted_to_staff_or_dispatcher(self):
        self.payment.mark_success(ref='PAY_OK_1')
        self.client.force_authenticate(user=self.customer)
        res_cust = self.client.post('/api/payment/refund/', {'order_id': self.order.id}, format='json')
        self.assertEqual(res_cust.status_code, status.HTTP_403_FORBIDDEN)

        self.client.force_authenticate(user=self.dispatcher)
        res_disp = self.client.post('/api/payment/refund/', {
            'order_id': self.order.id,
            'reason': 'Item damaged',
        }, format='json')
        self.assertEqual(res_disp.status_code, status.HTTP_200_OK)
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.status, Payment.STATUS_REFUNDED)

    def test_payment_config_cod_limits(self):
        config = PaymentConfig.get_config()
        config.max_order_for_cod = Decimal('150.00')
        config.save()

        res = self.client.get(f'/api/payment/config/?zone_id={self.zone.id}&subtotal=200')
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertFalse(res.data['options']['cod_enabled'])
