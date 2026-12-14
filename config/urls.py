from django.contrib import admin
from django.urls import path

from library.api import api
from library.editor_api import router as editor_router

api.add_router('/editor', editor_router)

urlpatterns = [
    path('admin/', admin.site.urls),
    path('api/', api.urls),
]
