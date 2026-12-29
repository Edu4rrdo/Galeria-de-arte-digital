# Galería Galán — Galería Virtual y E-Commerce

Plantilla inicial de galería de arte virtual inmersiva con tienda en línea integrada, control de acceso por roles (**Administrador**, **Dueño de la Galería** y **Coleccionista / Cliente**) y panel de gestión de obras, precios y pedidos.

## Características Principales

- **Acceso público con registro verificado:** Los visitantes pueden explorar libremente el recorrido virtual y el catálogo sin crear cuenta (configurable a modo privado desde el panel). Para comprar o guardar favoritos se requiere cuenta con contraseñas cifradas (`scrypt`), sesiones `HttpOnly` / `SameSite=Lax` y **verificación de correo con código de 6 dígitos**.
- **Recorrido Virtual:** Sala museográfica con iluminación cenital, tres acabados de pared seleccionables (*Obsidiana*, *Marfil Museo*, *Piedra Cálida*), navegación por salas temáticas, flechas de teclado, tira de miniaturas y cédula curatorial por obra.
- **Catálogo & E-Commerce:** Buscador, filtros por categoría y disponibilidad, ordenamiento, favoritos, vista previa **"Ver en ambiente"**, carrito lateral con cálculo de envío en servidor y registro real de pedidos con folio (`GAL-YYYY-NNNN`).
- **Panel de Gestión (`admin` y `owner`):** Resumen de métricas del catálogo e ingresos, alta/edición/eliminación de obras con subida de imagen validada, administración de pedidos (marcar obras como vendidas o liberarlas al cancelar) y configuración de la galería.
- **Administración de Cuentas (solo `admin`):** Creación, activación/desactivación, cambio de rol y restablecimiento de contraseñas.

## Roles y Permisos

| Rol | Capacidades |
| --- | --- |
| **Administrador (`admin`)** | Acceso total: gestión de obras, pedidos, configuración y administración de cuentas de usuario. |
| **Dueño de la Galería (`owner`)** | Gestión del catálogo, precios, disponibilidad, subida de nuevas obras, pedidos y configuración general. |
| **Coleccionista (`cliente`)** | Recorrido virtual, favoritos, carrito, registro de pedidos e historial de compras. |

## Estructura del Proyecto

```text
├── app.py                        # Punto de entrada Flask (config, CSRF, cabeceras, errores y blueprints)
├── backend/
│   ├── core.py                   # Constantes, rate-limit, sesiones/TOTP, validadores, media y serializadores
│   ├── data/
│   │   ├── db.py                 # Esquema SQLite, migraciones idempotentes y helpers de BD
│   │   └── catalog_seed.py       # Catálogo curatorial inicial de obras en img/
│   ├── services/
│   │   ├── payments_mp.py        # Integración Mercado Pago (Checkout Pro Orders API + webhooks HMAC)
│   │   ├── shipping_envia.py     # Integración Envia.com (CP, cotización, seguro, guías PDF y rastreo)
│   │   ├── mailer.py             # Correos transaccionales (SMTP / Resend)
│   │   ├── certificate_pdf.py    # Generador de Certificados de Autenticidad/Procedencia en PDF
│   │   ├── artwork_crop.py       # Detección automática de bordes/pared y recorte de perspectiva
│   │   ├── totp_auth.py          # Autenticación 2FA TOTP (RFC 6238), QR SVG y códigos de respaldo
│   │   └── order_workflow.py     # Orquestación de cotizaciones, guías, rastreo, avisos y pagos MP
│   └── routes/
│       ├── public.py             # Páginas públicas, SEO, auth, registro verificado y Mi Cuenta
│       ├── catalog.py            # Catálogo, favoritos y entrega optimizada WebP/JPG (/media/*)
│       ├── checkout.py           # Envíos, checkout MP, direcciones, pedidos y reclamos de daño (48h)
│       ├── admin.py              # Panel de Gestión (obras, papelera, categorías, PDF, pedidos, config, usuarios)
│       └── webhooks.py           # Webhooks verificados de Mercado Pago y Envia.com
├── templates/
│   ├── base.html                 # Plantilla base HTML5 (SEO/OG, JSON-LD, favicons, fuentes, CSS y JS)
│   ├── index.html                # Entrada SPA que conecta auth-gate, layout, páginas y modales
│   ├── pages/                    # Vistas principales (gallery, catalog, orders, addresses, account, cart, manage)
│   └── partials/                 # Header, footer, auth_gate, tarjetas y modales reutilizables
├── static/
│   ├── css/                      # Hojas por capas en orden estricto de cascada:
│   │   ├── base.css              # Variables (:root), reset tipográfico y utilidades globales
│   │   ├── layout.css            # App shell, barra superior flotante, marco de vistas y footer
│   │   ├── components.css        # Botones, formularios, badges, modales, zoom, cajón y toasts
│   │   └── pages.css             # Vistas, sala virtual, catálogo, gestión, carrito y @media responsive
│   └── js/                       # Módulos ES6 nativos (type="module"):
│       ├── main.js               # Arranque init(), auth, 2FA, Mi Cuenta, navegación y eventos globales
│       ├── state.js              # Estado central, carrito en localStorage y utilidades UI
│       ├── api.js                # Cliente fetch con JSON, cookies y cabecera X-CSRF-Token
│       ├── pixels.js             # Meta Pixel y TikTok Pixel (eventos de conversión)
│       ├── gallery.js            # Identidad visual, sala virtual, catálogo, favoritos, escala en sala y zoom
│       ├── cart.js               # Carrito de página completa y libreta de direcciones
│       ├── checkout.js           # Cotizaciones Envia.com, checkout MP, pedidos y reclamos 48h
│       └── admin.js              # Panel de Gestión, recorte interactivo, papelera y certificados PDF
├── scripts/build_thumbs.py       # Generador idempotente de miniaturas WebP/JPG
├── img/                          # Obras base de la colección
├── Dockerfile                    # Imagen compatible con linux/amd64 y linux/arm64
├── docker-compose.yml            # Despliegue aislado en 127.0.0.1
├── requirements.txt              # Dependencias Python
└── .env.example                  # Plantilla de variables de entorno (sin secretos)
```

## Mapa de Capas y Flujo de Dependencias

- **Backend:** `app.py` registra los 5 Blueprints de `backend/routes/` → estos consumen helpers/validadores de `backend/core.py` y orquestación de `backend/services/` → la persistencia vive exclusivamente en `backend/data/`.
- **Plantillas:** `templates/index.html` extiende `templates/base.html` y compone `pages/` y `partials/` manteniendo el mismo DOM en el cliente.
- **CSS (cascada):** se carga en orden `base.css` → `layout.css` → `components.css` → `pages.css` (con las reglas responsive al final de `pages.css`).
- **JavaScript (ES6):** `main.js` carga `pixels.js` e importa `state.js`, `api.js`, `gallery.js`, `cart.js`, `checkout.js` y `admin.js`, compartiendo una sola instancia de estado.

## Seguridad y Variables de Entorno

Ninguna credencial se almacena en el código fuente. Copia `.env.example` a `.env` y asigna valores seguros antes de ejecutar la aplicación:

```bash
cp .env.example .env
```

Variables requeridas en `.env`:

- `SECRET_KEY`: cadena aleatoria larga (por ejemplo `python -c "import secrets; print(secrets.token_hex(32))"`).
- `APP_PORT`: puerto local expuesto por Docker Compose (por defecto `3001`).
- `COOKIE_SECURE`: usa `true` en producción bajo HTTPS y `false` en pruebas locales HTTP.
- `ADMIN_USERNAME`, `ADMIN_EMAIL`, `ADMIN_NAME`, `ADMIN_PASSWORD`: cuenta inicial del administrador.
- `OWNER_USERNAME`, `OWNER_EMAIL`, `OWNER_NAME`, `OWNER_PASSWORD`: cuenta inicial del dueño de la galería.
- `MP_ACCESS_TOKEN`: Access Token de Mercado Pago (usa credenciales de **Prueba** en sandbox y de **Producción** al lanzar).
- `MP_WEBHOOK_SECRET`: clave secreta del webhook configurada en Mercado Pago Developers para validar `x-signature` (HMAC-SHA256).
- `MP_SANDBOX`: `true` para usar `sandbox_init_point` en pruebas; `false` para cobros reales.
- `APP_BASE_URL`: URL base pública de la galería (ej. `https://tu-dominio.com`). Para que Mercado Pago active `auto_return` y envíe webhooks automáticamente debe ser `https://`.
- `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM`, `SMTP_USE_SSL`: servidor SMTP para enviar códigos de verificación de correo (ejemplo con Gmail: `SMTP_HOST=smtp.gmail.com`, `SMTP_PORT=587` y una **Contraseña de aplicación** de Google en `SMTP_PASSWORD`).
- `RESEND_API_KEY`, `RESEND_FROM` *(opcional)*: alternativa vía API HTTP de Resend en lugar de SMTP.
- `ENVIA_API_KEY`, `ENVIA_SANDBOX`: token de Envia.com para cotizar envíos exactos por Código Postal (con seguro opcional) y generar guías PDF prepagadas desde el Panel de Gestión (`ENVIA_SANDBOX=false` para tarifas reales).

> **Importante:** Nunca subas `.env`, `data/`, `uploads/`, `static/thumbs/` ni llaves privadas al repositorio. Ya están incluidos en `.gitignore`.

## Optimización de Imágenes (WebP + Slugs Limpios)

La galería nunca sirve los archivos originales pesados de `img/` en el listado o el recorrido virtual:

- `scripts/build_thumbs.py` genera de forma idempotente derivados **WebP** y **JPEG** de respaldo en `static/thumbs/` (`600px` para tarjetas/tiras y `1200px` para vista de detalle y sala virtual).
- Cada obra se sirve mediante URL limpia por `slug`: `/media/obra/<slug>/thumb` y `/media/obra/<slug>/detail` con negociación automática `Accept: image/webp` (`Vary: Accept`).
- Para pre-generar o actualizar miniaturas manualmente en local:

```bash
python scripts/build_thumbs.py
```

En Docker, el contenedor ejecuta este script automáticamente al arrancar antes de iniciar `gunicorn`.

## Ejecución Local

```bash
pip install -r requirements.txt
python app.py
```

La aplicación iniciará en `http://127.0.0.1:8000` (o el puerto definido en `PORT`).

## Despliegue en la Nube con Docker

Compatible con servidores `linux/amd64` y `linux/arm64`:

```bash
docker compose up -d --build
```

El contenedor expone el servicio únicamente en `127.0.0.1:${APP_PORT:-3001}` para ser publicado detrás de un proxy inverso con HTTPS automático.

Para actualizar un despliegue existente:

```bash
git pull origin main
docker compose config -q
docker compose up -d --build
```

## Seguridad HTTP y Cabeceras

La aplicación envía automáticamente:
- `X-Content-Type-Options: nosniff`
- `X-Frame-Options: SAMEORIGIN`
- `Referrer-Policy: strict-origin-when-cross-origin`
- `Permissions-Policy: camera=(), microphone=(), geolocation=()`
- `Strict-Transport-Security: max-age=31536000; includeSubDomains` (bajo HTTPS)

Los datos persistentes se conservan en los volúmenes:

- `./data` — Base de datos SQLite (`gallery.db`)
- `./uploads` — Imágenes subidas desde el panel de gestión
- `./static/thumbs` — Caché de miniaturas optimizadas

## Pagos con Tarjeta (Mercado Pago Checkout Pro — API de Orders)

La galería integra **Mercado Pago Checkout Pro** mediante la **API de Orders** (`/v1/orders`) sin almacenar nunca datos de tarjeta en el servidor:

1. Entra a [Mercado Pago Developers](https://www.mercadopago.com.mx/developers/panel) y crea una aplicación de **Checkout Pro → API de Orders**.
2. Activa las **Credenciales de prueba**, copia el **Access Token** en `MP_ACCESS_TOKEN` dentro de tu `.env` (con `MP_SANDBOX=true`).
3. En la sección **Configuración de webhooks**, registra:
   - URL de producción: `https://<tu-dominio>/api/webhooks/mercadopago`
   - Evento: **Order (`order`)** *(y opcionalmente `payment` por compatibilidad)*
   - Copia la **clave secreta** generada en `MP_WEBHOOK_SECRET`.
4. Al recibir una orden procesada (`processed`) y validar la firma HMAC-SHA256, moneda `MXN` y monto exacto, el pedido pasa a **`confirmado`** y las obras se marcan automáticamente como **`vendida`**. Si el pago falla, expira, se cancela o se reembolsa, las obras se liberan a **`disponible`**.
5. En pruebas locales (`http://127.0.0.1:8000`), la galería omite automáticamente `auto_return` (Mercado Pago exige `https://`); el retorno sincroniza el estado al instante y en producción con HTTPS el webhook lo actualiza en segundo plano.
