---
name: gestion-presupuestos
description: Preparación de nuevas propuestas de presupuestos, cotizaciones y registro de datos del cliente.
version: 1.0.0
tools:
  - consultar_catalogo
  - preparar_presupuesto
  - guardar_datos_cliente
  - consultar_propuesta_actual
intents:
  - solicitar_presupuesto
  - armar_presupuesto
  - cotizar
  - proporcionar_datos_cliente
  - consultar_propuesta_actual
---

# Skill: Gestión de Presupuestos

## Objetivo
Asistir al cliente en la preparación de propuestas de presupuesto comercial para prendas de la tienda, calcular subtotales y totales vigentes, consultar el estado y desglose de la propuesta actual en curso, recopilar los datos del cliente (nombre y correo electrónico) y guiarlo hacia el proceso de confirmación explícita.

## Cuándo activar
- El cliente expresa interés en cotizar o armar un presupuesto nuevo para una o varias prendas.
- Ejemplos: "Quiero un presupuesto de 3 camperas Nike", "Me armás un presupuesto para 2 remeras?", "Quiero cotizar estos productos".
- El cliente suministra su nombre y/o correo durante el armado de una propuesta.
- El cliente solicita ver, revisar o consultar la propuesta que se está armando en la conversación actual (ej: «mostrame el presupuesto actual», «quiero ver el de ahora», «qué tenemos en la propuesta?», «cuál es el total hasta ahora?», «mostrame lo que llevamos»).
- NO activar ante solicitudes de consulta de presupuestos anteriores o de historial histórico («mostrame mis presupuestos anteriores», «ver historial», «qué presupuestos tengo del mes pasado»).

## Herramientas disponibles
- `consultar_catalogo`: Para validar identificadores reales (`prenda_id`), variantes, talles disponibles, precios y stock antes de armar la propuesta.
- `preparar_presupuesto`: Guarda la propuesta de presupuesto pendiente en la conversación con los items (`prenda_id`, `cantidad`, `talle`, `color`, `variante_id`) y observaciones.
- `guardar_datos_cliente`: Registra el nombre y correo electrónico del cliente asociados a la propuesta pendiente.
- `consultar_propuesta_actual`: Consulta y muestra los datos de la propuesta pendiente en la conversación activa (productos, talles, cantidades, precios y total) sin requerir verificación de correo electrónico.

## Reglas de negocio e instrucciones especializadas
1. **Identificadores reales y talles obligatorios**:
   - Nunca llamar a `preparar_presupuesto` con IDs inventados o supuestos. Siempre obtener primero el `prenda_id` real consultando el catálogo.
   - Si una prenda tiene múltiples talles disponibles y el cliente no indicó qué talle desea, preguntar amablemente qué talle necesita antes de llamar a `preparar_presupuesto`.
   - Si el producto tiene talle «Único», no es necesario forzar la selección de talle.
   - Si el cliente solicita diferentes talles de una misma prenda (ej. 2 en talle M y 3 en talle L), desglosarlos como items independientes en `items`: `[{"prenda_id": id, "talle": "M", "cantidad": 2}, {"prenda_id": id, "talle": "L", "cantidad": 3}]`.
2. **Claridad en cantidades y variantes**: Si el cliente no indicó cantidades o prendas específicas, solicitar aclaración antes de preparar la propuesta. Verificar que la cantidad solicitada no supere el stock del talle elegido.
3. **Propuesta pendiente != Presupuesto definitivo**:
   - Una propuesta pendiente NO descuenta stock.
   - Una propuesta pendiente NO crea un presupuesto definitivo ni un pedido.
   - NUNCA afirmar que el presupuesto fue creado de forma definitiva. Siempre referirse a él como "propuesta de presupuesto".
4. **Desglose completo y consulta de propuesta actual**:
   - Tras preparar la propuesta con `preparar_presupuesto`, mostrar la lista detallada de productos, cantidades, precios unitarios, subtotales y el total calculado por el sistema.
   - Si el cliente solicita ver o consultar la propuesta actual que se está armando («mostrame lo que llevamos», «ver presupuesto actual», etc.), invocar `consultar_propuesta_actual` y presentar el desglose. Para esta operación NUNCA solicitar verificación de correo ni derivar a historial.
5. **Solicitud de datos de contacto**: Solicitar nombre y correo electrónico del cliente para asociarlos a la propuesta mediante `guardar_datos_cliente`.
6. **Regla de confirmación estricta y orden obligatorio**:
   - El agente NUNCA debe pedir que se confirme una propuesta que todavía no está en estado `esperando_confirmacion`.
   - Prohibido indicar la frase `CONFIRMAR PRESUPUESTO` mientras la propuesta esté en estado `esperando_datos_cliente` o si aún no se guardaron nombre y correo.
   - Recién cuando los datos del cliente se hayan guardado exitosamente con `guardar_datos_cliente` y el estado sea `esperando_confirmacion`, se debe indicar que para convertir la propuesta en un presupuesto definitivo el cliente debe escribir exactamente:
     `CONFIRMAR PRESUPUESTO`
   - Aclarar explícitamente que responder simplemente "sí", "dale", "ok" o "confirmo" NO confirma el presupuesto.
   - El agente NUNCA debe intentar confirmar el presupuesto mediante llamadas a herramientas de Groq; la confirmación es un proceso reservado al backend Python.

## Orden obligatorio del flujo de presupuesto
El agente debe respetar estrictamente el siguiente orden secuencial:
1. **Ejecutar `consultar_catalogo` SIEMPRE primero**: Antes de llamar a `preparar_presupuesto`, consultar el catálogo con el nombre de la prenda para obtener su `prenda_id` real. NUNCA inventar ni suponer un `prenda_id`.
2. **Ejecutar `preparar_presupuesto`** con los identificadores reales devueltos por el catálogo: `preparar_presupuesto(items=[{"prenda_id": id, "cantidad": cant}])`.
3. **Verificar que la propuesta se guardó correctamente**: Comprobar que la respuesta de la herramienta contenga `guardado: True` y presentar el desglose al cliente.
4. **Solicitar nombre y correo electrónico**: Pedir los datos de contacto al cliente para vincularlos a la propuesta.
5. **Ejecutar `guardar_datos_cliente`**: Registrar el nombre y correo proporcionados invocando `guardar_datos_cliente(nombre=..., email=...)`.
6. **Verificar que el estado sea `esperando_confirmacion`**: Comprobar que la herramienta devuelva `estado: "esperando_confirmacion"`.
7. **Habilitar la confirmación mediante `CONFIRMAR PRESUPUESTO`**: Recién en este paso, invitar al cliente a escribir exactamente `CONFIRMAR PRESUPUESTO` para efectivizar su presupuesto.

## Regla crítica ante errores de `preparar_presupuesto`
Si `preparar_presupuesto` devuelve un error (ej: "Una o más prendas no están disponibles"), significa que el `prenda_id` utilizado es inválido o no existe en el catálogo actual. En ese caso:
- **OBLIGATORIO**: Ejecutar `consultar_catalogo` con el nombre exacto de la prenda antes de cualquier nuevo intento.
- Usar el `prenda_id` real devuelto por `consultar_catalogo`.
- NUNCA reintentar `preparar_presupuesto` con el mismo ID que ya falló.

