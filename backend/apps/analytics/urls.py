from django.urls import path
from .views import AdminReportsView

app_name = 'analytics'

urlpatterns = [
    path('reports/', AdminReportsView.as_view(), name='admin-reports'),
]
