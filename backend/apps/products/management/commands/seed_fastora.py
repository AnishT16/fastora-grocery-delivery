import os
import urllib.request
from django.conf import settings
from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from datetime import timedelta, time
from decimal import Decimal

from apps.accounts.models import Address, User
from apps.products.models import Category, Product
from apps.inventory.models import Inventory
from apps.delivery.models import (
    DeliveryBatch,
    DeliveryFeeRule,
    DeliveryPartner,
    DeliverySlot,
    DeliveryZone,
    PooledOrder,
)
from apps.orders.models import Order, OrderItem
from apps.payment.models import Payment


class Command(BaseCommand):
    help = 'Seeds initial Fastora categories, products, inventory, zones, slots, fee rules, and admin'

    def handle(self, *args, **options):
        self.stdout.write("Seeding Fastora data...")

        # 1. Admin Superuser
        admin_user = User.objects.filter(username='admin').first()
        if admin_user is None:
            admin_password = os.environ.get('SEED_ADMIN_PASSWORD', '').strip()
            if not admin_password:
                if settings.DEBUG:
                    admin_password = 'admin123'
                else:
                    raise CommandError(
                        "SEED_ADMIN_PASSWORD environment variable must be set when DEBUG is False."
                    )
            admin_user = User.objects.create_superuser(
                username='admin',
                email='admin@fastora.local',
                password=admin_password,
                role=User.ROLE_ADMIN,
            )
            self.stdout.write(self.style.SUCCESS("Created admin user 'admin'"))

        # 2. Categories
        categories_data = [
            {'name': 'Groceries & Kitchen', 'slug': 'groceries', 'icon': '🛒', 'desc': 'Daily grocery essentials, staples, dairy & kitchen supplies'},
            {'name': 'Fruits & Vegetables', 'slug': 'fruits', 'icon': '🍎', 'desc': 'Fresh farm-picked fruits and green vegetables'},
            {'name': 'Meat & Seafood', 'slug': 'meat', 'icon': '🍗', 'desc': 'Fresh cut chicken, mutton, fish and prawns'},
            {'name': 'Pharmacy & Wellness', 'slug': 'pharmacy', 'icon': '💊', 'desc': 'Over the counter medicines, supplements and first aid'},
            {'name': 'Electronics & Gadgets', 'slug': 'electronics', 'icon': '🎧', 'desc': 'Headphones, cables, power banks and accessories'},
            {'name': 'Beauty & Personal Care', 'slug': 'beauty', 'icon': '🧴', 'desc': 'Skincare, haircare, cosmetics and hygiene'},
            {'name': 'Baby & Kids', 'slug': 'kids', 'icon': '🧸', 'desc': 'Baby diapers, kids toys, food and stationery'},
            {'name': 'Gifts & Flowers', 'slug': 'gifting', 'icon': '🎁', 'desc': 'Chocolates, gift hampers, bouquets and greetings'},
        ]

        cat_objs = {}
        for c in categories_data:
            cat, _ = Category.objects.get_or_create(
                slug=c['slug'],
                defaults={'name': c['name'], 'icon': c['icon'], 'description': c['desc']}
            )
            cat_objs[c['slug']] = cat

        # 3. Products & Inventory
        products_data = [
            # Groceries
            {
                'cat': 'groceries',
                'name': 'Amul Taaza Homogenised Toned Milk',
                'unit': '1 L',
                'price': 54.00,
                'disc': 52.00,
                'qty': 50,
                'img': 'https://images.unsplash.com/photo-1550583724-b2692b85b150?auto=format&fit=crop&w=600&q=80'
            },
            {
                'cat': 'groceries',
                'name': 'Aashirvaad Superior MP Sharbati Atta',
                'unit': '5 Kg',
                'price': 285.00,
                'disc': 260.00,
                'qty': 30,
                'img': 'https://images.unsplash.com/photo-1574323347407-f5e1ad6d020b?auto=format&fit=crop&w=600&q=80'
            },
            {
                'cat': 'groceries',
                'name': 'Tata Salt Vacuum Evaporated Iodised',
                'unit': '1 Kg',
                'price': 28.00,
                'disc': 26.00,
                'qty': 100,
                'img': 'https://images.unsplash.com/photo-1518110925495-5fe2fda0442c?auto=format&fit=crop&w=600&q=80'
            },
            {
                'cat': 'groceries',
                'name': 'Fortune Sunlite Refined Sunflower Oil',
                'unit': '1 L',
                'price': 145.00,
                'disc': 135.00,
                'qty': 40,
                'img': 'https://images.unsplash.com/photo-1474979266404-7eaacbcd87c5?auto=format&fit=crop&w=600&q=80'
            },
            {
                'cat': 'groceries',
                'name': 'Amul Butter - Pasteurised',
                'unit': '500 g',
                'price': 275.00,
                'disc': 265.00,
                'qty': 35,
                'img': 'https://images.unsplash.com/photo-1589985270826-4b7bb135bc9d?auto=format&fit=crop&w=600&q=80'
            },
            {
                'cat': 'groceries',
                'name': 'Brown Bread Multi-Grain',
                'unit': '400 g',
                'price': 55.00,
                'disc': 50.00,
                'qty': 25,
                'img': 'https://images.unsplash.com/photo-1509440159596-0249088772ff?auto=format&fit=crop&w=600&q=80'
            },

            # Fruits & Vegetables
            {
                'cat': 'fruits',
                'name': 'Fresh Royal Gala Apples',
                'unit': '1 Kg (approx 4-5 pcs)',
                'price': 180.00,
                'disc': 165.00,
                'qty': 45,
                'img': 'https://images.unsplash.com/photo-1560806887-1e4cd0b6cbd6?auto=format&fit=crop&w=600&q=80'
            },
            {
                'cat': 'fruits',
                'name': 'Robusta Fresh Bananas',
                'unit': '1 Dozen (12 pcs)',
                'price': 60.00,
                'disc': 50.00,
                'qty': 60,
                'img': 'https://images.unsplash.com/photo-1571771894821-ce9b6c11b08e?auto=format&fit=crop&w=600&q=80'
            },
            {
                'cat': 'fruits',
                'name': 'Hybrid Red Tomatoes',
                'unit': '1 Kg',
                'price': 40.00,
                'disc': 35.00,
                'qty': 80,
                'img': 'https://images.unsplash.com/photo-1592924357228-91a4daadcfea?auto=format&fit=crop&w=600&q=80'
            },
            {
                'cat': 'fruits',
                'name': 'New Crop Fresh Potatoes',
                'unit': '1 Kg',
                'price': 35.00,
                'disc': 30.00,
                'qty': 100,
                'img': 'https://images.unsplash.com/photo-1518977676601-b53f82aba655?auto=format&fit=crop&w=600&q=80'
            },
            {
                'cat': 'fruits',
                'name': 'Fresh Red Onions',
                'unit': '1 Kg',
                'price': 45.00,
                'disc': 40.00,
                'qty': 90,
                'img': 'https://images.unsplash.com/photo-1618512496248-a07fe83aa8cb?auto=format&fit=crop&w=600&q=80'
            },

            # Pharmacy
            {
                'cat': 'pharmacy',
                'name': 'Dolo 650 Paracetamol Tablets',
                'unit': '15 Tablets Strip',
                'price': 34.00,
                'disc': 30.00,
                'qty': 70,
                'img': 'https://images.unsplash.com/photo-1584308666744-24d5c474f2ae?auto=format&fit=crop&w=600&q=80'
            },
            {
                'cat': 'pharmacy',
                'name': 'Dettol Antiseptic Liquid',
                'unit': '250 ml',
                'price': 135.00,
                'disc': 125.00,
                'qty': 30,
                'img': 'https://images.unsplash.com/photo-1584744982491-665216d95f8b?auto=format&fit=crop&w=600&q=80'
            },
            {
                'cat': 'pharmacy',
                'name': 'Band-Aid Spot Adhesive Bandages',
                'unit': '20 Strips Pack',
                'price': 50.00,
                'disc': 45.00,
                'qty': 50,
                'img': 'https://images.unsplash.com/photo-1603398938378-e54eab446dde?auto=format&fit=crop&w=600&q=80'
            },

            # Electronics
            {
                'cat': 'electronics',
                'name': 'boAt Bassheads 100 Wired Earphones',
                'unit': '1 Unit',
                'price': 399.00,
                'disc': 349.00,
                'qty': 20,
                'img': 'https://images.unsplash.com/photo-1505740420928-5e560c06d30e?auto=format&fit=crop&w=600&q=80'
            },
            {
                'cat': 'electronics',
                'name': 'Fastora Type-C Braided Cable 65W',
                'unit': '1.2 Meter',
                'price': 199.00,
                'disc': 149.00,
                'qty': 40,
                'img': 'https://images.unsplash.com/photo-1583863788434-e58a36330cf0?auto=format&fit=crop&w=600&q=80'
            },

            # Beauty
            {
                'cat': 'beauty',
                'name': 'Himalaya Purifying Neem Face Wash',
                'unit': '150 ml',
                'price': 165.00,
                'disc': 145.00,
                'qty': 35,
                'img': 'https://images.unsplash.com/photo-1556228720-195a672e8a03?auto=format&fit=crop&w=600&q=80'
            },
            {
                'cat': 'beauty',
                'name': 'Dove Deep Moisture Body Wash',
                'unit': '200 ml',
                'price': 190.00,
                'disc': 170.00,
                'qty': 25,
                'img': 'https://images.unsplash.com/photo-1571781926291-c477ebfd024b?auto=format&fit=crop&w=600&q=80'
            },

            # Kids
            {
                'cat': 'kids',
                'name': 'Pampers All Round Protection Diapers M',
                'unit': '32 Pants',
                'price': 499.00,
                'disc': 449.00,
                'qty': 15,
                'img': 'https://images.unsplash.com/photo-1522771739844-6a9f6d5f14af?auto=format&fit=crop&w=600&q=80'
            },
            {
                'cat': 'kids',
                'name': 'Faber-Castell Wax Crayons',
                'unit': '24 Shades Pack',
                'price': 90.00,
                'disc': 80.00,
                'qty': 30,
                'img': 'https://images.unsplash.com/photo-1513364776144-60967b0f800f?auto=format&fit=crop&w=600&q=80'
            },

            # Gifting
            {
                'cat': 'gifting',
                'name': 'Cadbury Celebrations Rich Dry Fruit Box',
                'unit': '177 g Box',
                'price': 250.00,
                'disc': 225.00,
                'qty': 25,
                'img': 'https://images.unsplash.com/photo-1549007994-cb92caebd54b?auto=format&fit=crop&w=600&q=80'
            },
        ]

        media_products_dir = settings.MEDIA_ROOT / 'products'
        os.makedirs(media_products_dir, exist_ok=True)

        for p in products_data:
            cat = cat_objs[p['cat']]
            prod, _ = Product.objects.update_or_create(
                name=p['name'],
                defaults={
                    'category': cat,
                    'unit': p['unit'],
                    'image_url': p.get('img', ''),
                    'description': f"Premium quality {p['name']} delivered fresh to your doorstep.",
                }
            )

            # Check if local image exists or needs to be set/uploaded
            local_filename = f"{prod.slug}.jpg"
            local_path = media_products_dir / local_filename
            if getattr(settings, 'USE_CLOUDINARY_MEDIA', False):
                if not prod.image or not str(prod.image.name).startswith('media/'):
                    image_bytes = None
                    if local_path.exists():
                        image_bytes = local_path.read_bytes()
                    elif p.get('img'):
                        try:
                            req = urllib.request.Request(p['img'], headers={'User-Agent': 'Mozilla/5.0'})
                            with urllib.request.urlopen(req, timeout=8) as r:
                                image_bytes = r.read()
                        except Exception:
                            image_bytes = None
                    if image_bytes:
                        prod.image.save(local_filename, ContentFile(image_bytes), save=True)
            elif local_path.exists():
                prod.image = f"products/{local_filename}"
                prod.save(update_fields=['image'])
            elif p.get('img'):
                try:
                    req = urllib.request.Request(p['img'], headers={'User-Agent': 'Mozilla/5.0'})
                    with urllib.request.urlopen(req, timeout=8) as r:
                        with open(local_path, 'wb') as f:
                            f.write(r.read())
                    prod.image = f"products/{local_filename}"
                    prod.save(update_fields=['image'])
                except Exception:
                    pass
            # Create or update Inventory
            inv, _ = Inventory.objects.update_or_create(
                product=prod,
                defaults={
                    'location_id': 'DARK_STORE_01',
                    'quantity_available': p['qty'],
                    'reserved_quantity': 0,
                    'price': Decimal(str(p['disc'] if p.get('disc') else p['price'])),
                    'status': Inventory.STATUS_IN_STOCK,
                }
            )

        self.stdout.write(self.style.SUCCESS(f"Seeded {len(products_data)} products and inventory records."))

        # 4. Delivery Zones in Pune
        pune_zones_data = [
            {
                'name': 'Pune West - Kothrud & Deccan Hub',
                'postal_codes': ['411038', '411004', '411052', '411058', '411029', '411005'],
                'center_lat': Decimal('18.507400'),
                'center_lng': Decimal('73.807700'),
                'radius_km': Decimal('6.00'),
            },
            {
                'name': 'Pune East - Viman Nagar & Kharadi Hub',
                'postal_codes': ['411014', '411006', '411032', '411011'],
                'center_lat': Decimal('18.567900'),
                'center_lng': Decimal('73.914300'),
                'radius_km': Decimal('6.00'),
            },
            {
                'name': 'Pune North-West - Baner & Wakad Hub',
                'postal_codes': ['411045', '411057', '411033', '411027'],
                'center_lat': Decimal('18.559000'),
                'center_lng': Decimal('73.786800'),
                'radius_km': Decimal('7.00'),
            },
        ]

        active_zones = []
        for zd in pune_zones_data:
            z, _ = DeliveryZone.objects.update_or_create(
                name=zd['name'],
                defaults={
                    'postal_codes': zd['postal_codes'],
                    'center_lat': zd['center_lat'],
                    'center_lng': zd['center_lng'],
                    'radius_km': zd['radius_km'],
                    'is_active': True
                }
            )
            active_zones.append(z)
            self.stdout.write(self.style.SUCCESS(f"Delivery Zone ready: {z.name}"))

        # Clean up legacy non-Pune zones
        DeliveryZone.objects.exclude(name__startswith='Pune').delete()

        # 5. Delivery Slots (Today & Tomorrow for all Pune Zones)
        today = timezone.localdate()
        # Close past date slots
        DeliverySlot.objects.filter(date__lt=today).update(status=DeliverySlot.STATUS_CLOSED)
        for zone in active_zones:
            for day_offset in [0, 1]:
                slot_date = today + timedelta(days=day_offset)
                for start_hour in range(7, 22):
                    start_t = time(start_hour, 0)
                    end_t = time(start_hour + 1, 0)
                    slot_start_dt = timezone.make_aware(
                        timezone.datetime.combine(slot_date, start_t),
                        timezone.get_current_timezone()
                    )
                    cutoff_dt = slot_start_dt - timedelta(minutes=15)
                    DeliverySlot.objects.get_or_create(
                        zone=zone,
                        date=slot_date,
                        start_time=start_t,
                        end_time=end_t,
                        defaults={
                            'max_capacity': 15,
                            'current_bookings': 0,
                            'cutoff_time': cutoff_dt,
                            'status': DeliverySlot.STATUS_OPEN
                        }
                    )

            # 6. Delivery Fee Rules (Express vs Scheduled Pooled)
            DeliveryFeeRule.objects.update_or_create(
                zone=zone,
                delivery_option=DeliveryFeeRule.OPTION_EXPRESS,
                defaults={
                    'base_fee': Decimal('35.00'),
                    'min_order_for_discount': Decimal('499.00'),
                    'per_km_fee': Decimal('6.00'),
                    'pooled_discount_amount': Decimal('0.00'),
                    'is_active': True
                }
            )
            DeliveryFeeRule.objects.update_or_create(
                zone=zone,
                delivery_option=DeliveryFeeRule.OPTION_SCHEDULED_POOLED,
                defaults={
                    'base_fee': Decimal('25.00'),
                    'min_order_for_discount': Decimal('349.00'),
                    'per_km_fee': Decimal('3.00'),
                    'pooled_discount_amount': Decimal('15.00'),
                    'is_active': True
                }
            )

        self.stdout.write(self.style.SUCCESS("Configured Slots and Smart Fee Rules for Pune Hubs."))
        self.stdout.write(self.style.SUCCESS("Configured Smart Delivery Fee Rules (Express + Pooled)."))

        # 7. Portfolio Demo Accounts (idempotent)
        demo_accounts = [
            {
                'username': 'demo_customer',
                'email': 'demo_customer@fastora.local',
                'role': User.ROLE_CUSTOMER,
                'phone': '9876543210',
            },
            {
                'username': 'demo_dispatcher',
                'email': 'demo_dispatcher@fastora.local',
                'role': User.ROLE_DISPATCHER,
                'phone': '9876543211',
            },
            {
                'username': 'demo_rider',
                'email': 'demo_rider@fastora.local',
                'role': User.ROLE_DELIVERY_PARTNER,
                'phone': '9876543212',
            },
        ]
        demo_users = {}
        for acc in demo_accounts:
            user_obj, created_demo = User.objects.get_or_create(
                username=acc['username'],
                defaults={
                    'email': acc['email'],
                    'role': acc['role'],
                    'phone': acc['phone'],
                }
            )
            if created_demo or not user_obj.has_usable_password():
                user_obj.set_password('Demo@1234')
                user_obj.save()
            demo_users[acc['username']] = user_obj

        demo_customer = demo_users['demo_customer']
        demo_rider = demo_users['demo_rider']

        primary_zone = active_zones[0]
        Address.objects.get_or_create(
            customer=demo_customer,
            title='Demo Home',
            defaults={
                'street_address': 'Flat 302, Green Valley, Paud Road, Kothrud',
                'city': 'Pune',
                'state': 'Maharashtra',
                'postal_code': '411038',
                'latitude': Decimal('18.508500'),
                'longitude': Decimal('73.811000'),
                'delivery_zone': primary_zone,
                'is_default': True,
            }
        )
        DeliveryPartner.objects.get_or_create(
            user=demo_rider,
            defaults={
                'availability_status': DeliveryPartner.STATUS_AVAILABLE,
                'vehicle_type': 'Electric Scooter',
                'current_lat': Decimal('18.507400'),
                'current_lng': Decimal('73.807700'),
            }
        )
        self.stdout.write(self.style.SUCCESS("Seeded portfolio demo accounts (demo_customer, demo_dispatcher, demo_rider)."))

        # 8. Sample DRAFT Pooled Batch & Orders for Dispatcher Console
        if not DeliveryBatch.objects.filter(status=DeliveryBatch.STATUS_DRAFT).exists():
            sample_slot = (
                DeliverySlot.objects.filter(zone=primary_zone, status=DeliverySlot.STATUS_OPEN)
                .order_by('date', 'start_time')
                .first()
                or DeliverySlot.objects.filter(zone=primary_zone).order_by('-date', 'start_time').first()
            )
            sample_products = list(Product.objects.select_related('inventory').order_by('id')[:2])
            if sample_slot and sample_products:
                draft_batch = DeliveryBatch.objects.create(
                    zone=primary_zone,
                    slot=sample_slot,
                    status=DeliveryBatch.STATUS_DRAFT,
                    max_orders=15,
                )
                sample_stops = [
                    {
                        'street_address': 'Flat 302, Green Valley, Kothrud',
                        'postal_code': '411038',
                        'latitude': 18.5085,
                        'longitude': 73.8110,
                    },
                    {
                        'street_address': 'Bungalow 14, Ideal Colony, Paud Road',
                        'postal_code': '411038',
                        'latitude': 18.5122,
                        'longitude': 73.8165,
                    },
                ]
                for idx, stop in enumerate(sample_stops, start=1):
                    prod = sample_products[(idx - 1) % len(sample_products)]
                    unit_price = prod.inventory.price if hasattr(prod, 'inventory') else Decimal('50.00')
                    qty = 2
                    subtotal = unit_price * qty
                    delivery_fee = Decimal('10.00')
                    total = subtotal + delivery_fee
                    order = Order.objects.create(
                        customer=demo_customer,
                        subtotal=subtotal,
                        delivery_fee=delivery_fee,
                        discount_amount=Decimal('15.00'),
                        total=total,
                        delivery_option=Order.DELIVERY_SCHEDULED_POOLED,
                        payment_method=Order.PAYMENT_METHOD_COD,
                        delivery_zone=primary_zone,
                        delivery_slot=sample_slot,
                        address_snapshot={
                            'title': f'Demo Stop {idx}',
                            'street_address': stop['street_address'],
                            'city': 'Pune',
                            'state': 'Maharashtra',
                            'postal_code': stop['postal_code'],
                            'latitude': stop['latitude'],
                            'longitude': stop['longitude'],
                        },
                        pricing_rule_snapshot={'delivery_option': 'SCHEDULED_POOLED', 'final_fee': 10.0},
                        status=Order.STATUS_PACKING,
                    )
                    OrderItem.objects.create(
                        order=order,
                        product=prod,
                        product_name_snapshot=prod.name,
                        unit_snapshot=prod.unit,
                        quantity=qty,
                        unit_price_snapshot=unit_price,
                        total_price=subtotal,
                    )
                    Payment.objects.create(
                        order=order,
                        payment_method=Payment.METHOD_COD,
                        transaction_reference=f"COD_SEED_{order.id}",
                        amount=total,
                        status=Payment.STATUS_COD_PENDING,
                    )
                    PooledOrder.objects.create(
                        order=order,
                        batch=draft_batch,
                        sequence=idx,
                        status=PooledOrder.STATUS_QUEUED,
                    )
                self.stdout.write(self.style.SUCCESS(f"Created sample DRAFT batch #{draft_batch.id} with 2 pooled orders."))

        self.stdout.write(self.style.SUCCESS("All Fastora seed data created successfully!"))

