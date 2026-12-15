from django.test import TestCase
from rest_framework import status
from rest_framework.test import APIClient

from apps.accounts.models import Address, User
from apps.delivery.models import DeliveryZone


class AccountsSecurityAndAddressTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.zone = DeliveryZone.objects.create(
            name='Kothrud Hub',
            postal_codes=['411038'],
            center_lat='18.507400',
            center_lng='73.807700',
            radius_km='5.00',
            is_active=True,
        )

    def test_api_register_prevents_role_escalation(self):
        res = self.client.post('/api/auth/register/', {
            'username': 'newcust',
            'email': 'newcust@example.com',
            'phone': '9876543210',
            'password': 'StrongPassword@123',
            'password_confirm': 'StrongPassword@123',
            'role': User.ROLE_DISPATCHER,
        }, format='json')
        self.assertEqual(res.status_code, status.HTTP_201_CREATED)
        user = User.objects.get(username='newcust')
        self.assertEqual(user.role, User.ROLE_CUSTOMER)

    def test_profile_and_address_default_exclusivity(self):
        user = User.objects.create_user(
            username='addr_user',
            email='addr@example.com',
            password='StrongPassword@123',
            role=User.ROLE_CUSTOMER,
        )
        self.client.force_authenticate(user=user)

        res1 = self.client.post('/api/addresses/', {
            'title': 'Home',
            'street_address': 'Flat 101, Green Park',
            'city': 'Pune',
            'state': 'Maharashtra',
            'postal_code': '411038',
        }, format='json')
        self.assertEqual(res1.status_code, status.HTTP_201_CREATED)
        self.assertTrue(res1.data['is_default'])
        self.assertEqual(res1.data['delivery_zone'], self.zone.id)

        res2 = self.client.post('/api/addresses/', {
            'title': 'Office',
            'street_address': 'Tower B, IT Park',
            'city': 'Pune',
            'state': 'Maharashtra',
            'postal_code': '411038',
            'is_default': False,
        }, format='json')
        self.assertEqual(res2.status_code, status.HTTP_201_CREATED)

        res_default = self.client.post(f"/api/addresses/{res2.data['id']}/set-default/")
        self.assertEqual(res_default.status_code, status.HTTP_200_OK)

        addr1 = Address.objects.get(id=res1.data['id'])
        addr2 = Address.objects.get(id=res2.data['id'])
        self.assertFalse(addr1.is_default)
        self.assertTrue(addr2.is_default)

    def test_login_blocks_external_next_redirects(self):
        User.objects.create_user(
            username='login_cust',
            email='login_cust@example.com',
            password='StrongPassword@123',
            role=User.ROLE_CUSTOMER,
        )

        malicious_targets = [
            'https://evil.example.com/phish',
            'http://evil.example.com',
            '//evil.example.com/path',
            '///evil.example.com',
            'javascript:alert(1)',
        ]

        for bad_next in malicious_targets:
            self.client.logout()
            res_post = self.client.post('/accounts/login/', {
                'username': 'login_cust',
                'password': 'StrongPassword@123',
                'next': bad_next,
            })
            self.assertEqual(res_post.status_code, 302)
            self.assertEqual(res_post['Location'], '/')

            self.client.logout()
            res_get = self.client.post(f'/accounts/login/?next={bad_next}', {
                'username': 'login_cust',
                'password': 'StrongPassword@123',
            })
            self.assertEqual(res_get.status_code, 302)
            self.assertEqual(res_get['Location'], '/')

    def test_login_allows_safe_relative_next_redirect(self):
        User.objects.create_user(
            username='safe_login_cust',
            email='safe_login@example.com',
            password='StrongPassword@123',
            role=User.ROLE_CUSTOMER,
        )
        res = self.client.post('/accounts/login/', {
            'username': 'safe_login_cust',
            'password': 'StrongPassword@123',
            'next': '/checkout/',
        })
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res['Location'], '/checkout/')

    def test_login_page_displays_demo_credentials_card(self):
        res = self.client.get('/accounts/login/')
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'demo_customer')
        self.assertContains(res, 'demo_dispatcher')
        self.assertContains(res, 'demo_rider')
        self.assertContains(res, 'Demo@1234')
