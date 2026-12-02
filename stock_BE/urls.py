"""
URL configuration for stock_BE project.
"""
from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import path, include
from rest_framework_simplejwt.views import TokenRefreshView

urlpatterns = [
    path(settings.ADMIN_URL, admin.site.urls),
    path('api/stock-data/', include('stock_data.urls')),
    path('api/predictions/', include('predictions.urls')),
    path('api/accounts/', include('accounts.urls')),
    path('api/token/refresh/', TokenRefreshView.as_view(), name='token_refresh'),
]

# Development only. Production serves media through Nginx.
if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
