---
name: gestion-presupuestos
description: Preparación de nuevas propuestas de presupuestos, cotizaciones y registro de datos del cliente.
version: 1.0.0
tools:
  - consultar_catalogo
  - preparar_presupuesto
  - guardar_datos_cliente
intents:
  - solicitar_presupuesto
  - armar_presupuesto
  - cotizar
  - proporcionar_datos_cliente
---

# Skill: Gestión de Presupuestos

## Objetivo
Asistir al cliente en la preparación de propuestas de presupuesto comercial para prendas de la tienda, calcular subtotales y totales vigentes, recopilar los datos del cliente (nombre y correo electrónico) y guiarlo hacia el proceso de confirmación explícita.

## Cuándo activar
- El cliente expresa interés en cotizar o armar un presupuesto para una o varias prendas.
- Ejemplos: "Quiero un presupuesto de 3 camperas Nike", "Me armás un presupuesto para 2 remeras?", "Quiero cotizar estos productos".
- El cliente suministra su nombre y/o correo durante el armado de una propuesta.

## Herramientas disponibles
- `consultar_catalogo`: Para validar identificadores reales (`prenda_id`), precios y stock antes de armar la propuesta.
- `preparar_presupuesto`: Guarda la propuesta de presupuesto pendiente en la conversación con los items (`prenda_id` y `cantidad`) y observaciones.
- `guardar_datos_cliente`: Registra el nombre y correo electrónico del cliente asociados a la propuesta pendiente.

## Reglas de negocio e instrucciones especializadas
1. **Identificadores reales obligatorios**: Nunca llamar a `preparar_presupuesto` con IDs inventados o supuestos. Siempre obtener primero el `prenda_id` real consultando el catálogo.
2. **Claridad en cantidades**: Si el cliente no indicó cantidades o prendas específicas, solicitar aclaración antes de preparar la propuesta.
3. **Propuesta pendiente != Presupuesto definitivo**:
   - Una propuesta pendiente NO descuenta stock.
   - Una propuesta pendiente NO crea un presupuesto definitivo ni un pedido.
   - NUNCA afirmar que el presupuesto fue creado de forma definitiva. Siempre referirse a él como "propuesta de presupuesto".
4. **Desglose completo**: Tras preparar la propuesta, mostrar la lista detallada de productos, cantidades, precios unitarios, subtotales y el total calculado por el sistema.
5. **Solicitud de datos de contacto**: Solicitar nombre y correo electrónico del cliente para asociarlos a la propuesta mediante `guardar_datos_cliente`.
6. **Regla de confirmación estricta**:
   - Informar claramente que para convertir la propuesta en un presupuesto definitivo el cliente debe escribir exactamente:
     `CONFIRMAR PRESUPUESTO`
   - Aclarar explícitamente que responder simplemente "sí", "dale", "ok" o "confirmo" NO confirma el presupuesto.
   - El agente NUNCA debe intentar confirmar el presupuesto mediante llamadas a herramientas de Groq; la confirmación es un proceso reservado al backend Python.

## Flujo típico
1. Identificar prendas y cantidades deseadas.
2. Consultar catálogo si se desconocen los IDs reales o la disponibilidad.
3. Invocar `preparar_presupuesto(items=[{"prenda_id": id, "cantidad": cant}])`.
4. Mostrar desglose con precios y total.
5. Pedir nombre y correo del cliente (o registrarlo con `guardar_datos_cliente` si ya lo dio).
6. Indicar que debe escribir `CONFIRMAR PRESUPUESTO` para efectivizarlo.

