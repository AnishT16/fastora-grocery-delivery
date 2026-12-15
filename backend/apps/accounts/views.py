from django.shortcuts import render, redirect
from django.contrib.auth import login, logout
from django.contrib import messages
from django.utils.http import url_has_allowed_host_and_scheme
from rest_framework.views import APIView
from rest_framework import viewsets, permissions, status
from rest_framework.response import Response
from rest_framework.decorators import action

from apps.carts.services import merge_guest_cart
from .forms import CustomerRegistrationForm, CustomerLoginForm
from .models import Address
from .serializers import (
    UserRegisterSerializer,
    UserLoginSerializer,
    UserProfileSerializer,
    AddressSerializer,
)


def register_view(request):
    if request.user.is_authenticated:
        return redirect('indexfile')

    if request.method == 'POST':
        form = CustomerRegistrationForm(request.POST)
        if form.is_valid():
            guest_session_key = request.session.session_key
            user = form.save()
            login(request, user)
            merge_guest_cart(user, guest_session_key)
            messages.success(request, f"Welcome to Fastora, {user.username}!")
            return redirect('indexfile')
    else:
        form = CustomerRegistrationForm()

    return render(request, 'accounts/register.html', {'form': form})


def login_view(request):
    if request.user.is_authenticated:
        return redirect('indexfile')

    if request.method == 'POST':
        form = CustomerLoginForm(request, data=request.POST)
        if form.is_valid():
            guest_session_key = request.session.session_key
            user = form.get_user()
            login(request, user)
            merge_guest_cart(user, guest_session_key)
            messages.success(request, f"Welcome back, {user.username}!")
            next_url = (request.POST.get('next') or request.GET.get('next') or '').strip()
            if next_url and url_has_allowed_host_and_scheme(
                url=next_url,
                allowed_hosts={request.get_host()},
                require_https=request.is_secure(),
            ):
                return redirect(next_url)
            return redirect('indexfile')
    else:
        form = CustomerLoginForm()

    return render(request, 'accounts/login.html', {'form': form})


def logout_view(request):
    logout(request)
    messages.info(request, "You have been logged out.")
    return redirect('indexfile')


# API views for mobile/frontend
class AuthRegisterAPIView(APIView):
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        serializer = UserRegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        guest_session_key = request.session.session_key
        user = serializer.save()
        login(request, user)
        merge_guest_cart(user, guest_session_key)
        profile_data = UserProfileSerializer(user).data
        return Response({
            'message': 'Registration successful.',
            'user': profile_data,
        }, status=status.HTTP_201_CREATED)


class AuthLoginAPIView(APIView):
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        serializer = UserLoginSerializer(data=request.data, context={'request': request})
        serializer.is_valid(raise_exception=True)
        guest_session_key = request.session.session_key
        user = serializer.validated_data['user']
        login(request, user)
        merge_guest_cart(user, guest_session_key)
        profile_data = UserProfileSerializer(user).data
        return Response({
            'message': 'Login successful.',
            'user': profile_data,
        }, status=status.HTTP_200_OK)


class AuthLogoutAPIView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        logout(request)
        return Response({'message': 'Logged out successfully.'}, status=status.HTTP_200_OK)


class AuthProfileAPIView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        serializer = UserProfileSerializer(request.user)
        return Response(serializer.data, status=status.HTTP_200_OK)

    def patch(self, request):
        serializer = UserProfileSerializer(request.user, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data, status=status.HTTP_200_OK)

    def put(self, request):
        return self.patch(request)


class AddressViewSet(viewsets.ModelViewSet):
    serializer_class = AddressSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return Address.objects.filter(customer=self.request.user).select_related('delivery_zone').order_by('-is_default', '-created_at')

    @action(detail=True, methods=['post'], url_path='set-default')
    def set_default(self, request, pk=None):
        address = self.get_object()
        Address.objects.filter(customer=request.user, is_default=True).update(is_default=False)
        address.is_default = True
        address.save(update_fields=['is_default'])
        return Response({'message': f"Address '{address.title}' is now your default delivery address."})
