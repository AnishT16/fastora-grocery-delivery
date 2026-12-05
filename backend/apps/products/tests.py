from decimal import Decimal
from django.test import TestCase
from rest_framework import status
from rest_framework.test import APIClient

from apps.inventory.models import Inventory
from apps.products.models import Category, Product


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
