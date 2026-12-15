from datetime import timedelta
import hashlib
import hmac
import json
from decimal import Decimal
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import PermissionDenied
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.delivery.models import DeliveryBatch, DeliverySlot, DeliveryZone, PooledOrder
from apps.orders.models import Order
from apps.payment.models import Payment, PaymentConfig
from apps.payment.services import collect_cod_payment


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

    def _make_razorpay_signature(self, rzp_order_id, rzp_payment_id, secret='rzp_test_secret_key'):
        return hmac.new(
            secret.encode('utf-8'),
            f"{rzp_order_id}|{rzp_payment_id}".encode('utf-8'),
            hashlib.sha256,
        ).hexdigest()

    @override_settings(RAZORPAY_KEY_ID='rzp_test_key_id', RAZORPAY_KEY_SECRET='rzp_test_secret_key')
    def test_verify_requires_owner_or_staff_and_valid_signature(self):
        res_anon = self.client.post('/api/payment/verify/', {'order_id': self.order.id}, format='json')
        self.assertIn(res_anon.status_code, [status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN])

        self.client.force_authenticate(user=self.other_customer)
        res_other = self.client.post('/api/payment/verify/', {'order_id': self.order.id}, format='json')
        self.assertEqual(res_other.status_code, status.HTTP_403_FORBIDDEN)

        # Insecure bypass without Razorpay signature must be rejected
        self.client.force_authenticate(user=self.customer)
        res_bypass = self.client.post('/api/payment/verify/', {
            'order_id': self.order.id,
            'payment_status': 'SUCCESS',
            'transaction_reference': 'PAY_VERIFIED_1',
        }, format='json')
        self.assertEqual(res_bypass.status_code, status.HTTP_400_BAD_REQUEST)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.STATUS_PENDING_PAYMENT)

        rzp_order_id = 'order_test_valid_1'
        rzp_payment_id = 'pay_test_valid_1'
        rzp_signature = self._make_razorpay_signature(rzp_order_id, rzp_payment_id)

        res_owner = self.client.post('/api/payment/verify/', {
            'order_id': self.order.id,
            'razorpay_order_id': rzp_order_id,
            'razorpay_payment_id': rzp_payment_id,
            'razorpay_signature': rzp_signature,
        }, format='json')
        self.assertEqual(res_owner.status_code, status.HTTP_200_OK)
        self.order.refresh_from_db()
        self.payment.refresh_from_db()
        self.assertEqual(self.order.status, Order.STATUS_CONFIRMED)
        self.assertEqual(self.payment.status, Payment.STATUS_SUCCESS)
        self.assertEqual(self.payment.transaction_reference, rzp_payment_id)

    @override_settings(RAZORPAY_KEY_ID='rzp_test_key_id', RAZORPAY_KEY_SECRET='rzp_test_secret_key')
    def test_verify_rejects_invalid_or_mismatched_razorpay_signature(self):
        self.payment.gateway_response = {'razorpay_order_id': 'order_expected_100'}
        self.payment.save(update_fields=['gateway_response'])

        self.client.force_authenticate(user=self.customer)

        res_bad_sig = self.client.post('/api/payment/verify/', {
            'order_id': self.order.id,
            'razorpay_order_id': 'order_expected_100',
            'razorpay_payment_id': 'pay_tampered_1',
            'razorpay_signature': 'invalid_signature_hex',
        }, format='json')
        self.assertEqual(res_bad_sig.status_code, status.HTTP_400_BAD_REQUEST)

        # Valid signature for a different Razorpay order ID must also fail
        other_sig = self._make_razorpay_signature('order_other_999', 'pay_other_999')
        res_mismatch = self.client.post('/api/payment/verify/', {
            'order_id': self.order.id,
            'razorpay_order_id': 'order_other_999',
            'razorpay_payment_id': 'pay_other_999',
            'razorpay_signature': other_sig,
        }, format='json')
        self.assertEqual(res_mismatch.status_code, status.HTTP_400_BAD_REQUEST)

        self.payment.refresh_from_db()
        self.order.refresh_from_db()
        self.assertEqual(self.payment.status, Payment.STATUS_PENDING)
        self.assertEqual(self.order.status, Order.STATUS_PENDING_PAYMENT)

    @override_settings(RAZORPAY_KEY_ID='rzp_test_key_id', RAZORPAY_KEY_SECRET='rzp_test_secret_key')
    @patch('apps.payment.views.razorpay.Client')
    def test_payment_create_initializes_razorpay_order(self, mock_client_cls):
        mock_client = MagicMock()
        mock_client.order.create.return_value = {
            'id': 'order_rzp_mock_123',
            'amount': 22500,
            'currency': 'INR',
            'receipt': f'order_{self.order.id}_{self.payment.id}',
        }
        mock_client_cls.return_value = mock_client

        self.client.force_authenticate(user=self.other_customer)
        res_other = self.client.post('/api/payment/create/', {'order_id': self.order.id}, format='json')
        self.assertEqual(res_other.status_code, status.HTTP_404_NOT_FOUND)

        self.client.force_authenticate(user=self.customer)
        res = self.client.post('/api/payment/create/', {'order_id': self.order.id}, format='json')
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertEqual(res.data['key_id'], 'rzp_test_key_id')
        self.assertEqual(res.data['razorpay_order_id'], 'order_rzp_mock_123')
        self.assertEqual(res.data['gateway_order_id'], 'order_rzp_mock_123')
        self.assertEqual(res.data['amount_paise'], 22500)

        mock_client_cls.assert_called_once_with(auth=('rzp_test_key_id', 'rzp_test_secret_key'))
        mock_client.order.create.assert_called_once()
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.gateway_response.get('razorpay_order_id'), 'order_rzp_mock_123')

    def test_cod_collection_restricted_to_assigned_partner_or_staff(self):
        assigned_partner = User.objects.create_user(
            username='cod_partner_1',
            email='partner1@example.com',
            password='StrongPassword@123',
            role=User.ROLE_DELIVERY_PARTNER,
        )
        other_partner = User.objects.create_user(
            username='cod_partner_2',
            email='partner2@example.com',
            password='StrongPassword@123',
            role=User.ROLE_DELIVERY_PARTNER,
        )
        now = timezone.now()
        slot = DeliverySlot.objects.create(
            zone=self.zone,
            date=timezone.localdate(),
            start_time=(now + timedelta(hours=1)).time(),
            end_time=(now + timedelta(hours=2)).time(),
            cutoff_time=now + timedelta(minutes=30),
        )
        pooled_cod_order = Order.objects.create(
            customer=self.customer,
            subtotal=Decimal('150.00'),
            delivery_fee=Decimal('10.00'),
            total=Decimal('160.00'),
            delivery_option=Order.DELIVERY_SCHEDULED_POOLED,
            payment_method=Order.PAYMENT_METHOD_COD,
            delivery_zone=self.zone,
            delivery_slot=slot,
            address_snapshot={'postal_code': '411038'},
            status=Order.STATUS_DISPATCHED,
        )
        pooled_cod_payment = Payment.objects.create(
            order=pooled_cod_order,
            payment_method=Payment.METHOD_COD,
            amount=pooled_cod_order.total,
            status=Payment.STATUS_COD_PENDING,
            transaction_reference='COD_TEST_POOLED_1',
        )
        batch = DeliveryBatch.objects.create(
            zone=self.zone,
            slot=slot,
            delivery_partner=assigned_partner,
            status=DeliveryBatch.STATUS_IN_TRANSIT,
        )
        PooledOrder.objects.create(order=pooled_cod_order, batch=batch, sequence=1)

        # Unauthenticated and customer users cannot collect COD
        res_anon = self.client.post('/api/payment/cod-collect/', {'order_id': pooled_cod_order.id}, format='json')
        self.assertIn(res_anon.status_code, [status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN])

        self.client.force_authenticate(user=self.customer)
        res_cust = self.client.post('/api/payment/cod-collect/', {'order_id': pooled_cod_order.id}, format='json')
        self.assertEqual(res_cust.status_code, status.HTTP_403_FORBIDDEN)

        # Unassigned delivery partner cannot collect COD
        self.client.force_authenticate(user=other_partner)
        res_unassigned = self.client.post('/api/payment/cod-collect/', {'order_id': pooled_cod_order.id}, format='json')
        self.assertEqual(res_unassigned.status_code, status.HTTP_403_FORBIDDEN)
        with self.assertRaises(PermissionDenied):
            collect_cod_payment(order_id=pooled_cod_order.id, delivery_partner_user=other_partner)

        # Assigned delivery partner can collect COD
        self.client.force_authenticate(user=assigned_partner)
        res_assigned = self.client.post('/api/payment/cod-collect/', {'order_id': pooled_cod_order.id}, format='json')
        self.assertEqual(res_assigned.status_code, status.HTTP_200_OK)
        pooled_cod_payment.refresh_from_db()
        pooled_cod_order.refresh_from_db()
        self.assertEqual(pooled_cod_payment.status, Payment.STATUS_SUCCESS)
        self.assertIsNotNone(pooled_cod_payment.collected_at)
        self.assertEqual(pooled_cod_order.status, Order.STATUS_DELIVERED)

        # Express COD order: unassigned partner blocked, assigned partner or dispatcher allowed
        express_cod_order = Order.objects.create(
            customer=self.customer,
            subtotal=Decimal('180.00'),
            delivery_fee=Decimal('25.00'),
            total=Decimal('205.00'),
            delivery_option=Order.DELIVERY_EXPRESS,
            payment_method=Order.PAYMENT_METHOD_COD,
            delivery_zone=self.zone,
            address_snapshot={'postal_code': '411038'},
            pricing_rule_snapshot={'assigned_partner_id': assigned_partner.id},
            status=Order.STATUS_DISPATCHED,
        )
        express_cod_payment = Payment.objects.create(
            order=express_cod_order,
            payment_method=Payment.METHOD_COD,
            amount=express_cod_order.total,
            status=Payment.STATUS_COD_PENDING,
            transaction_reference='COD_TEST_EXPRESS_1',
        )

        self.client.force_authenticate(user=other_partner)
        res_exp_unassigned = self.client.post('/api/payment/cod-collect/', {'order_id': express_cod_order.id}, format='json')
        self.assertEqual(res_exp_unassigned.status_code, status.HTTP_403_FORBIDDEN)

        self.client.force_authenticate(user=self.dispatcher)
        res_disp = self.client.post('/api/payment/cod-collect/', {'order_id': express_cod_order.id}, format='json')
        self.assertEqual(res_disp.status_code, status.HTTP_200_OK)
        express_cod_payment.refresh_from_db()
        self.assertEqual(express_cod_payment.status, Payment.STATUS_SUCCESS)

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
