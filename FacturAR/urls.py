from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path
from billing import views as billing_views
urlpatterns = [
    path("admin/", admin.site.urls),

    path(
        "login/",
        auth_views.LoginView.as_view(
            template_name="registration/login.html"
        ),
        name="login",
    ),

    # El dueño de una empresa nueva (creada desde CoreX) define su contraseña
    path(
        "cuenta/definir/<uidb64>/<token>/",
        auth_views.PasswordResetConfirmView.as_view(
            template_name="registration/definir_password.html",
            success_url="/cuenta/definir/listo/",
        ),
        name="definir_password",
    ),
    path(
        "cuenta/definir/listo/",
        auth_views.PasswordResetCompleteView.as_view(
            template_name="registration/definir_password_listo.html",
        ),
        name="definir_password_listo",
    ),

    # API CoreX (solo responde en el dominio del schema public)
    path("corex/v1/", include("corex_agent.urls")),

    path(
        "logout/",
        auth_views.LogoutView.as_view(),
        name="logout",
    ),

    path("", include("tenant.urls")),
    path("billing/", include("billing.urls")),
    path("arca/", include("arca_gateway.urls")),
    path("api/v1/", include("api.urls")),
    path("", billing_views.dashboard, name="dashboard"),
    path("suscripciones/", include("subscriptions.urls")),

    path("users/", include("users.urls", namespace="users")),
]