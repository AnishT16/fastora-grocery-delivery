import hashlib
import hmac
import os
from decimal import Decimal

import razorpay
import requests
from django.conf import settings
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.delivery.models import DeliveryZone
from apps.delivery.views import IsDeliveryPartnerUser
from apps.orders.models import Order
from .models import Payment, PaymentConfig
from .serializers import (
    CODCollectionInputSerializer,
    PaymentConfigSerializer,
    PaymentCreateInputSerializer,
    PaymentRefundInputSerializer,
    PaymentSerializer,
    PaymentVerificationInputSerializer,
)
from .services import (
    collect_cod_payment,
    get_payment_options_for_checkout,
    is_delivery_partner_assigned_to_order,
    is_privileged_cod_collector,
    verify_online_payment,
)


def _get_razorpay_client():
    """Return an initialized Razorpay SDK client and key_id from Django settings or env."""
    key_id = (getattr(settings, 'RAZORPAY_KEY_ID', '') or os.environ.get('RAZORPAY_KEY_ID', '')).strip()
    key_secret = (getattr(settings, 'RAZORPAY_KEY_SECRET', '') or os.environ.get('RAZORPAY_KEY_SECRET', '')).strip()
    if not key_id or not key_secret:
        return None, ''
    return razorpay.Client(auth=(key_id, key_secret)), key_id


class IsDeliveryPartnerOrDispatcher(IsDeliveryPartnerUser):
    """Requires an authenticated delivery partner, staff member, or dispatcher."""

    def has_permission(self, request, view):
        if super().has_permission(request, view):
            return True
        return is_privileged_cod_collector(request.user)


class PaymentVerificationWebhookView(APIView):
    # Verifies online payment status via Razorpay signature for an authenticated customer's order (or staff)
    permission_classes = [IsAuthenticated]

    def post(self, request):
        serializer = PaymentVerificationInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        data = serializer.validated_data
        order_id = data['order_id']

        try:
            order = Order.objects.get(id=order_id)
        except Order.DoesNotExist:
            return Response({'error': f"Order #{order_id} not found."}, status=status.HTTP_404_NOT_FOUND)

        if not (request.user.is_staff or order.customer_id == request.user.id):
            return Response({'error': "You do not have permission to verify payment for this order."}, status=status.HTTP_403_FORBIDDEN)

        payload = data.get('gateway_payload') if isinstance(data.get('gateway_payload'), dict) else {}
        rzp_order_id = (data.get('razorpay_order_id') or payload.get('razorpay_order_id') or '').strip()
        rzp_payment_id = (data.get('razorpay_payment_id') or payload.get('razorpay_payment_id') or '').strip()
        rzp_signature = (data.get('razorpay_signature') or payload.get('razorpay_signature') or '').strip()

        if not (rzp_order_id and rzp_payment_id and rzp_signature):
            return Response(
                {'error': "razorpay_order_id, razorpay_payment_id, and razorpay_signature are required for payment verification."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        client, _ = _get_razorpay_client()
        if client is None:
            return Response(
                {'error': "Razorpay payment gateway is not configured."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        payment_record = Payment.objects.filter(order=order).first()
        if not payment_record:
            return Response({'error': f"No payment record found for Order #{order_id}."}, status=status.HTTP_404_NOT_FOUND)

        expected_rzp_order_id = (payment_record.gateway_response or {}).get('razorpay_order_id')
        if expected_rzp_order_id and expected_rzp_order_id != rzp_order_id:
            return Response(
                {'error': "Razorpay order ID does not match this order."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            client.utility.verify_payment_signature({
                'razorpay_order_id': rzp_order_id,
                'razorpay_payment_id': rzp_payment_id,
                'razorpay_signature': rzp_signature,
            })
        except razorpay.errors.SignatureVerificationError:
            return Response({'error': "Invalid Razorpay payment signature."}, status=status.HTTP_400_BAD_REQUEST)

        merged_payload = dict(payment_record.gateway_response or {})
        merged_payload.update(payload)
        merged_payload.update({
            'razorpay_order_id': rzp_order_id,
            'razorpay_payment_id': rzp_payment_id,
            'razorpay_signature': rzp_signature,
        })

        payment = verify_online_payment(
            order_id=order_id,
            transaction_reference=rzp_payment_id,
            payment_status='SUCCESS',
            raw_gateway_payload=merged_payload,
        )

        return Response(
            {
                'message': f"Payment for Order #{order_id} recorded as {payment.status}.",
                'order_status': payment.order.status,
                'is_pooling_eligible': payment.order.is_pooling_eligible,
                'payment': PaymentSerializer(payment).data,
            },
            status=status.HTTP_200_OK
        )


class CODCollectionConfirmView(APIView):
    # Allows assigned delivery partners, dispatchers, or staff to confirm cash collection
    permission_classes = [IsDeliveryPartnerOrDispatcher]

    def post(self, request):
        serializer = CODCollectionInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        order_id = serializer.validated_data['order_id']
        try:
            order = Order.objects.select_related('pooled_order__batch').get(id=order_id)
        except Order.DoesNotExist:
            return Response({'error': f"Order #{order_id} not found."}, status=status.HTTP_404_NOT_FOUND)

        if not is_privileged_cod_collector(request.user) and not is_delivery_partner_assigned_to_order(order, request.user):
            return Response(
                {'error': "You are not assigned to collect COD for this order."},
                status=status.HTTP_403_FORBIDDEN,
            )

        payment = collect_cod_payment(order_id=order_id, delivery_partner_user=request.user)

        return Response(
            {
                'message': f"Cash on Delivery of Rs. {payment.amount} successfully collected for Order #{order_id}.",
                'payment': PaymentSerializer(payment).data,
                'order_status': payment.order.status,
            },
            status=status.HTTP_200_OK
        )


class PaymentConfigView(APIView):
    # Returns available payment options and rules for checkout
    permission_classes = [AllowAny]

    def get(self, request):
        zone_id = request.query_params.get('zone_id')
        subtotal = request.query_params.get('subtotal')

        zone = None
        if zone_id:
            zone = DeliveryZone.objects.filter(id=zone_id).first()

        options = get_payment_options_for_checkout(zone=zone, subtotal=subtotal)
        config = PaymentConfig.get_config()

        return Response(
            {
                'options': options,
                'config': PaymentConfigSerializer(config).data,
            },
            status=status.HTTP_200_OK
        )


class PaymentCreateView(APIView):
    # Initializes online payment order for checkout using Razorpay SDK
    permission_classes = [IsAuthenticated]

    def post(self, request):
        serializer = PaymentCreateInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        order_id = serializer.validated_data['order_id']

        try:
            if request.user.is_staff:
                order = Order.objects.get(id=order_id)
            else:
                order = Order.objects.get(id=order_id, customer=request.user)
        except Order.DoesNotExist:
            return Response({'error': f"Order #{order_id} not found."}, status=status.HTTP_404_NOT_FOUND)

        if order.status == Order.STATUS_CANCELLED:
            return Response({'error': f"Cannot initialize payment for cancelled Order #{order_id}."}, status=status.HTTP_400_BAD_REQUEST)

        payment, _ = Payment.objects.get_or_create(
            order=order,
            defaults={
                'amount': order.total,
                'payment_method': Payment.METHOD_ONLINE,
                'status': Payment.STATUS_PENDING,
                'transaction_reference': f"PAY_{order.id}_{order.created_at.strftime('%Y%m%d%H%M%S')}"
            }
        )

        if payment.status == Payment.STATUS_SUCCESS:
            return Response({'error': f"Order #{order.id} is already paid."}, status=status.HTTP_400_BAD_REQUEST)

        client, key_id = _get_razorpay_client()
        if client is None:
            return Response(
                {'error': "Razorpay payment gateway is not configured."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        amount_paise = int((payment.amount * Decimal('100')).to_integral_value())
        try:
            rzp_order = client.order.create({
                'amount': amount_paise,
                'currency': payment.currency or 'INR',
                'receipt': f"order_{order.id}_{payment.id}",
                'notes': {
                    'order_id': str(order.id),
                    'customer_id': str(order.customer_id),
                },
            })
        except (
            razorpay.errors.BadRequestError,
            razorpay.errors.GatewayError,
            razorpay.errors.ServerError,
            requests.exceptions.RequestException,
        ) as exc:
            return Response(
                {'error': f"Failed to initialize Razorpay order: {exc}"},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        gateway_order_id = rzp_order['id']
        gateway_response = dict(payment.gateway_response or {})
        gateway_response['razorpay_order_id'] = gateway_order_id
        gateway_response['razorpay_receipt'] = rzp_order.get('receipt')
        payment.gateway_response = gateway_response
        payment.save(update_fields=['gateway_response', 'updated_at'])

        return Response({
            'message': 'Payment gateway order initialized.',
            'order_id': order.id,
            'amount': float(payment.amount),
            'amount_paise': rzp_order.get('amount', amount_paise),
            'currency': rzp_order.get('currency', payment.currency),
            'transaction_reference': payment.transaction_reference,
            'gateway_order_id': gateway_order_id,
            'razorpay_order_id': gateway_order_id,
            'payment_status': payment.status,
            'key_id': key_id,
        }, status=status.HTTP_200_OK)


class PaymentWebhookView(APIView):
    # Processes webhook callbacks from payment gateway
    permission_classes = [AllowAny]

    def post(self, request):
        signature = (
            request.headers.get('X-Razorpay-Signature')
            or request.headers.get('HTTP_X_SIGNATURE')
            or request.headers.get('X-Signature')
        )
        payload_data = request.data
        webhook_secret = getattr(settings, 'PAYMENT_WEBHOOK_SECRET', '')
        if not webhook_secret:
            return Response({'error': 'Webhook secret is not configured.'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        if not signature:
            return Response({'error': 'Missing webhook signature'}, status=status.HTTP_400_BAD_REQUEST)

        body = request.body if hasattr(request, 'body') else b""
        expected_sig = hmac.new(webhook_secret.encode('utf-8'), body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected_sig, signature):
            return Response({'error': 'Invalid webhook signature'}, status=status.HTTP_400_BAD_REQUEST)

        order_id = payload_data.get('order_id')
        event_type = payload_data.get('event', 'payment.captured')
        txn_ref = payload_data.get('transaction_reference') or payload_data.get('payment_id') or f"WEBHOOK_{order_id}"

        if not order_id:
            entity = payload_data.get('payload', {}).get('payment', {}).get('entity', {})
            order_id = entity.get('notes', {}).get('order_id') or entity.get('order_id')

        if not order_id:
            return Response({'error': 'Missing order_id in webhook payload.'}, status=status.HTTP_400_BAD_REQUEST)

        payment = verify_online_payment(
            order_id=int(order_id),
            transaction_reference=txn_ref,
            payment_status='SUCCESS' if 'captured' in event_type or 'paid' in event_type else 'FAILED',
            raw_gateway_payload=payload_data
        )

        return Response({
            'status': 'processed',
            'order_id': order_id,
            'payment_status': payment.status,
            'order_status': payment.order.status,
        }, status=status.HTTP_200_OK)


class PaymentRefundView(APIView):
    # Processes refunds for an order
    permission_classes = [IsAuthenticated]

    def post(self, request):
        serializer = PaymentRefundInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        order_id = serializer.validated_data['order_id']
        refund_amount = serializer.validated_data.get('amount')
        reason = serializer.validated_data.get('reason', 'Customer or Admin requested refund')

        try:
            payment = Payment.objects.select_related('order').get(order_id=order_id)
        except Payment.DoesNotExist:
            return Response({'error': f"Payment for order #{order_id} does not exist."}, status=status.HTTP_404_NOT_FOUND)

        if not (request.user.is_staff or request.user.is_dispatcher()):
            return Response({'error': "Only staff or dispatchers can issue payment refunds."}, status=status.HTTP_403_FORBIDDEN)

        if payment.status not in [Payment.STATUS_SUCCESS, Payment.STATUS_REFUND_PENDING]:
            return Response(
                {'error': f"Cannot refund payment with status '{payment.status}'. Only successful or refund-pending payments can be refunded."},
                status=status.HTTP_400_BAD_REQUEST
            )

        if refund_amount is not None and (refund_amount <= 0 or refund_amount > payment.amount):
            return Response(
                {'error': f"Refund amount must be between 0.01 and {payment.amount}."},
                status=status.HTTP_400_BAD_REQUEST
            )

        refund_ref = f"REFUND_{payment.order.id}_{hashlib.md5(f'{payment.id}_{reason}'.encode()).hexdigest()[:8].upper()}"
        payment.mark_refunded(refund_ref=refund_ref, refund_amount=refund_amount, reason=reason)

        return Response({
            'message': f"Payment of Rs. {payment.refund_amount} refunded successfully.",
            'refund_reference': payment.refund_reference,
            'payment_status': payment.status,
            'order_status': payment.order.status,
        }, status=status.HTTP_200_OK)
