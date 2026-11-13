# FacturAR ⇄ CoreX Hub

El Hub de CoreX (portal de clientes, staff y desarrolladores) vende y cobra FacturAR.
Cuando el staff **activa** una contratación en el Hub, FacturAR crea la empresa sola.

## Qué hace cada lado

| Evento en el Hub | Qué pasa en FacturAR |
|---|---|
| Activar contratación | `Tenant` + `Domain` con CUIT, razón social y condición fiscal del cliente; schema migrado; dueño como `Empleado` ADMIN; `Suscripcion` al `Plan` de igual nombre |
| Suspender / baja | `Tenant.activo = False`, `Suscripcion` SUSPENDIDA y el sitio de la empresa muestra "Servicio suspendido" (HTTP 402) |
| Reactivar | vuelve a `activo` / ACTIVA |
| Cambio de plan | se actualiza la `Suscripcion` (si el plan no existe en FacturAR se conserva el actual y se avisa) |
| Sincronizar métricas | comprobantes emitidos/rechazados, monto facturado, notas de crédito, facturado 12 meses, **% del tope de Monotributo**, clientes, puntos de venta, usuarios, consultas Aidy, delegación ARCA |

El código está en `tenant/corex.py` (lógica propia de FacturAR) y `corex_agent/` (genérico, igual en todos los SaaS).

## Puesta en marcha

1. Agregar al `.env` (ver `.env.example`):
   ```
   COREX_AGENT_TOKEN=<token largo y aleatorio>
   COREX_TENANT_URL_SCHEME=https        # http en desarrollo
   COREX_TENANT_URL_PORT=               # 8001 si corrés local en ese puerto
   EMAIL_HOST=...                       # para mandar la invitación al dueño
   ```
2. `python manage.py migrate_schemas --shared` (crea la tabla `corex_agent_estadotenant`).
3. El schema `public` tiene que tener un dominio (p. ej. `facturar.corexit.tech` o `localhost`):
   la API queda en `https://<ese dominio>/corex/v1/` y **solo** responde ahí.
4. En el Hub:
   ```
   python manage.py corex_setup facturar --api-url https://facturar.corexit.tech/corex/v1/ \
       --api-token <COREX_AGENT_TOKEN> --dominio-base facturar.corexit.tech
   ```
   y crear en el admin los planes de FacturAR con **el mismo nombre** que los `Plan` de FacturAR
   (Starter, Profesional…). Opcional: cargarles límites (p. ej. `clientes` = `max_clientes`) para
   que el cliente vea barras de consumo en su portal.
5. Panel dev → FacturAR → **Health check** y **Importar del SaaS** para traer las empresas que ya existen.
   Después vinculalas a su cliente/contratación desde "Editar" en cada tenant.

## Alta de una empresa

- El cliente del Hub **tiene que tener CUIT válido** cargado: si falta, es inválido o ya existe en
  FacturAR, el Hub muestra el error en el tenant y crea una tarea interna.
- El dueño se crea **sin contraseña** y recibe por email un link `/cuenta/definir/...` para elegirla.
  Sin `EMAIL_HOST` configurado, el link aparece en el log de integración del panel dev para reenviarlo a mano.

## Métricas por push (opcional)

Además del pull del Hub, FacturAR puede empujarlas (cron):
```
COREX_HUB_URL=https://hub.corexit.tech
COREX_HUB_INGEST_TOKEN=<token de ingesta que muestra el comando corex_setup facturar>
python manage.py corex_push_metricas --dias 2
```

## Cambio de seguridad incluido

`/api/v1/comprobantes/` antes **no pedía autenticación**: cualquiera con el dominio de una empresa
podía listar todos sus comprobantes. Ahora exige sesión de un usuario de esa empresa o
`Authorization: Api-Key <clave>` de una `TenantAPIKey` activa, con un plan que incluya la API.
