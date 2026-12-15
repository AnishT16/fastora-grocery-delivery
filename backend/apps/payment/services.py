from django.db import transaction
from rest_framework.exceptions import PermissionDenied

from .models import Payment, PaymentConfig
from apps.delivery.models import PooledOrder
from apps.orders.models import Order
from common.exceptions import FastoraException


class PaymentNotFoundError(FastoraException):
    default_detail = 'The payment record for this order does not exist.'
    default_code = 'payment_not_found'


class OrderNotFoundError(FastoraException):
    default_detail = 'The specified order was not found.'
    default_code = 'order_not_found'


def verify_online_payment(order_id, transaction_reference=None, payment_status='SUCCESS', raw_gateway_payload=None):
    # Updates payment record and confirms order on gateway verification
    with transaction.atomic():
        try:
            payment = Payment.objects.select_for_update().get(order_id=order_id)
        except Payment.DoesNotExist:
            raise PaymentNotFoundError(f"No payment record found for Order #{order_id}.")

        status_norm = str(payment_status).upper()
        if status_norm == 'SUCCESS':
            payment.mark_success(ref=transaction_reference, raw_response=raw_gateway_payload)
        else:
            payment.mark_failed(error_details=raw_gateway_payload or {'error': 'Transaction rejected by gateway.'})

        return payment


def is_privileged_cod_collector(user):
    """Return True if user is staff, superuser, or holds dispatcher/admin role."""
    return bool(
        user
        and getattr(user, 'is_authenticated', False)
        and (
            user.is_staff
            or user.is_superuser
            or (hasattr(user, 'is_dispatcher') and user.is_dispatcher())
        )
    )


def is_delivery_partner_assigned_to_order(order, user):
    """Return True if delivery partner user is assigned to the order's batch or express delivery."""
    if not user or not getattr(user, 'is_authenticated', False):
        return False
    if not (hasattr(user, 'is_delivery_partner') and user.is_delivery_partner()):
        return False

    pooled = PooledOrder.objects.select_related('batch').filter(order_id=order.id).first()
    if pooled:
        return pooled.batch.delivery_partner_id == user.id

    assigned_express_partner = (order.pricing_rule_snapshot or {}).get('assigned_partner_id')
    try:
        return assigned_express_partner is not None and int(assigned_express_partner) == user.id
    except (TypeError, ValueError):
        return False


def collect_cod_payment(order_id, delivery_partner_user):
    # Confirms cash collection by assigned delivery partner, dispatcher, or staff on doorstep delivery
    is_privileged = is_privileged_cod_collector(delivery_partner_user)
    is_partner = bool(
        delivery_partner_user
        and getattr(delivery_partner_user, 'is_authenticated', False)
        and hasattr(delivery_partner_user, 'is_delivery_partner')
        and delivery_partner_user.is_delivery_partner()
    )
    if not (is_privileged or is_partner):
        raise PermissionDenied("Only delivery partners, dispatchers, or staff can confirm COD collection.")

    with transaction.atomic():
        try:
            payment = Payment.objects.select_for_update().select_related('order').get(order_id=order_id)
        except Payment.DoesNotExist:
            raise PaymentNotFoundError(f"No payment record found for Order #{order_id}.")

        order = payment.order
        if not is_privileged and not is_delivery_partner_assigned_to_order(order, delivery_partner_user):
            raise PermissionDenied("You are not assigned to collect COD for this order.")

        if payment.payment_method != Payment.METHOD_COD:
            raise FastoraException(f"Order #{order_id} is not a Cash on Delivery order.")

        partner_name = getattr(delivery_partner_user, 'username', 'delivery_partner')
        payment.mark_cod_collected(collected_by=partner_name)

        if order.status in [Order.STATUS_DISPATCHED, 'in_transit']:
            order.status = Order.STATUS_DELIVERED
            order.save(update_fields=['status', 'updated_at'])

        return payment


def get_payment_options_for_checkout(zone=None, subtotal=None):
    # Evaluates COD eligibility based on zone and cart subtotal
    config = PaymentConfig.get_config()
    cod_allowed, reason = config.is_cod_allowed_for(zone=zone, subtotal=subtotal)

    return {
        'online_enabled': True,
        'cod_enabled': cod_allowed,
        'cod_restriction_reason': reason if not cod_allowed else "",
        'min_order_for_cod': float(config.min_order_for_cod),
        'max_order_for_cod': float(config.max_order_for_cod),
    }
