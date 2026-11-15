# Aplicación de Tienda Online – Django

## 1. Descripción general

El proyecto consiste en una tienda online de indumentaria desarrollada con Python y Django.

La aplicación permite a los clientes navegar por un catálogo de prendas, consultar productos, buscar artículos, agregar productos al carrito, modificar cantidades, eliminar artículos, realizar compras y pagar mediante Mercado Pago.

El sistema también incorpora un panel de administración para gestionar los productos y los pedidos.

La tienda está integrada con una segunda aplicación llamada `agente_ia`, que proporciona un asistente comercial basado en inteligencia artificial. Ambas aplicaciones comparten la misma base de datos y pueden trabajar sobre los productos y presupuestos de la tienda.

La aplicación principal está organizada dentro del proyecto Django:

`tienda`

Y sus aplicaciones principales son:

- `productos`: administración de la tienda, catálogo, carrito, compras y pedidos.
- `agente_ia`: asistente comercial, conversaciones y presupuestos.

## 2. Tecnologías utilizadas

| Tecnología | Función |
|---|---|
| Python 3.10 | Lenguaje de programación. |
| Django 5.2.17 | Framework principal del backend. |
| SQLite | Base de datos utilizada actualmente. |
| HTML | Estructura de las páginas. |
| CSS | Diseño y presentación de la tienda. |
| JavaScript | Interacciones del lado del navegador. |
| Docker Compose | Ejecución y administración del entorno. |
| Mercado Pago SDK 3.6.0 | Integración con la plataforma de pagos. |
| Mercado Pago Webhooks | Notificaciones y validación de eventos de pago. |

Las credenciales de Mercado Pago y demás configuraciones privadas se almacenan en variables de entorno dentro del archivo `.env`.

Nunca deben incluirse credenciales, tokens o claves privadas en archivos públicos ni en el repositorio.

## 3. Arquitectura general

La tienda utiliza una arquitectura basada en Django.

El backend se encarga de procesar las solicitudes, consultar la base de datos, validar las operaciones y devolver las páginas o respuestas correspondientes.

La arquitectura se divide en las siguientes partes:

### 3.1. Interfaz del usuario

El cliente interactúa con la tienda mediante páginas HTML.

La interfaz permite:

- Visualizar el catálogo.
- Buscar prendas.
- Filtrar productos.
- Consultar detalles.
- Seleccionar cantidades.
- Agregar productos al carrito.
- Modificar el carrito.
- Eliminar productos.
- Completar los datos de compra.
- Iniciar el proceso de pago.
- Consultar el resultado de una compra.

Los estilos visuales se encuentran en los archivos estáticos de la aplicación.

### 3.2. Backend Django

Django administra toda la lógica comercial.

Sus responsabilidades incluyen:

- Consultar productos.
- Validar disponibilidad.
- Administrar el carrito.
- Validar cantidades y stock.
- Procesar el checkout.
- Crear pedidos.
- Registrar los detalles de cada pedido.
- Gestionar los estados de compra.
- Comunicarse con Mercado Pago.
- Procesar las notificaciones de pago.
- Sincronizar los pedidos con los estados informados por Mercado Pago.

### 3.3. Base de datos

La base de datos almacena la información necesaria para el funcionamiento de la tienda.

Entre los datos principales se encuentran:

- Productos.
- Precios.
- Categorías.
- Stock.
- Disponibilidad.
- Pedidos.
- Datos de clientes.
- Detalles de cada pedido.
- Estados de compra.
- Información de seguimiento de pagos.

La base de datos es administrada mediante los modelos de Django y el ORM.

## 4. Catálogo de productos

El catálogo es una de las funcionalidades centrales de la tienda.

Permite mostrar las prendas disponibles y facilitar que el cliente encuentre los productos que desea comprar.

### 4.1. Modelo Prenda

El modelo `Prenda` representa los productos comercializados en la tienda.

Entre sus campos se encuentran:

| Campo | Función |
|---|---|
| `nombre` | Nombre del producto. |
| `descripcion` | Descripción de la prenda. |
| `categoria` | Categoría a la que pertenece. |
| `precio` | Precio de venta. |
| `stock` | Cantidad disponible. |
| `disponible` | Indica si el producto está habilitado para la venta. |
| `imagen` | Imagen asociada al producto. |

### 4.2. Categorías

El catálogo contempla las siguientes categorías:

- Remeras.
- Pantalones.
- Camperas.
- Buzos.
- Calzado.
- Accesorios.
- Otros.

Estas categorías permiten organizar los productos y facilitar la navegación.

### 4.3. Búsqueda y filtros

La tienda dispone de herramientas para localizar productos.

El cliente puede utilizar la búsqueda y los filtros disponibles para encontrar prendas según los criterios implementados en el catálogo.

### 4.4. Paginación

El catálogo utiliza paginación para distribuir los productos en diferentes páginas.

Esto permite evitar que todos los productos se carguen en una única página y facilita la navegación cuando el catálogo crece.

### 4.5. Detalle de producto

Cada producto dispone de una página de detalle.

Desde allí el cliente puede consultar:

- Nombre.
- Descripción.
- Imagen.
- Categoría.
- Precio.
- Disponibilidad.

También puede seleccionar la cantidad que desea agregar al carrito.

## 5. Carrito de compras

La tienda dispone de un carrito que permite reunir los productos seleccionados antes de realizar una compra.

El carrito contempla las siguientes operaciones:

- Agregar productos.
- Actualizar cantidades.
- Eliminar productos.
- Consultar los productos seleccionados.
- Calcular los importes correspondientes.

### 5.1. Validación de cantidades

El sistema debe comprobar que las cantidades solicitadas sean válidas.

No se debe permitir agregar cantidades negativas o superiores al stock disponible.

Las validaciones del backend son las que determinan si una operación puede realizarse.

No se confía únicamente en los controles de la interfaz del navegador.

### 5.2. Actualización del carrito

Cuando el cliente cambia una cantidad o elimina un producto, Django procesa la operación y actualiza la información correspondiente.

El total del carrito se calcula a partir de los productos y cantidades seleccionados.

## 6. Proceso de compra (Checkout)

El checkout permite convertir el carrito en un pedido.

El proceso contempla:

1. El cliente revisa los productos del carrito.
2. Completa los datos solicitados.
3. El sistema valida la información.
4. Comprueba nuevamente la disponibilidad y el stock.
5. Valida el identificador de checkout para evitar procesamientos duplicados.
6. Ejecuta la operación dentro de una transacción de base de datos.
7. Crea el pedido.
8. Registra los detalles correspondientes.
9. Inicia el proceso de pago mediante Mercado Pago.

### 6.1. Datos del cliente

El checkout recopila los datos necesarios para registrar la compra.

El modelo de pedidos contempla:

- Nombre del cliente.
- Correo electrónico.
- Dirección.
- Fecha del pedido.
- Estado.
- Total.

### 6.2. Protección contra compras duplicadas

El checkout utiliza un `checkout_token` para controlar el procesamiento de las solicitudes.

Esto permite evitar que una misma operación se procese repetidamente por reenvíos o solicitudes duplicadas.

### 6.3. Transacciones de base de datos

La creación del pedido y sus detalles se realiza utilizando transacciones atómicas.

Esto permite mantener la integridad de la información cuando ocurre un error durante el proceso.

El sistema debe evitar que se generen pedidos incompletos o que se altere el stock de manera incorrecta.

## 7. Modelo de pedidos

El modelo `Pedido` representa una compra realizada por un cliente.

Entre sus datos se encuentran:

- Nombre del cliente.
- Correo electrónico.
- Dirección.
- Fecha.
- Estado del pedido.
- Total.

Los estados del pedido contemplan:

| Estado | Significado |
|---|---|
| `pendiente` | El pedido todavía no está confirmado. |
| `confirmado` | El pago fue aprobado y el pedido quedó confirmado. |
| `cancelado` | El pedido fue cancelado. |

El pedido también mantiene información relacionada con el estado del pago.

### 7.1. Detalles del pedido

El modelo `DetallePedido` representa los productos incluidos en cada pedido.

Permite registrar qué prendas se compraron, en qué cantidades y los importes correspondientes.

Esta separación permite que un pedido contenga varios productos.

## 8. Integración con Mercado Pago

La tienda incorpora Mercado Pago como plataforma de pagos.

La integración utiliza el SDK oficial de Python instalado en el proyecto.

Versión instalada:

`mercadopago==3.6.0`

La implementación utiliza credenciales configuradas mediante variables de entorno.

### 8.1. Entorno de pruebas

La integración se utiliza en modo de prueba (sandbox) durante el desarrollo.

El objetivo es comprobar el funcionamiento de las operaciones sin realizar compras reales.

Las credenciales de prueba se mantienen separadas de las credenciales de producción.

### 8.2. Inicio del pago

Una vez creado el pedido, el sistema inicia la operación correspondiente con Mercado Pago.

La integración utiliza la información del pedido para relacionar la operación externa con el registro interno de Django.

Entre los datos utilizados se encuentran:

- Identificador del pedido.
- Referencia externa (`external_reference`).
- Importe total.
- Información de la orden de Mercado Pago.

La referencia externa permite relacionar una orden de Mercado Pago con el pedido que existe en Django.

### 8.3. Retorno de Mercado Pago

Después de completar o abandonar el proceso de pago, el cliente regresa a la tienda.

La vista `compra_exitosa` se encarga de recuperar el pedido correspondiente y sincronizar su información con Mercado Pago cuando corresponde.

Para identificar el pedido utiliza los datos disponibles en la sesión, entre ellos:

- `pedido_pago_id`
- `ultimo_pedido_id`
- Referencia externa.
- Identificador de orden.

Si el pedido todavía está pendiente y existe una orden asociada, el sistema puede consultar su estado y sincronizarlo.

El retorno del navegador no se considera, por sí solo, una prueba suficiente de que el pago fue aprobado.

La confirmación debe basarse en la información validada de Mercado Pago.

## 9. Webhooks de Mercado Pago

La tienda dispone de una vista para recibir notificaciones de Mercado Pago.

Los webhooks permiten que Mercado Pago informe cambios en las órdenes y los pagos sin depender exclusivamente del retorno del navegador.

### 9.1. Validación de notificaciones

El webhook implementa controles de seguridad para verificar la autenticidad de las notificaciones.

Entre ellos:

- Validación de la firma.
- Validación del identificador de solicitud (`x-request-id`).
- Validación del identificador del recurso (`data.id`).
- Comprobación de la tolerancia temporal de la firma.
- Consulta de la orden directamente a Mercado Pago.

La validación de firma utiliza el secreto configurado en las variables de entorno.

La tolerancia temporal implementada es de 300 segundos.

### 9.2. Comprobación de la orden

Una vez validada la notificación, Django consulta la orden correspondiente mediante la API de Mercado Pago.

Se comprueba que:

- La orden exista.
- La referencia externa corresponda al pedido.
- El importe coincida.
- La moneda sea ARS.
- El estado de la orden sea el esperado.
- El pago asociado tenga un estado válido.

La implementación contempla los estados `processed` y `accredited` para las órdenes y los pagos, según las condiciones de confirmación del sistema.

### 9.3. Confirmación del pedido

Cuando la información validada indica que el pago fue aprobado, Django actualiza el pedido.

Se registran los datos correspondientes, entre ellos:

- Estado del pedido: `confirmado`.
- Estado del pago: `aprobado`.
- Identificador del pago (`pago_id`).

La actualización se realiza sobre el pedido que corresponde a la referencia externa validada.

### 9.4. Protección frente a notificaciones duplicadas

El sistema contempla la posibilidad de recibir notificaciones repetidas.

Las operaciones deben mantener la integridad del pedido y evitar aplicar dos veces los efectos de una misma confirmación.

La sincronización entre el retorno del navegador y el webhook permite contemplar diferentes momentos de actualización del estado de pago.

## 10. Reintento de pago

La tienda incorpora una funcionalidad para que el cliente pueda volver a intentar pagar un pedido que quedó pendiente.

Esto resulta útil cuando:

- El cliente abandona Mercado Pago.
- La operación no llega a completarse.
- El pago no queda aprobado.
- El cliente desea continuar con la compra.

La funcionalidad utiliza:

- Vista `reintentar_pago`.
- Ruta `compra/reintentar-pago/`.
- Variable de sesión `pedido_pago_reintento_id`.

### 10.1. Comportamiento del reintento

El sistema recupera el pedido pendiente y permite iniciar nuevamente el proceso de pago.

El reintento conserva el pedido original.

No debe crear una nueva compra por el simple hecho de volver a intentar pagar.

Esto permite mantener:

- Los mismos productos.
- Las cantidades originales.
- Los importes registrados.
- La referencia del pedido.

### 10.2. Control del estado

La opción de reintento se presenta cuando corresponde, de acuerdo con el estado del pedido.

No debe ofrecerse como una operación normal para un pedido que ya fue aprobado.

### 10.3. Stock y pagos fallidos

El sistema contempla que abandonar o fallar un proceso de pago no debe producir una confirmación incorrecta de la compra.

Los controles de stock y la confirmación del pedido deben respetar el resultado real del pago.

Las pruebas del proyecto contemplan los casos de abandono y reintento, así como la confirmación posterior de una operación aprobada.

## 11. Plantillas HTML principales

Las plantillas de la tienda se encuentran dentro de:

`productos/templates/productos/`

Entre las plantillas principales se encuentran:

| Archivo | Función |
|---|---|
| `lista_prendas.html` | Muestra el catálogo de productos. |
| `detalle_prenda.html` | Muestra la información de una prenda. |
| `confirmar_compra.html` | Permite revisar y confirmar los datos de la compra. |
| `compra_exitosa.html` | Muestra el resultado y la información del pedido después del retorno del pago. |

La plantilla `compra_exitosa.html` contempla el estado del pago y los detalles del pedido.

También incorpora la posibilidad de volver a intentar el pago cuando el pedido sigue pendiente y corresponde ofrecer esa opción.

## 12. Estilos y archivos estáticos

Los estilos principales de la tienda se encuentran en:

`productos/static/productos/css/tienda.css`

Este archivo contiene las reglas CSS utilizadas para presentar la interfaz de la tienda.

Los archivos estáticos permiten separar el diseño visual de la lógica de Django.

Las modificaciones visuales deben realizarse procurando conservar el funcionamiento de los formularios, botones y componentes existentes.

## 13. Administración de la tienda

Django Admin proporciona una interfaz de administración para gestionar la información comercial.

La administración contempla:

### 13.1. Prendas

Permite gestionar:

- Nombre.
- Descripción.
- Categoría.
- Precio.
- Stock.
- Disponibilidad.
- Imagen.

Desde allí se pueden mantener actualizados los productos que aparecen en el catálogo.

### 13.2. Pedidos

Permite consultar los pedidos registrados en la base de datos.

Se puede revisar la información del cliente, los importes, los estados y los datos relacionados con las compras.

La administración permite realizar tareas de gestión sin tener que modificar directamente la base de datos.

## 14. Integración con el agente de inteligencia artificial

La tienda trabaja junto con la aplicación `agente_ia`.

Ambas aplicaciones comparten el modelo `Prenda` y los datos de la tienda.

Esto permite que el asistente comercial consulte los mismos productos, precios, disponibilidad y stock que utiliza la tienda online.

### 14.1. Funciones compartidas

El agente puede:

- Consultar el catálogo.
- Buscar productos.
- Informar precios reales.
- Consultar disponibilidad.
- Utilizar los identificadores reales de las prendas.
- Preparar presupuestos.
- Modificar propuestas.
- Consultar presupuestos anteriores.
- Generar documentos PDF.

### 14.2. Separación de responsabilidades

La aplicación `productos` administra la tienda y las operaciones de compra.

La aplicación `agente_ia` administra la atención conversacional y los presupuestos.

Aunque ambas comparten información, sus responsabilidades están separadas.

El agente no reemplaza al checkout ni confirma pagos.

Tampoco debe descontar stock por preparar un presupuesto.

La confirmación de una compra y el estado del pago permanecen bajo el control de la aplicación de la tienda y de sus validaciones.

## 15. Seguridad y validaciones

La tienda utiliza controles en el backend para proteger las operaciones comerciales.

Entre las medidas implementadas se encuentran:

- Validación de cantidades.
- Comprobación de stock.
- Validación de datos del cliente.
- Control de solicitudes de checkout duplicadas.
- Uso de transacciones atómicas.
- Relación entre pedidos y órdenes de Mercado Pago mediante referencias externas.
- Validación de firmas de webhooks.
- Comprobación de importes y moneda.
- Sincronización del estado real de los pagos.

La interfaz del navegador no debe considerarse una fuente confiable para determinar precios, stock ni aprobación de pagos.

Las decisiones comerciales deben validarse en Django.

## 16. Estructura principal de archivos

La aplicación se organiza de la siguiente manera:

| Archivo o carpeta | Responsabilidad |
|---|---|
| `productos/models.py` | Modelos de prendas, pedidos y detalles de pedidos. |
| `productos/views.py` | Vistas del catálogo, detalle, carrito, checkout y pagos. |
| `productos/urls.py` | Rutas de la aplicación. |
| `productos/admin.py` | Configuración de la administración. |
| `productos/templates/productos/` | Plantillas HTML de la tienda. |
| `productos/static/productos/css/tienda.css` | Estilos visuales. |
| `tienda/settings.py` | Configuración general de Django. |
| `tienda/urls.py` | Rutas principales del proyecto. |
| `requirements.txt` | Dependencias Python. |
| `.env` | Variables de entorno y credenciales privadas. |
| `docker-compose.yml` | Configuración de los servicios Docker. |

## 17. Entorno de desarrollo y ejecución

El proyecto se ejecuta mediante Docker Compose.

La configuración actual utiliza:

- Servicio: `web`.
- Contenedor: `tienda_django`.
- Puerto: `8000`.
- Aplicación: Django.
- Base de datos: SQLite.
- Archivo de variables de entorno: `.env`.

Comando habitual para iniciar el entorno:

```powershell
docker compose up -d
```

Comprobar el estado de Django:

```powershell
docker compose exec web python manage.py check
```

Abrir una consola interactiva de Django:

```powershell
docker compose exec web python manage.py shell
```

Ejecutar las pruebas:

```powershell
docker compose exec web python manage.py test
```

La configuración de desarrollo utiliza:

- Idioma: `es-ar`.
- Zona horaria: `America/Argentina/Buenos_Aires`.

## 18. Estado funcional de la implementación

Las funcionalidades principales de la tienda se encuentran implementadas:

- Catálogo de prendas.
- Categorías.
- Búsqueda.
- Filtros.
- Paginación.
- Detalle de producto.
- Selección de cantidades.
- Carrito de compras.
- Agregar productos.
- Actualizar cantidades.
- Eliminar productos.
- Validación de stock.
- Checkout.
- Registro de pedidos.
- Registro de detalles de pedidos.
- Integración con Mercado Pago.
- Retorno del proceso de pago.
- Sincronización de órdenes y pagos.
- Webhooks con validación de firma.
- Confirmación de pedidos.
- Reintento de pagos pendientes.
- Administración de prendas y pedidos.
- Integración con el asistente comercial.

El proyecto cuenta con pruebas automatizadas para validar el comportamiento de sus operaciones.

En una ejecución completa anterior se verificaron 57 pruebas exitosas para el proyecto, además de las comprobaciones de Django.

## 19. Posibles mejoras futuras

La arquitectura actual permite incorporar nuevas funcionalidades sin necesidad de reemplazar el funcionamiento existente.

Algunas mejoras posibles son:

- Incorporar talles y colores como variantes reales de productos.
- Implementar gestión de imágenes más avanzada.
- Incorporar control de movimientos de stock.
- Agregar reportes de ventas.
- Incorporar estadísticas comerciales.
- Mejorar la gestión de clientes.
- Agregar seguimiento de pedidos para los clientes.
- Incorporar notificaciones automáticas sobre cambios de estado.
- Mejorar la experiencia de compra desde dispositivos móviles.
- Incorporar nuevos medios de pago.
- Integrar el historial de compras con las recomendaciones del agente IA.

Estas mejoras deben realizarse respetando las operaciones que ya funcionan correctamente.

---

## 20. Conclusión

La aplicación `productos` constituye el núcleo comercial de la tienda online.

Administra el catálogo, el stock, el carrito, los pedidos y el proceso de compra.

La integración con Mercado Pago permite procesar pagos y sincronizar su estado mediante el retorno del cliente y los webhooks.

La integración con `agente_ia` amplía las capacidades de atención al cliente y permite ofrecer presupuestos y documentos PDF utilizando la información real de la tienda.

La arquitectura mantiene una separación clara entre:

- La gestión comercial de la tienda.
- La administración de productos y pedidos.
- El procesamiento de pagos.
- La atención conversacional mediante inteligencia artificial.

De esta manera, Django conserva el control de los datos y las operaciones comerciales, mientras que la interfaz y el agente IA facilitan la interacción con los clientes.