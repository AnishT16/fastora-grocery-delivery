from datetime import date, datetime, time
from decimal import Decimal

from django.db.models import Avg, Count, DecimalField, Exists, FloatField, OuterRef, Q, Sum
from django.db.models.functions import Coalesce
from django.utils import timezone

from apps.delivery.models import DeliveryBatch, DeliveryEvent, PooledOrder
from apps.orders.models import Order


def _parse_date(value, param_name):
    """Parse an ISO YYYY-MM-DD date string or date instance."""
    if value is None or value == '':
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return datetime.strptime(str(value).strip(), '%Y-%m-%d').date()
    except ValueError:
        raise ValueError(f"Invalid '{param_name}' date format. Expected YYYY-MM-DD.")


def get_analytics_report(start_date=None, end_date=None):
    """Compute operational and delivery-economics KPIs using ORM aggregations."""
    parsed_start = _parse_date(start_date, 'start_date')
    parsed_end = _parse_date(end_date, 'end_date')

    if parsed_start and parsed_end and parsed_start > parsed_end:
        raise ValueError("'start_date' cannot be after 'end_date'.")

    tz = timezone.get_current_timezone()
    start_dt = timezone.make_aware(datetime.combine(parsed_start, time.min), tz) if parsed_start else None
    end_dt = timezone.make_aware(datetime.combine(parsed_end, time.max), tz) if parsed_end else None

    orders_qs = Order.objects.all()
    batches_qs = DeliveryBatch.objects.filter(
        status__in=[
            DeliveryBatch.STATUS_RELEASED,
            DeliveryBatch.STATUS_IN_TRANSIT,
            DeliveryBatch.STATUS_COMPLETED,
        ]
    )

    if start_dt:
        orders_qs = orders_qs.filter(created_at__gte=start_dt)
        batches_qs = batches_qs.filter(created_at__gte=start_dt)
    if end_dt:
        orders_qs = orders_qs.filter(created_at__lte=end_dt)
        batches_qs = batches_qs.filter(created_at__lte=end_dt)

    pooled_q = Q(delivery_option__in=[Order.DELIVERY_SCHEDULED_POOLED, 'SCHEDULED_POOLED'])
    express_q = Q(delivery_option__in=[Order.DELIVERY_EXPRESS, 'EXPRESS'])
    revenue_eligible_q = ~Q(status__in=[Order.STATUS_CANCELLED, Order.STATUS_PENDING_PAYMENT])

    order_stats = orders_qs.aggregate(
        total_orders=Count('id'),
        delivered_orders=Count('id', filter=Q(status=Order.STATUS_DELIVERED)),
        cancelled_orders=Count('id', filter=Q(status=Order.STATUS_CANCELLED)),
        pooled_orders=Count('id', filter=pooled_q),
        express_orders=Count('id', filter=express_q),
        total_revenue=Coalesce(
            Sum('total', filter=revenue_eligible_q),
            Decimal('0.00'),
            output_field=DecimalField(max_digits=12, decimal_places=2),
        ),
        total_delivery_fees_collected=Coalesce(
            Sum('delivery_fee', filter=revenue_eligible_q),
            Decimal('0.00'),
            output_field=DecimalField(max_digits=12, decimal_places=2),
        ),
        avg_fee_overall=Coalesce(
            Avg('delivery_fee', filter=revenue_eligible_q),
            0.0,
            output_field=FloatField(),
        ),
        avg_fee_express=Coalesce(
            Avg('delivery_fee', filter=revenue_eligible_q & express_q),
            0.0,
            output_field=FloatField(),
        ),
        avg_fee_pooled=Coalesce(
            Avg('delivery_fee', filter=revenue_eligible_q & pooled_q),
            0.0,
            output_field=FloatField(),
        ),
    )

    failed_event_subquery = DeliveryEvent.objects.filter(
        order_id=OuterRef('pk'),
        status=PooledOrder.STATUS_FAILED,
    )
    failed_pooled_subquery = PooledOrder.objects.filter(
        order_id=OuterRef('pk'),
        status=PooledOrder.STATUS_FAILED,
    )
    failed_orders = orders_qs.filter(
        Exists(failed_event_subquery) | Exists(failed_pooled_subquery)
    ).count()

    batch_stats = batches_qs.annotate(
        orders_in_batch=Count('pooled_orders')
    ).aggregate(
        total_released_or_completed_batches=Count('id'),
        average_orders_per_batch=Coalesce(
            Avg('orders_in_batch'),
            0.0,
            output_field=FloatField(),
        ),
    )

    total_orders = order_stats['total_orders'] or 0
    delivered_orders = order_stats['delivered_orders'] or 0
    cancelled_orders = order_stats['cancelled_orders'] or 0
    pooled_orders = order_stats['pooled_orders'] or 0
    express_orders = order_stats['express_orders'] or 0

    cancellation_rate = round((cancelled_orders / total_orders) * 100, 2) if total_orders > 0 else 0.0
    pooled_order_rate = round((pooled_orders / total_orders) * 100, 2) if total_orders > 0 else 0.0
    express_order_rate = round((express_orders / total_orders) * 100, 2) if total_orders > 0 else 0.0

    avg_express_fee = round(float(order_stats['avg_fee_express'] or 0.0), 2)
    avg_pooled_fee = round(float(order_stats['avg_fee_pooled'] or 0.0), 2)
    avg_overall_fee = round(float(order_stats['avg_fee_overall'] or 0.0), 2)

    return {
        'filters': {
            'start_date': parsed_start.isoformat() if parsed_start else None,
            'end_date': parsed_end.isoformat() if parsed_end else None,
        },
        'total_orders': total_orders,
        'delivered_orders': delivered_orders,
        'cancelled_orders': cancelled_orders,
        'failed_orders': failed_orders,
        'cancellation_rate': cancellation_rate,
        'pooled_order_rate': pooled_order_rate,
        'express_order_rate': express_order_rate,
        'pooled_orders_count': pooled_orders,
        'express_orders_count': express_orders,
        'average_orders_per_batch': round(float(batch_stats['average_orders_per_batch'] or 0.0), 2),
        'total_batches_evaluated': batch_stats['total_released_or_completed_batches'] or 0,
        'total_revenue': float(order_stats['total_revenue'] or Decimal('0.00')),
        'total_delivery_fees_collected': float(order_stats['total_delivery_fees_collected'] or Decimal('0.00')),
        'average_delivery_fee_per_order': {
            'overall': avg_overall_fee,
            'express': avg_express_fee,
            'scheduled_pooled': avg_pooled_fee,
        },
    }
