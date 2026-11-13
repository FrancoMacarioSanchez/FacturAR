"""
Integración de FacturAR con el Hub de CoreX (ganchos de corex_agent).

El Hub (portal de clientes / staff / desarrolladores) es quien vende y cobra
FacturAR. Cuando el staff activa una contratación, el Hub llama a la API CoreX
de FacturAR (corex_agent) y estos ganchos:

  - crear_tenant:   crea Tenant + Domain con los datos fiscales del cliente
  - crear_admin:    crea el usuario dueño (Empleado ADMIN) y le manda el link
                    para definir su contraseña
  - aplicar_plan:   crea/actualiza la Suscripcion con el Plan de FacturAR
                    que tiene el mismo nombre/slug que el plan del Hub
  - cambiar_estado: suspende/reactiva (Tenant.activo + Suscripcion.estado)
  - estado:         informa al Hub el estado real del tenant
  - recolectar:     métricas diarias que el Hub muestra al cliente y a los devs

Configuración en settings.py (bloque "COREX HUB").
"""
import logging
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.core.mail import send_mail
from django.db import connection
from django.db.models import Sum
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from django.utils.text import slugify
from django_tenants.utils import schema_context

from .models import Domain, MonotributoCategoria, Tenant

logger = logging.getLogger('corex')

CONDICIONES = {
    'monotributo': 'MONOTRIBUTO',
    'responsable_inscripto': 'RESPONSABLE_INSCRIPTO',
    'exento': 'EXENTO',
    'consumidor_final': 'CONSUMIDOR_FINAL',
}


def _solo_digitos(valor):
    return ''.join(c for c in str(valor or '') if c.isdigit())


# ---------------------------------------------------------------- alta
def crear_tenant(datos):
    """COREX_TENANT_FACTORY. Un ValueError se informa al Hub como 409."""
    from billing.models import validar_cuit_cuil  # función pura, no toca la base

    cliente = datos.get('cliente') or {}
    cuit = _solo_digitos(cliente.get('cuit'))
    if not cuit:
        raise ValueError('El cliente no tiene CUIT cargado en CoreX (lo necesita FacturAR para facturar).')
    if not validar_cuit_cuil(cuit):
        raise ValueError(f'El CUIT {cliente.get("cuit")} no es válido.')
    con_guiones = f'{cuit[:2]}-{cuit[2:10]}-{cuit[10:]}'
    if Tenant.objects.filter(cuit__in=[cuit, con_guiones]).exists():
        raise ValueError(f'Ya existe una empresa con el CUIT {con_guiones} en FacturAR.')
    if not datos.get('dominio'):
        raise ValueError('Falta el dominio del tenant.')
    dominio = str(datos['dominio']).split('://')[-1].split(':')[0].split('/')[0]
    if Domain.objects.filter(domain=dominio).exists():
        raise ValueError(f'El dominio {dominio} ya está en uso.')

    tenant = Tenant(
        schema_name=datos['schema_name'],
        nombre=(datos.get('nombre') or cliente.get('empresa') or cliente.get('nombre') or datos['schema_name'])[:150],
        razon_social=(cliente.get('empresa') or cliente.get('nombre') or datos.get('nombre') or '')[:200],
        cuit=cuit,
        email=cliente.get('email') or (datos.get('admin') or {}).get('email') or '',
        telefono=(cliente.get('telefono') or '')[:50],
        direccion=(cliente.get('domicilio') or '')[:255],
        condicion_fiscal=CONDICIONES.get(cliente.get('condicion_fiscal'), 'CONSUMIDOR_FINAL'),
    )
    tenant.save()  # auto_create_schema: crea el schema y corre las migraciones
    Domain.objects.create(domain=dominio, tenant=tenant, is_primary=True)
    return tenant


def _url_tenant(tenant, ruta):
    dominio = Domain.objects.filter(tenant=tenant, is_primary=True).values_list('domain', flat=True).first()
    esquema = getattr(settings, 'COREX_TENANT_URL_SCHEME', 'https')
    puerto = getattr(settings, 'COREX_TENANT_URL_PORT', '')
    return f'{esquema}://{dominio}{":" + str(puerto) if puerto else ""}{ruta}'


def crear_admin(tenant, admin):
    """
    COREX_ADMIN_FACTORY. Crea el dueño como Empleado ADMIN, sin contraseña, y
    le envía un link para definirla. Si no hay email configurado, el link vuelve
    al Hub (queda en el log de integración del panel de desarrolladores).
    """
    if not admin or not admin.get('username'):
        return {'advertencias': ['El Hub no envió datos del administrador.']}
    from users.models import Empleado

    User = get_user_model()
    with schema_context(tenant.schema_name):
        user, creado = User.objects.get_or_create(username=admin['username'][:150], defaults={
            'email': admin.get('email', ''), 'first_name': (admin.get('nombre') or '')[:150]})
        if creado:
            user.set_unusable_password()
            user.save()
        Empleado.objects.get_or_create(usuario=user, defaults={'rol': 'ADMIN'})
        uid = urlsafe_base64_encode(force_bytes(user.pk))
        token = default_token_generator.make_token(user)

    link = _url_tenant(tenant, f'/cuenta/definir/{uid}/{token}/')
    enviado = False
    if user.email and getattr(settings, 'EMAIL_HOST', '') not in ('', 'localhost'):
        try:
            send_mail(
                'Tu cuenta de FacturAR está lista',
                f'Hola {user.first_name or user.username}:\n\n'
                f'Ya creamos la cuenta de {tenant.razon_social} en FacturAR.\n'
                f'Tu usuario es: {user.username}\n\n'
                f'Definí tu contraseña acá (el link vence en unos días):\n{link}\n\n'
                f'Equipo CoreX',
                getattr(settings, 'DEFAULT_FROM_EMAIL', None), [user.email],
            )
            enviado = True
        except Exception as e:  # noqa: BLE001
            logger.warning('No se pudo enviar la invitación a %s: %s', user.email, e)
    if not enviado:
        logger.info('Invitación para %s (%s): %s', user.username, tenant.schema_name, link)
        return {'invitacion_enviada': False, 'link_invitacion': link,
                'advertencias': ['No se envió el email de invitación (EMAIL_HOST sin configurar): '
                                 'mandale a mano el link_invitacion.']}
    return {'invitacion_enviada': True}


# ------------------------------------------------------- plan y estado
def aplicar_plan(tenant, plan, limites):
    """
    COREX_ON_PLAN. Busca en FacturAR el Plan con el mismo slug o nombre que el
    plan del Hub. Los límites que se aplican son los del Plan de FacturAR.
    """
    from subscriptions.models import Plan, Suscripcion

    nombre = (plan or {}).get('nombre') or ''
    p = (Plan.objects.filter(slug=slugify(nombre), activo=True).first()
         or Plan.objects.filter(nombre__iexact=nombre, activo=True).first())
    advertencias = []
    if p is None:
        actual = Suscripcion.objects.filter(tenant=tenant).select_related('plan').first()
        # Nunca bajar a un cliente de plan por un nombre mal cargado: se conserva el actual
        p = actual.plan if actual else Plan.objects.filter(slug='starter', activo=True).first()
        advertencias.append(f'El plan "{nombre}" no existe en FacturAR; se mantiene '
                            f'{p.nombre if p else "sin plan"}. Creá un Plan con ese nombre o slug.')
        if p is None:
            return advertencias
    frecuencia = Suscripcion.FrecuenciaPago.ANUAL if (plan or {}).get('frecuencia') == 'anual' \
        else Suscripcion.FrecuenciaPago.MENSUAL
    Suscripcion.objects.update_or_create(tenant=tenant, defaults={
        'plan': p, 'frecuencia_pago': frecuencia,
        'estado': Suscripcion.Estado.ACTIVA if tenant.activo else Suscripcion.Estado.SUSPENDIDA,
        'fecha_fin': None,  # el vencimiento y la cobranza los maneja el Hub
    })
    return advertencias


def cambiar_estado(tenant, estado, motivo=''):
    """COREX_ON_ESTADO: el Hub suspende o reactiva la empresa."""
    from subscriptions.models import Suscripcion

    activo = estado == 'activo'
    Tenant.objects.filter(pk=tenant.pk).update(activo=activo)
    Suscripcion.objects.filter(tenant=tenant).update(
        estado=Suscripcion.Estado.ACTIVA if activo else Suscripcion.Estado.SUSPENDIDA)


def estado(tenant):
    """COREX_ESTADO_RESOLVER: estado real para el Hub."""
    from subscriptions.models import Suscripcion

    s = Suscripcion.objects.filter(tenant=tenant).values_list('estado', flat=True).first()
    if s == Suscripcion.Estado.CANCELADA:
        return 'baja'
    if not tenant.activo or s == Suscripcion.Estado.SUSPENDIDA:
        return 'suspendido'
    return 'activo'


# ------------------------------------------------------------ métricas
def recolectar(fecha):
    """
    COREX_METRICS_COLLECTOR. Corre dentro del schema del tenant.
    Mismo criterio que el dashboard de FacturAR: suma de importe_total de los
    comprobantes APROBADOS.
    """
    from billing.models import Cliente, Comprobante, PuntoVenta
    from arca_gateway.models import ArcaDelegacion
    from subscriptions.models import UsoDiario

    tenant = Tenant.objects.get(schema_name=connection.schema_name)
    aprobados = Comprobante.objects.filter(estado='APROBADO')
    del_dia = aprobados.filter(fecha=fecha)
    facturado_12m = (aprobados.filter(fecha__gt=fecha - timedelta(days=365), fecha__lte=fecha)
                     .aggregate(t=Sum('importe_total'))['t'] or Decimal('0'))

    datos = {
        'comprobantes_emitidos': del_dia.count(),
        'monto_facturado': float(del_dia.aggregate(t=Sum('importe_total'))['t'] or 0),
        'notas_credito': del_dia.filter(tipo__startswith='NC').count(),
        'comprobantes_rechazados': Comprobante.objects.filter(fecha=fecha, estado='RECHAZADO').count(),
        'clientes': Cliente.objects.count(),
        'puntos_venta': PuntoVenta.objects.filter(activo=True).count(),
        'usuarios': get_user_model().objects.filter(is_active=True).count(),
        'facturado_12m': float(facturado_12m),
        'arca_delegacion_activa': 1 if ArcaDelegacion.objects.filter(estado='ACTIVA').exists() else 0,
        'consultas_aidy': UsoDiario.objects.filter(tenant=tenant, fecha=fecha)
                                           .values_list('consultas_aidy', flat=True).first() or 0,
    }

    # Uso del tope de la categoría de Monotributo (como en la pantalla de FacturAR)
    if tenant.condicion_fiscal == 'MONOTRIBUTO' and tenant.categoria_monotributo_id:
        cat = (MonotributoCategoria.objects
               .filter(categoria=tenant.categoria_monotributo.categoria, activo=True, vigente_desde__lte=fecha)
               .order_by('-vigente_desde').first() or tenant.categoria_monotributo)
        if cat.ingresos_brutos_anuales:
            datos['tope_monotributo_pct'] = round(float(facturado_12m / cat.ingresos_brutos_anuales * 100), 1)
    return datos
