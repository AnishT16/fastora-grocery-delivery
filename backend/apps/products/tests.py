import os
from pathlib import Path
import tempfile
from decimal import Decimal
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from rest_framework import status
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.delivery.models import DeliveryBatch, DeliveryPartner
from apps.inventory.models import Inventory
from apps.orders.models import Order
from apps.products.models import Category, Product
from apps.products.serializers import ProductSerializer


class ProductCatalogAndStorefrontTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.groceries = Category.objects.create(name='Groceries', slug='groceries', icon='🛒')
        self.fruits = Category.objects.create(name='Fruits', slug='fruits', icon='🍎')

        self.milk = Product.objects.create(
            category=self.groceries,
            name='Fresh Farm Milk',
            unit='1 L',
            image_url='https://example.com/milk.jpg',
        )
        Inventory.objects.create(product=self.milk, quantity_available=12, price=Decimal('65.00'))

        self.apple = Product.objects.create(
            category=self.fruits,
            name='Shimla Apples',
            unit='1 Kg',
        )
        Inventory.objects.create(product=self.apple, quantity_available=0, price=Decimal('180.00'))

    def test_product_api_filters_and_search(self):
        res_all = self.client.get('/api/products/')
        self.assertEqual(res_all.status_code, status.HTTP_200_OK)
        self.assertEqual(len(res_all.data), 2)

        res_cat = self.client.get('/api/products/?category=groceries')
        self.assertEqual(res_cat.status_code, status.HTTP_200_OK)
        self.assertEqual(len(res_cat.data), 1)
        self.assertEqual(res_cat.data[0]['name'], 'Fresh Farm Milk')

        res_stock = self.client.get('/api/products/?in_stock=true')
        self.assertEqual(res_stock.status_code, status.HTTP_200_OK)
        self.assertEqual(len(res_stock.data), 1)

        res_search = self.client.get('/api/products/?q=Shimla')
        self.assertEqual(res_search.status_code, status.HTTP_200_OK)
        self.assertEqual(len(res_search.data), 1)

    def test_storefront_pages_render(self):
        self.assertEqual(self.client.get('/').status_code, 200)
        self.assertEqual(self.client.get('/category/groceries/').status_code, 200)
        self.assertEqual(self.client.get(f'/product/{self.milk.id}/').status_code, 200)
        res_search = self.client.get('/search/?q=Milk')
        self.assertEqual(res_search.status_code, 200)
        self.assertContains(res_search, 'Fresh Farm Milk')
        self.assertContains(res_search, 'https://example.com/milk.jpg')
        self.assertContains(res_search, 'handleProductImageError(this)')

        res_home = self.client.get('/')
        self.assertContains(res_home, 'https://example.com/milk.jpg')
        res_cat = self.client.get('/category/groceries/')
        self.assertContains(res_cat, 'https://example.com/milk.jpg')
        res_detail = self.client.get(f'/product/{self.milk.id}/')
        self.assertContains(res_detail, 'https://example.com/milk.jpg')

    @override_settings(DEBUG=False)
    def test_seed_fastora_requires_seed_admin_password_when_debug_false(self):
        with patch.dict(os.environ, {'SEED_ADMIN_PASSWORD': ''}, clear=False):
            with self.assertRaises(CommandError):
                call_command('seed_fastora')
        self.assertFalse(User.objects.filter(username='admin').exists())

    @override_settings(USE_CLOUDINARY_MEDIA=False)
    @patch('apps.products.management.commands.seed_fastora.urllib.request.urlopen')
    def test_seed_fastora_creates_demo_accounts_and_draft_batch_idempotently(self, _mock_urlopen):
        with patch.dict(os.environ, {'SEED_ADMIN_PASSWORD': 'SeedAdmin@1234'}, clear=False):
            call_command('seed_fastora')
            call_command('seed_fastora')

        for uname, role in [
            ('demo_customer', User.ROLE_CUSTOMER),
            ('demo_dispatcher', User.ROLE_DISPATCHER),
            ('demo_rider', User.ROLE_DELIVERY_PARTNER),
        ]:
            user = User.objects.get(username=uname)
            self.assertEqual(user.role, role)
            self.assertTrue(user.check_password('Demo@1234'))

        self.assertTrue(DeliveryPartner.objects.filter(user__username='demo_rider').exists())
        draft_batches = DeliveryBatch.objects.filter(status=DeliveryBatch.STATUS_DRAFT)
        self.assertEqual(draft_batches.count(), 1)
        self.assertEqual(draft_batches.first().pooled_orders.count(), 2)
        self.assertEqual(Order.objects.filter(customer__username='demo_customer').count(), 2)

    @override_settings(USE_CLOUDINARY_MEDIA=True, DEBUG=True)
    def test_display_image_url_resolves_legacy_local_path_under_cloudinary(self):
        with tempfile.TemporaryDirectory() as tmp_media:
            local_file = Path(tmp_media) / 'products' / 'local-item.jpg'
            local_file.parent.mkdir(parents=True, exist_ok=True)
            local_file.write_bytes(b'fake-jpg')

            with override_settings(MEDIA_ROOT=Path(tmp_media), MEDIA_URL='/media/'):
                prod_with_file = Product.objects.create(
                    category=self.groceries,
                    name='Local File Item',
                    unit='1 pc',
                    image='products/local-item.jpg',
                    image_url='https://example.com/local-fallback.jpg',
                )
                self.assertEqual(prod_with_file.display_image_url, '/media/products/local-item.jpg')

                prod_missing_file = Product.objects.create(
                    category=self.groceries,
                    name='Missing File Item',
                    unit='1 pc',
                    image='products/does-not-exist.jpg',
                    image_url='https://example.com/remote-fallback.jpg',
                )
                self.assertEqual(
                    prod_missing_file.display_image_url,
                    'https://example.com/remote-fallback.jpg',
                )
                serialized = ProductSerializer(prod_missing_file).data
                self.assertEqual(serialized['display_image_url'], 'https://example.com/remote-fallback.jpg')
                self.assertEqual(serialized['image'], 'https://example.com/remote-fallback.jpg')

    @override_settings(USE_CLOUDINARY_MEDIA=False, CLOUDINARY_CLOUD_NAME='demo-cloud', DEBUG=False)
    def test_display_image_url_resolves_cloudinary_id_and_ephemeral_fallback(self):
        prod_cld = Product.objects.create(
            category=self.groceries,
            name='Cloudinary Public Id Item',
            unit='1 pc',
            image='media/products/sample_abc123',
            image_url='https://example.com/cld-fallback.jpg',
        )
        self.assertEqual(
            prod_cld.display_image_url,
            'https://res.cloudinary.com/demo-cloud/image/upload/v1/media/products/sample_abc123',
        )

        with override_settings(CLOUDINARY_CLOUD_NAME=''):
            self.assertEqual(prod_cld.display_image_url, 'https://example.com/cld-fallback.jpg')

        prod_ephemeral = Product.objects.create(
            category=self.groceries,
            name='Ephemeral Disk Item',
            unit='1 pc',
            image='products/ephemeral-only.jpg',
            image_url='https://example.com/ephemeral-fallback.jpg',
        )
        self.assertEqual(prod_ephemeral.display_image_url, 'https://example.com/ephemeral-fallback.jpg')

    @override_settings(USE_CLOUDINARY_MEDIA=True)
    @patch('apps.products.management.commands.seed_fastora.urllib.request.urlopen')
    @patch('django.db.models.fields.files.FieldFile.save')
    def test_seed_fastora_upgrades_legacy_local_image_when_cloudinary_enabled(self, mock_file_save, mock_urlopen):
        mock_urlopen.return_value.__enter__.return_value.read.return_value = b'remote-jpg-bytes'
        with tempfile.TemporaryDirectory() as tmp_media:
            products_dir = Path(tmp_media) / 'products'
            products_dir.mkdir(parents=True, exist_ok=True)
            (products_dir / 'amul-taaza-homogenised-toned-milk.jpg').write_bytes(b'jpg-bytes')
            (products_dir / 'tata-salt-vacuum-evaporated-iodised.jpg').write_bytes(b'jpg-bytes')

            Product.objects.create(
                category=self.groceries,
                name='Amul Taaza Homogenised Toned Milk',
                slug='amul-taaza-homogenised-toned-milk',
                unit='1 L',
                image='products/amul-taaza-homogenised-toned-milk.jpg',
            )
            Product.objects.create(
                category=self.groceries,
                name='Tata Salt Vacuum Evaporated Iodised',
                slug='tata-salt-vacuum-evaporated-iodised',
                unit='1 Kg',
                image='media/products/tata-salt-vacuum-evaporated-iodised_lhcu1h',
            )

            with override_settings(MEDIA_ROOT=Path(tmp_media)):
                with patch.dict(os.environ, {'SEED_ADMIN_PASSWORD': 'SeedAdmin@1234'}, clear=False):
                    call_command('seed_fastora')

            saved_filenames = [call.args[0] for call in mock_file_save.call_args_list]
            self.assertIn('amul-taaza-homogenised-toned-milk.jpg', saved_filenames)
            self.assertNotIn('tata-salt-vacuum-evaporated-iodised.jpg', saved_filenames)
