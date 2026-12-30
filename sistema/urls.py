from django.contrib import admin
from django.urls import path, include
from django.conf import settings
from django.conf.urls.static import static

urlpatterns = [
    path('admin/', admin.site.urls),
    path('', include('core.urls')),
    path('cobranzas/', include('areas.cobranzas.urls')),
    path('software/', include('areas.software.urls')),
    path('internet/', include('areas.internet.urls')),
    path('servicio-tecnico/', include('areas.tecnico.urls')),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)