from rest_framework import permissions, status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import User
from .services import get_analytics_report


class IsAdminOrDispatcher(permissions.BasePermission):
    """Allow access strictly to ADMIN, DISPATCHER, or staff users."""

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        return bool(
            user.is_staff
            or user.is_superuser
            or getattr(user, 'role', None) in (User.ROLE_ADMIN, User.ROLE_DISPATCHER)
        )


class AdminReportsView(APIView):
    """Returns operational and smart delivery economics analytics (FR-67)."""

    permission_classes = [IsAdminOrDispatcher]

    def get(self, request):
        start_date = request.query_params.get('start_date')
        end_date = request.query_params.get('end_date')

        try:
            report = get_analytics_report(start_date=start_date, end_date=end_date)
        except ValueError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response(report, status=status.HTTP_200_OK)
