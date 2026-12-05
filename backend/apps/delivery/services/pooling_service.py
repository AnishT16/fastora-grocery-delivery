import math
import uuid
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import User
from apps.inventory.services import confirm_stock_deduction, release_stock
from apps.orders.models import Order
from apps.payment.models import Payment
from ..models import DeliveryZone, DeliveryBatch, PooledOrder, DeliveryPartner, DeliveryEvent
from .slot_service import release_slot_capacity
from common.exceptions import InvalidBatchOperationError, DeliveryPartnerNotFoundError, OrderNotFoundError


def _calculate_distance(lat1, lng1, lat2, lng2):
    # Calculates Haversine distance between two coordinates in km
    lat1, lon1 = math.radians(lat1), math.radians(lng1)
    lat2, lon2 = math.radians(lat2), math.radians(lng2)
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    a = math.sin(dlat / 2)**2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2)**2
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return 6371.0 * c


def _nearest_neighbor_sort(orders, start_lat, start_lng):
    # Sorts orders sequentially by nearest delivery point
    remaining = list(orders)
    sorted_route = []
    current_lat = float(start_lat)
    current_lng = float(start_lng)

    while remaining:
        best_idx = 0
        min_dist = float('inf')

        for i, order in enumerate(remaining):
            addr = order.address_snapshot or {}
            o_lat = float(addr.get('latitude') or current_lat)
            o_lng = float(addr.get('longitude') or current_lng)

            dist = _calculate_distance(current_lat, current_lng, o_lat, o_lng)
            if dist < min_dist:
                min_dist = dist
                best_idx = i

        chosen_order = remaining.pop(best_idx)
        sorted_route.append(chosen_order)

        chosen_addr = chosen_order.address_snapshot or {}
        current_lat = float(chosen_addr.get('latitude') or current_lat)
        current_lng = float(chosen_addr.get('longitude') or current_lng)

    return sorted_route


def run_batch_matching(zone_id=None, slot_id=None):
    # Groups eligible pooled orders into batches by zone and slot
    eligible_orders = Order.objects.filter(
        delivery_option__in=['scheduled_pooled', 'SCHEDULED_POOLED'],
        status__in=[Order.STATUS_CONFIRMED, Order.STATUS_PACKING, Order.STATUS_READY],
        pooled_order__isnull=True
    ).select_related('delivery_zone', 'delivery_slot')

    if zone_id:
        eligible_orders = eligible_orders.filter(delivery_zone_id=zone_id)
    if slot_id:
        eligible_orders = eligible_orders.filter(delivery_slot_id=slot_id)

    if not eligible_orders.exists():
        return []

    grouped_orders = {}
    for order in eligible_orders:
        if not order.delivery_zone_id or not order.delivery_slot_id:
            continue
        key = (order.delivery_zone_id, order.delivery_slot_id)
        grouped_orders.setdefault(key, []).append(order)

    processed_batches = []

    for (curr_zone_id, curr_slot_id), orders_for_slot in grouped_orders.items():
        zone = DeliveryZone.objects.get(id=curr_zone_id)
        center_lat = float(zone.center_lat or 23.0365)
        center_lng = float(zone.center_lng or 72.5611)

        batches = list(DeliveryBatch.objects.filter(
            zone_id=curr_zone_id,
            slot_id=curr_slot_id,
            status=DeliveryBatch.STATUS_DRAFT
        ))

        active_batch = None
        for b in batches:
            if b.pooled_orders.count() < b.max_orders:
                active_batch = b
                break

        if not active_batch:
            active_batch = DeliveryBatch.objects.create(
                zone_id=curr_zone_id,
                slot_id=curr_slot_id,
                status=DeliveryBatch.STATUS_DRAFT,
                max_orders=15
            )

        with transaction.atomic():
            remaining_capacity = active_batch.max_orders - active_batch.pooled_orders.count()
            candidate_orders = orders_for_slot[:remaining_capacity]

            ordered_route = _nearest_neighbor_sort(candidate_orders, center_lat, center_lng)

            current_seq = active_batch.pooled_orders.count() + 1
            for order in ordered_route:
                PooledOrder.objects.create(
                    order=order,
                    batch=active_batch,
                    sequence=current_seq,
                    status=PooledOrder.STATUS_QUEUED
                )
                current_seq += 1

                if order.status == Order.STATUS_CONFIRMED:
                    order.status = Order.STATUS_PACKING
                    order.save(update_fields=['status', 'updated_at'])

        processed_batches.append(active_batch)

    return processed_batches


def release_batch(batch_id, delivery_partner_id):
    # Assigns partner and releases batch for delivery
    try:
        partner = User.objects.get(id=delivery_partner_id, role=User.ROLE_DELIVERY_PARTNER)
    except User.DoesNotExist:
        raise DeliveryPartnerNotFoundError(
            f"Delivery partner with User ID #{delivery_partner_id} not found or is not a delivery partner."
        )

    with transaction.atomic():
        try:
            batch = DeliveryBatch.objects.select_for_update().get(id=batch_id)
        except DeliveryBatch.DoesNotExist:
            raise InvalidBatchOperationError(f"Delivery batch #{batch_id} does not exist.")

        if batch.status not in [DeliveryBatch.STATUS_DRAFT, DeliveryBatch.STATUS_RELEASED]:
            raise InvalidBatchOperationError(
                f"Cannot release batch #{batch_id}: current status is '{batch.status}'."
            )

        if batch.pooled_orders.count() == 0:
            raise InvalidBatchOperationError(
                f"Cannot release batch #{batch_id}: no pooled orders in this batch."
            )

        batch.delivery_partner = partner
        batch.status = DeliveryBatch.STATUS_RELEASED
        batch.released_at = timezone.now()
        batch.save(update_fields=['delivery_partner', 'status', 'released_at', 'updated_at'])

        for pooled in batch.pooled_orders.select_related('order'):
            pooled.status = PooledOrder.STATUS_QUEUED
            pooled.save(update_fields=['status'])

            if pooled.order.status in [Order.STATUS_CONFIRMED, Order.STATUS_PACKING]:
                pooled.order.status = Order.STATUS_READY
                pooled.order.save(update_fields=['status', 'updated_at'])

        sync_partner_availability(partner)
        return batch


def sync_partner_availability(partner_user):
    """Keep DeliveryPartner.availability_status aligned with active batches or express deliveries."""
    if not partner_user:
        return None
    partner_profile = DeliveryPartner.objects.filter(user=partner_user).first()
    if not partner_profile or partner_profile.availability_status == DeliveryPartner.STATUS_OFFLINE:
        return partner_profile

    has_active_batch = DeliveryBatch.objects.filter(
        delivery_partner=partner_user,
        status__in=[DeliveryBatch.STATUS_RELEASED, DeliveryBatch.STATUS_IN_TRANSIT],
    ).exists()

    has_active_express = Order.objects.filter(
        delivery_option__in=[Order.DELIVERY_EXPRESS, 'EXPRESS'],
        status__in=[Order.STATUS_READY_FOR_POOLING, Order.STATUS_DISPATCHED],
        pricing_rule_snapshot__assigned_partner_id=partner_user.id,
    ).exists()

    target_status = DeliveryPartner.STATUS_BUSY if (has_active_batch or has_active_express) else DeliveryPartner.STATUS_AVAILABLE
    if partner_profile.availability_status != target_status:
        partner_profile.availability_status = target_status
        partner_profile.save(update_fields=['availability_status', 'updated_at'])
    return partner_profile


def assign_express_order(order_id, delivery_partner_id, actor=None):
    """Assign an express order to a delivery partner and mark it ready for pickup."""
    try:
        partner = User.objects.get(id=delivery_partner_id, role=User.ROLE_DELIVERY_PARTNER)
    except User.DoesNotExist:
        raise DeliveryPartnerNotFoundError(
            f"Delivery partner with User ID #{delivery_partner_id} not found or is not a delivery partner."
        )

    with transaction.atomic():
        try:
            order = Order.objects.select_for_update().get(id=order_id)
        except Order.DoesNotExist:
            raise OrderNotFoundError(f"Order #{order_id} does not exist.")

        if str(order.delivery_option).lower() != Order.DELIVERY_EXPRESS:
            raise InvalidBatchOperationError(
                f"Order #{order_id} is not an Express delivery order."
            )

        if order.status not in [Order.STATUS_CONFIRMED, Order.STATUS_PREPARING, Order.STATUS_READY_FOR_POOLING]:
            raise InvalidBatchOperationError(
                f"Cannot dispatch Express Order #{order_id}: current status is '{order.status}'."
            )

        snapshot = dict(order.pricing_rule_snapshot or {})
        snapshot['assigned_partner_id'] = partner.id
        snapshot['assigned_partner_username'] = partner.username
        order.pricing_rule_snapshot = snapshot
        order.status = Order.STATUS_READY_FOR_POOLING
        order.save(update_fields=['pricing_rule_snapshot', 'status', 'updated_at'])

        DeliveryEvent.objects.create(
            order=order,
            batch=None,
            status='EXPRESS_ASSIGNED',
            actor=actor,
            notes=f"Express order assigned to Delivery Partner {partner.username} (#{partner.id})"
        )

        sync_partner_availability(partner)
        return order


def _finalize_failed_order(order, notes=''):
    """Release reserved inventory, slot capacity, and update payment on delivery failure."""
    if order.status in [Order.STATUS_CANCELLED, Order.STATUS_DELIVERED]:
        return

    for item in order.items.select_related('product').all():
        release_stock(product_id=item.product_id, quantity=item.quantity)

    if order.delivery_slot_id:
        release_slot_capacity(order.delivery_slot_id)

    reason = notes or "Delivery attempt failed."
    order.status = Order.STATUS_CANCELLED
    order.cancellation_reason = reason

    if hasattr(order, 'payment') and order.payment:
        payment = order.payment
        if payment.status == Payment.STATUS_SUCCESS:
            refund_ref = f"REFUND_{order.id}_{uuid.uuid4().hex[:8].upper()}"
            payment.mark_refunded(refund_ref=refund_ref, reason=reason)
        elif payment.status in [Payment.STATUS_PENDING, Payment.STATUS_COD_PENDING]:
            payment.status = Payment.STATUS_FAILED
            payment.save(update_fields=['status', 'updated_at'])


def _finalize_delivered_order(order, actor_user):
    """Permanently deduct reserved inventory and mark COD payments collected."""
    if order.status != Order.STATUS_DELIVERED:
        for item in order.items.select_related('product').all():
            confirm_stock_deduction(product_id=item.product_id, quantity=item.quantity)

    order.status = Order.STATUS_DELIVERED

    if order.payment_method == Order.PAYMENT_METHOD_COD and hasattr(order, 'payment') and order.payment:
        order.payment.mark_cod_collected(collected_by=actor_user.username)


def update_delivery_order_status(order_id, actor_user, new_status, notes='', cur_lat=None, cur_lng=None):
    """Update delivery status for either a pooled batch order or an assigned express order."""
    with transaction.atomic():
        pooled_order = PooledOrder.objects.select_for_update().select_related(
            'order', 'batch'
        ).filter(order_id=order_id).first()

        if pooled_order:
            if not actor_user.is_staff and pooled_order.batch.delivery_partner != actor_user:
                raise InvalidBatchOperationError("You are not assigned to deliver this order.")

            order = Order.objects.select_for_update().get(id=order_id)
            if order.status in [Order.STATUS_CANCELLED, Order.STATUS_DELIVERED]:
                raise InvalidBatchOperationError(
                    f"Order #{order_id} is already {order.status} and cannot transition to {new_status}."
                )
            pooled_order.status = new_status

            if new_status == PooledOrder.STATUS_PICKED_UP:
                order.status = Order.STATUS_DISPATCHED
                pooled_order.batch.status = DeliveryBatch.STATUS_IN_TRANSIT
                pooled_order.batch.save(update_fields=['status', 'updated_at'])

            elif new_status == PooledOrder.STATUS_DELIVERED:
                pooled_order.delivered_at = timezone.now()
                _finalize_delivered_order(order, actor_user)

            elif new_status == PooledOrder.STATUS_FAILED:
                _finalize_failed_order(order, notes=notes)

            pooled_order.save(
                update_fields=['status', 'delivered_at'] if new_status == PooledOrder.STATUS_DELIVERED else ['status']
            )
            order.save(update_fields=['status', 'cancellation_reason', 'updated_at'])

            DeliveryEvent.objects.create(
                order=order,
                batch=pooled_order.batch,
                status=new_status,
                actor=actor_user,
                notes=notes
            )

            remaining = pooled_order.batch.pooled_orders.exclude(
                status__in=[PooledOrder.STATUS_DELIVERED, PooledOrder.STATUS_FAILED]
            ).count()
            if remaining == 0:
                pooled_order.batch.status = DeliveryBatch.STATUS_COMPLETED
                pooled_order.batch.save(update_fields=['status', 'updated_at'])

            partner_user = pooled_order.batch.delivery_partner or actor_user
            batch_status = pooled_order.batch.status
            pooled_status = pooled_order.status
        else:
            try:
                order = Order.objects.select_for_update().get(id=order_id)
            except Order.DoesNotExist:
                raise OrderNotFoundError(f"Order #{order_id} does not exist.")

            if str(order.delivery_option).lower() != Order.DELIVERY_EXPRESS:
                raise InvalidBatchOperationError(f"Order #{order_id} is not part of any pooled batch.")

            assigned_partner_id = (order.pricing_rule_snapshot or {}).get('assigned_partner_id')
            if not actor_user.is_staff and assigned_partner_id != actor_user.id:
                raise InvalidBatchOperationError("You are not assigned to deliver this express order.")

            if order.status in [Order.STATUS_CANCELLED, Order.STATUS_DELIVERED]:
                raise InvalidBatchOperationError(
                    f"Order #{order_id} is already {order.status} and cannot transition to {new_status}."
                )

            if new_status == PooledOrder.STATUS_PICKED_UP:
                order.status = Order.STATUS_DISPATCHED
            elif new_status == PooledOrder.STATUS_DELIVERED:
                _finalize_delivered_order(order, actor_user)
            elif new_status == PooledOrder.STATUS_FAILED:
                _finalize_failed_order(order, notes=notes)

            order.save(update_fields=['status', 'cancellation_reason', 'updated_at'])

            DeliveryEvent.objects.create(
                order=order,
                batch=None,
                status=new_status,
                actor=actor_user,
                notes=notes
            )

            partner_user = User.objects.filter(id=assigned_partner_id).first() if assigned_partner_id else actor_user
            batch_status = 'EXPRESS'
            pooled_status = new_status

        if cur_lat and cur_lng and hasattr(actor_user, 'delivery_partner_profile'):
            profile = actor_user.delivery_partner_profile
            profile.current_lat = cur_lat
            profile.current_lng = cur_lng
            profile.save(update_fields=['current_lat', 'current_lng', 'updated_at'])

        sync_partner_availability(partner_user)

        return {
            'order': order,
            'pooled_status': pooled_status,
            'batch_status': batch_status,
        }
