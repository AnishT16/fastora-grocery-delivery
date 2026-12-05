from decimal import Decimal
from django.test import Client, TestCase

from apps.accounts.models import User
from apps.inventory.models import Inventory
from apps.products.models import Category, Product


class CartAndGuestMergeTests(TestCase):
    def setUp(self):
        self.client = Client()
        category = Category.objects.create(name='Snacks', slug='snacks')
        self.product = Product.objects.create(
            category=category,
            name='Salted Cashews',
            unit='250 g',
            image_url='https://example.com/cashews.jpg',
        )
        Inventory.objects.create(
            product=self.product,
            quantity_available=3,
            price=Decimal('220.00'),
        )
        self.user = User.objects.create_user(
            username='cart_cust',
            email='cart_cust@example.com',
            password='StrongPassword@123',
            role=User.ROLE_CUSTOMER,
        )

    def test_cart_crud_and_stock_validation(self):
        res_add = self.client.post(
            '/api/cart/items/',
            {'product_id': self.product.id, 'quantity': 2},
            content_type='application/json',
        )
        self.assertEqual(res_add.status_code, 201)
        item_id = res_add.json()['id']

        res_over = self.client.patch(
            f'/api/cart/items/{item_id}/',
            {'quantity': 10},
            content_type='application/json',
        )
        self.assertEqual(res_over.status_code, 409)

        res_clear = self.client.post('/api/cart/clear/')
        self.assertEqual(res_clear.status_code, 200)
        self.assertEqual(res_clear.json()['total_items'], 0)

    def test_guest_cart_merged_on_login(self):
        res_add = self.client.post(
            '/api/cart/items/',
            {'product_id': self.product.id, 'quantity': 2},
            content_type='application/json',
        )
        self.assertEqual(res_add.status_code, 201)

        res_login = self.client.post('/accounts/api/login/', {
            'username': 'cart_cust',
            'password': 'StrongPassword@123',
        }, content_type='application/json')
        self.assertEqual(res_login.status_code, 200)

        res_cart = self.client.get('/api/cart/')
        self.assertEqual(res_cart.status_code, 200)
        self.assertEqual(res_cart.json()['total_items'], 2)
