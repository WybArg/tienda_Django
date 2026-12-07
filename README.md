# Tienda Online (`tienda`)

Plataforma de comercio electrónico desarrollada con **Django 5.2.17**, **PostgreSQL 16**, **Docker Compose**, integración de pagos con **Mercado Pago** y un **Agente Comercial de Inteligencia Artificial** (`agente_ia`) impulsado por **Ollama (`qwen3:1.7b`)** y **Groq**.

---

## Índice

1. [Presentación del proyecto](#1-presentación-del-proyecto)
2. [Características principales](#2-características-principales)
3. [Tecnologías utilizadas](#3-tecnologías-utilizadas)
4. [Arquitectura general](#4-arquitectura-general)
5. [Estructura de directorios](#5-estructura-de-directorios)
6. [Aplicaciones Django](#6-aplicaciones-django)
7. [Base de datos PostgreSQL](#7-base-de-datos-postgresql)
8. [Catálogo y gestión de productos](#8-catálogo-y-gestión-de-productos)
9. [Carrito, checkout y pedidos](#9-carrito-checkout-y-pedidos)
10. [Integración con Mercado Pago](#10-integración-con-mercado-pago)
11. [Sistema de presupuestos y PDF](#11-sistema-de-presupuestos-y-pdf)
12. [Agente de inteligencia artificial](#12-agente-de-inteligencia-artificial)
13. [Seguridad](#13-seguridad)
14. [Requisitos previos](#14-requisitos-previos)
15. [Instalación y puesta en marcha](#15-instalación-y-puesta-en-marcha)
16. [Docker y servicios](#16-docker-y-servicios)
17. [Variables de entorno](#17-variables-de-entorno)
18. [Pruebas automatizadas](#18-pruebas-automatizadas)
19. [Mantenimiento y diagnóstico](#19-mantenimiento-y-diagnóstico)
20. [Copias de seguridad y recuperación](#20-copias-de-seguridad-y-recuperación)
21. [Guía de desarrollo y ampliación](#21-guía-de-desarrollo-y-ampliación)
22. [Estado y documentación complementaria](#22-estado-y-documentación-complementaria)

---

## 1. Presentación del proyecto

`tienda` es una tienda online de indumentaria y calzado que combina un flujo clásico de e-commerce (catálogo, variantes por talle/color, carrito, checkout y Mercado Pago) con un asistente conversacional de IA capaz de responder consultas reales de stock/precios, armar presupuestos formales, generar PDFs y consultar presupuestos históricos con verificación OTP por correo electrónico.

---

## 2. Características principales

- **Catálogo de productos y categorías:** listado por categorías (`remeras`, `pantalones`, `camperas`, `buzos`, `calzado`, `accesorios`, `otros`), precios y disponibilidad.
- **Detalle de producto con galería de 1 a 3 fotografías:** imagen principal (`Prenda.imagen`) más hasta 2 imágenes adicionales (`ImagenPrenda`), miniaturas interactivas (verticales a la izquierda en escritorio, horizontales debajo en celulares) y modal de ampliación.
- **Variantes, talles, colores y control de stock:** gestión por `VariantePrenda` con descuento atómico de stock (`select_for_update()`) y reposición ante cancelaciones.
- **Carrito de compras, checkout y pedidos:** gestión en sesión, validación de stock en tiempo real y registro de `Pedido` + `DetallePedido`.
- **Integración con Mercado Pago:** creación de preferencias/órdenes, URLs de retorno, sincronización de respaldo y webhooks con validación de firma.
- **Presupuestos y PDF:** armado, modificación, confirmación y generación de comprobantes PDF con **ReportLab**.
- **Agente IA comercial (`agente_ia`):** chat integrado en el frontend que consulta PostgreSQL en tiempo real, mantiene selección acumulativa, solicita talles faltantes y gestiona presupuestos.
- **Historial de presupuestos y verificación OTP:** acceso protegido por código de 6 dígitos enviado por SMTP (vigencia 10 min, autorización 24 h por sesión).
- **Panel de administración Django:** gestión completa de prendas, variantes, imágenes adicionales, pedidos y presupuestos.

---

## 3. Tecnologías utilizadas

| Tecnología | Versión real | Función |
|---|---|---|
| Python | `3.10-slim` (Docker) | Lenguaje base |
| Django | `5.2.17` | Framework web, ORM, Admin y vistas |
| PostgreSQL | `16-alpine` | Base de datos relacional principal |
| psycopg2-binary | `2.9.10` | Controlador PostgreSQL para Django |
| Docker / Docker Compose | v2 (`compose.yaml`) | Contenerización de `web`, `db` y `ollama` |
| Ollama | `ollama/ollama` (`qwen3:1.7b`) | Proveedor LLM local por defecto |
| openai (SDK) | `3.42.1` | Cliente compatible para Ollama y Groq |
| mercadopago | `3.6.0` | SDK de pagos Mercado Pago |
| reportlab | `5.1.0` | Generación de presupuestos en PDF |
| pillow | `12.3.0` | Procesamiento y validación de imágenes |
| python-dotenv | `1.2.4` | Carga de variables de entorno desde `.env` |
| requests | `2.34.2` | Peticiones HTTP y verificación de servicios |

---

## 4. Arquitectura general

```mermaid
flowchart LR
    U["Usuario (Navegador)"] --> W["Django web (:8000)"]
    W --> P["App productos (Catálogo, Carrito, Checkout, MP)"]
    W --> A["App agente_ia (Chat, Orquestador, Skills, Policies)"]
    A --> O["Ollama (:11434) / Groq"]
    P --> DB[("PostgreSQL 16 (:5432)")]
    A --> DB
    P --> MP["Mercado Pago API"]
    A --> SMTP["SMTP (smtp.gmail.com:587)"]
```

---

## 5. Estructura de directorios

```text
tienda/
├── manage.py                  # CLI de administración de Django
├── compose.yaml               # Orquestación Docker (web, db, ollama)
├── Dockerfile                 # Imagen Python 3.10-slim para Django
├── requirements.txt           # Dependencias Python fijadas
├── README.md                  # Documentación general del proyecto
├── AGENTE.md                  # Documentación técnica integral del agente IA
├── tienda/                    # Configuración global (settings.py, urls.py, wsgi.py)
├── productos/                 # App de e-commerce (catálogo, galería, carrito, pedidos, MP)
│   ├── models.py
│   ├── views.py
│   ├── urls.py
│   ├── admin.py
│   ├── tests.py
│   ├── migrations/
│   ├── templates/productos/
│   └── static/productos/css/tienda.css
├── agente_ia/                 # App del agente IA comercial
│   ├── models.py
│   ├── views.py
│   ├── urls.py
│   ├── services.py
│   ├── orchestrator.py
│   ├── policies.py
│   ├── skill_loader.py
│   ├── skills/
│   ├── tests.py
│   └── test_arquitectura.py
└── media/                     # Archivos multimedia subidos (prendas/ y prendas/galeria/)
```

---

## 6. Aplicaciones Django

- **`productos`:** administra `Prenda`, `VariantePrenda`, `ImagenPrenda`, `Pedido` y `DetallePedido`. Implementa catálogo, detalle con galería de 1 a 3 fotos, carrito en sesión, checkout transaccional, webhooks de Mercado Pago y panel Admin.
- **`agente_ia`:** administra `ConfiguracionAgente`, `Conversacion`, `Mensaje`, `Presupuesto`, `DetallePresupuesto` y `VerificacionEmailPresupuesto`. Expone `/chat/iniciar/`, `/chat/enviar/` y `/chat/presupuestos/<id>/pdf/`.

---

## 7. Base de datos PostgreSQL

```mermaid
erDiagram
    Prenda ||--o{ VariantePrenda : "variantes"
    Prenda ||--o{ ImagenPrenda : "imagenes_adicionales"
    Pedido ||--|{ DetallePedido : "detalles"
    Prenda ||--o{ DetallePedido : "referencia"
    VariantePrenda ||--o{ DetallePedido : "referencia"
    Conversacion ||--o{ Mensaje : "mensajes"
    Conversacion ||--o{ Presupuesto : "presupuestos"
    Presupuesto ||--|{ DetallePresupuesto : "detalles"
    Prenda ||--o{ DetallePresupuesto : "referencia"
    VariantePrenda ||--o{ DetallePresupuesto : "referencia"
```

- **Motor:** `django.db.backends.postgresql` (sin fallback silencioso a SQLite; falla con `ImproperlyConfigured` si falta alguna variable `POSTGRES_*`).
- **Persistencia:** volumen Docker `postgres_data` montado en `/var/lib/postgresql/data`.

---

## 8. Catálogo y gestión de productos

- Alta, edición y eliminación desde **Django Admin → Productos → Prendas**.
- Cada `Prenda` posee `imagen` (fotografía principal) y hasta **2 `ImagenPrenda`** adicionales cargadas vía `ImagenPrendaInline` (máximo 3 fotografías en total).
- Las variantes (`VariantePrenda`) administran `talle`, `color`, `sku`, `stock` y `disponible`, sincronizando automáticamente el stock total de la prenda.

---

## 9. Carrito, checkout y pedidos

```mermaid
flowchart TD
    A["Catálogo / Detalle"] --> B["Selección de variante y talle"]
    B --> C["Agregar al carrito (Sesión)"]
    C --> D["Confirmar compra (Checkout)"]
    D --> E["Validación de stock con select_for_update()"]
    E --> F["Creación de Pedido y DetallePedido"]
    F --> G["Descuento de stock por variante"]
    G --> H["Pago con Mercado Pago"]
```

Todas las operaciones críticas de stock y creación de pedidos se ejecutan dentro de `transaction.atomic()` con bloqueo de filas (`select_for_update()`) en PostgreSQL.

---

## 10. Integración con Mercado Pago

- **SDK:** `mercadopago==3.6.0`.
- **Funcionalidades:** creación de orden/preferencia de pago, URLs de retorno, reintento de pago, sincronización de respaldo ante fallos de red y recepción de **webhooks** con validación criptográfica de firma.
- **Credenciales:** configuradas mediante variables de entorno en `.env` (nunca hardcodeadas).

---

## 11. Sistema de presupuestos y PDF

- **Flujo A (presupuesto actual):** el cliente arma su selección en el chat, solicita descargar el PDF, proporciona nombre, apellido y correo electrónico, Django registra el `Presupuesto` en PostgreSQL y entrega el enlace PDF directo dentro de la misma sesión (sin OTP).
- **Flujo B (presupuestos anteriores / historial):** requiere verificación OTP por correo electrónico; tras validar el código, muestra automáticamente el historial y permite descargar el PDF seleccionado.
- **Generación:** `reportlab==5.1.0` genera el PDF incluyendo talles históricos (`DetallePresupuesto.talle`).

---

## 12. Agente de inteligencia artificial

El agente combina enrutamiento determinista en Django (para catálogo real, filtros marca+categoría, selección acumulativa, talles secuenciales, armado de presupuestos, OTP y PDF) con interpretación de lenguaje natural vía **Ollama (`qwen3:1.7b`)** o **Groq**.

Para la documentación técnica exhaustiva de arquitectura, orquestador, policies, skills, herramientas y flujos, consultar **[AGENTE.md](AGENTE.md)**.

---

## 13. Seguridad

- Secretos gestionados exclusivamente en `.env` (excluido del control de versiones).
- Protección CSRF activa en vistas Django.
- Validación de firma en webhooks de Mercado Pago.
- Transacciones atómicas (`select_for_update()`) para prevenir sobreventa de stock.
- Verificación OTP por correo (`make_password`/`check_password`), límite de 3 envíos/hora/sesión, vigencia de 10 minutos, autorización de 24 horas limitada a la misma `session_key` y bloqueo de exposición del OTP en chat/historial.

---

## 14. Requisitos previos

- **Windows** con **PowerShell**.
- **Docker Desktop** y **Docker Compose**.
- **Git** (opcional para clonar).
- GPU NVIDIA / RAM suficiente para ejecutar **Ollama (`qwen3:1.7b`)** en contenedor.

---

## 15. Instalación y puesta en marcha

```powershell
# 1. Ingresar al directorio del proyecto
cd C:\Users\Gamer\Desktop\tienda

# 2. Verificar/crear archivo .env con las variables requeridas (ver sección 17)

# 3. Construir e iniciar los servicios
docker compose up -d --build

# 4. Aplicar migraciones en PostgreSQL
docker compose exec web python manage.py migrate

# 5. Crear superusuario para Django Admin (opcional)
docker compose exec web python manage.py createsuperuser

# 6. Verificar estado del sistema
docker compose exec web python manage.py check
```

- **Tienda:** `http://localhost:8000/`
- **Django Admin:** `http://localhost:8000/admin/`

---

## 16. Docker y servicios

Definidos en [compose.yaml](compose.yaml):

| Servicio | Contenedor | Imagen / Build | Puertos | Volúmenes |
|---|---|---|---|---|
| `web` | `tienda_django` | `Dockerfile` | `8000:8000` | `.:/app` |
| `db` | `tienda_postgres` | `postgres:16-alpine` | `5432/tcp` (interno) | `postgres_data:/var/lib/postgresql/data` |
| `ollama` | `tienda_ollama` | `ollama/ollama` | `127.0.0.1:11434:11434` | `ollama_data:/root/.ollama` |

Comandos frecuentes en PowerShell:

```powershell
docker compose ps
docker compose up -d
docker compose restart
docker compose logs web --tail 50
docker compose logs ollama --tail 50
docker compose exec web python manage.py shell
```

> [!CAUTION]
> **No ejecutar `docker compose down -v`**, ya que elimina los volúmenes persistentes `postgres_data` y `ollama_data`.

---

## 17. Variables de entorno

| Variable | Servicio | Función | Requerida |
|---|---|---|---|
| `POSTGRES_DB` | `db`, `web` | Nombre de la base de datos | Sí |
| `POSTGRES_USER` | `db`, `web` | Usuario de PostgreSQL | Sí |
| `POSTGRES_PASSWORD` | `db`, `web` | Contraseña de PostgreSQL | Sí |
| `POSTGRES_HOST` | `web` | Host del servicio (`db`) | Sí |
| `POSTGRES_PORT` | `web` | Puerto de PostgreSQL (`5432`) | Sí |
| `EMAIL_HOST_USER` | `web` | Cuenta SMTP remitente | Sí (OTP) |
| `EMAIL_HOST_PASSWORD` | `web` | Contraseña de aplicación SMTP | Sí (OTP) |
| `AGENTE_IA_PROVIDER` | `web` | Proveedor LLM (`ollama` o `groq`) | Sí |
| `OLLAMA_BASE_URL` | `web` | URL del servicio Ollama (`http://ollama:11434/v1`) | Opcional |
| `OLLAMA_MODEL` | `web` | Modelo Ollama (`qwen3:1.7b`) | Opcional |
| `GROQ_API_KEY` | `web` | Clave API para Groq (alternativo/tests) | Opcional |
| `MERCADOPAGO_ACCESS_TOKEN` | `web` | Token de acceso de Mercado Pago | Sí (Pagos) |
| `MERCADOPAGO_WEBHOOK_SECRET` | `web` | Secreto para validar firma de webhooks | Sí (Webhooks) |

---

## 18. Pruebas automatizadas

```powershell
# Ejecutar toda la suite de tests sobre PostgreSQL (con proveedor Groq mockeado)
docker compose exec -e AGENTE_IA_PROVIDER=groq web python manage.py test

# Ejecutar tests por aplicación
docker compose exec -e AGENTE_IA_PROVIDER=groq web python manage.py test productos
docker compose exec -e AGENTE_IA_PROVIDER=groq web python manage.py test agente_ia

# Ejecutar una clase de test específica
docker compose exec -e AGENTE_IA_PROVIDER=groq web python manage.py test productos.tests.GaleriaImagenesProductoTests
```

---

## 19. Mantenimiento y diagnóstico

- **Django no inicia / PostgreSQL no conecta:** revisar `docker compose ps` (confirmar que `tienda_postgres` esté `healthy`) y `docker compose logs web --tail 50`.
- **Migraciones pendientes:** ejecutar `docker compose exec web python manage.py showmigrations` y `migrate`.
- **Ollama no responde / modelo faltante:** verificar `docker compose logs ollama --tail 50` y `http://ollama:11434/api/tags`.
- **Correo OTP no se envía:** revisar `EMAIL_HOST_USER`/`EMAIL_HOST_PASSWORD` y logs de `web` buscando `ERROR AL ENVIAR CODIGO`.
- **Imágenes no visibles:** verificar `MEDIA_ROOT` (`/app/media`) y permisos de lectura.

---

## 20. Copias de seguridad y recuperación

```powershell
# Backup de PostgreSQL
docker compose exec -T db pg_dump -U tienda_user tienda_db > backup_tienda.sql

# Restaurar backup (sobrescribe datos actuales)
Get-Content backup_tienda.sql | docker compose exec -T db psql -U tienda_user -d tienda_db
```

Los archivos multimedia se almacenan en `./media/` en el host (montado en `web`), por lo que basta con respaldar esa carpeta junto con el volcado SQL.

---

## 21. Guía de desarrollo y ampliación

- **Productos, categorías o variantes:** editar `productos/models.py`, generar migración (`docker compose exec web python manage.py makemigrations productos`) y aplicarla (`migrate`).
- **Frontend:** editar templates en `productos/templates/productos/` y estilos en `productos/static/productos/css/tienda.css`.
- **Agente IA:** consultar la guía específica en [AGENTE.md](AGENTE.md#n-guía-para-futuras-modificaciones).

---

## 22. Estado y documentación complementaria

- **[AGENTE.md](AGENTE.md):** Documentación técnica integral del agente de inteligencia artificial (`agente_ia`).
