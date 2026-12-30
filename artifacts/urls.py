from django.urls import include, path

from artifacts.constants import APP_NAME

app_name = APP_NAME

urlpatterns = [
    path("api/", include("artifacts.api.urls")),
]
