import hmac
from functools import wraps

from django.db import connection
from django.http import JsonResponse
from django.views.decorators.http import require_GET
from django_tenants.utils import get_public_schema_name

from billing.models import Comprobante

from .models import TenantAPIKey


def _api_key(request):
    auth = request.headers.get('Authorization', '')
    if auth.startswith('Api-Key '):
        return auth[8:].strip()
    return request.headers.get('X-API-Key', '').strip()


def requiere_acceso_tenant(vista):
    """
    Acceso a datos de la empresa: usuario logueado de ESA empresa o una API key
    activa de ESA empresa (y su plan debe incluir la API).
    Antes este endpoint no pedía autenticación y exponía todos los comprobantes.
    """
    @wraps(vista)
    def envoltura(request, *args, **kwargs):
        tenant = getattr(request, 'tenant', None)
        if tenant is None or connection.schema_name == get_public_schema_name():
            return JsonResponse({'error': 'No encontrado'}, status=404)

        if request.user.is_authenticated:
            return vista(request, *args, **kwargs)

        key = _api_key(request)
        if key:
            api_key = TenantAPIKey.objects.filter(key=key, tenant=tenant, is_active=True).first()
            if api_key and hmac.compare_digest(api_key.key, key):
                from subscriptions.services import obtener_suscripcion_tenant
                try:
                    suscripcion = obtener_suscripcion_tenant(tenant)
                except Exception:  # noqa: BLE001 - sin plan Starter configurado
                    suscripcion = None
                if suscripcion is None or not suscripcion.vigente or not suscripcion.plan.permite_funcionalidad('api'):
                    return JsonResponse({'error': 'Tu plan no incluye acceso por API.'}, status=403)
                return vista(request, *args, **kwargs)

        return JsonResponse({'error': 'Autenticación requerida (sesión o header Authorization: Api-Key <clave>)'}, status=401)
    return envoltura


@require_GET
def health(request):
    return JsonResponse({
        "status": "ok",
        "service": "FacturAR",
    })


@require_GET
@requiere_acceso_tenant
def comprobantes(request):
    qs = Comprobante.objects.select_related("cliente", "punto_venta").all()
    results = [{
        "id": c.id,
        "tipo": c.tipo,
        "punto_venta": c.punto_venta.numero,
        "numero": c.numero,
        "fecha": str(c.fecha),
        "cliente": c.cliente.nombre,
        "estado": c.estado,
        "cae": c.cae,
        "total": str(c.importe_total),
    } for c in qs]
    return JsonResponse({"count": len(results), "results": results})
