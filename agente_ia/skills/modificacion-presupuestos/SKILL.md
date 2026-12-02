---
name: modificacion-presupuestos
description: Modificación de propuestas de presupuestos pendientes y preparación de modificaciones basadas en presupuestos anteriores.
version: 1.0.0
tools:
  - consultar_catalogo
  - modificar_presupuesto
  - preparar_modificacion_presupuesto_anterior
  - consultar_propuesta_actual
intents:
  - modificar_propuesta
  - cambiar_cantidad
  - agregar_item_propuesta
  - quitar_item_propuesta
  - modificar_presupuesto_anterior
  - consultar_propuesta_actual
---

# Skill: Modificación de Presupuestos

## Objetivo
Permitir al cliente realizar cambios en una propuesta de presupuesto pendiente (ajustar cantidades, agregar o remover prendas), consultar el estado actual de la propuesta en curso o tomar un presupuesto anterior como base para generar una nueva propuesta con precios y stock actuales.

## Cuándo activar
- Existe una propuesta pendiente activa en la conversación y el cliente solicita un cambio explícito (cantidades, agregar/quitar prendas).
  Ejemplos: "Cambiá la cantidad de 3 a 2", "Quiero 2 unidades en vez de 3", "Agregá una remera", "Sacá el pantalón", "Modificá la propuesta".
- El cliente solicita consultar o revisar la propuesta activa que está modificando (ej: «mostrame cómo quedó», «ver propuesta actual», «cuál es el total ahora?»).
- El cliente solicita modificar un presupuesto anterior ya verificado (por ejemplo, "Quiero modificar el presupuesto #3", "Quiero modificar mi presupuesto").
- NO activar ante solicitudes de solo visualización de presupuestos históricos («ver historial», «mostrame mis presupuestos anteriores»).

## Herramientas disponibles
- `modificar_presupuesto`: Actualiza la propuesta pendiente en la base de datos permitiendo ajustar cantidades, cambiar talles (`nuevo_talle`), agregar nuevos talles/variantes o quitar items específicos sin afectar a otros talles de la misma prenda.
- `consultar_propuesta_actual`: Consulta y muestra los datos vigentes de la propuesta pendiente en la conversación activa sin requerir verificación de correo.
- `preparar_modificacion_presupuesto_anterior`: Toma un presupuesto anterior existente y verificado del cliente, y prepara una nueva propuesta pendiente usando las prendas originales pero con los precios y stock vigentes.
- `consultar_catalogo`: Solo requerida si el cliente desea incorporar un producto o talle nuevo que no formaba parte de la propuesta previa.

## Reglas de negocio e instrucciones especializadas
1. **Obligatoriedad de ejecución técnica**:
   - Para aplicar modificaciones sobre la propuesta pendiente, es OBLIGATORIO invocar `modificar_presupuesto`.
   - NUNCA afirmar que la propuesta fue modificada si la herramienta `modificar_presupuesto` no fue ejecutada exitosamente.
2. **Eficiencia en cambio de cantidades o talles**:
   - Para cambiar el talle de una prenda existente: indicar `prenda_id`, `talle` actual (si aplica) y `nuevo_talle`. Por ejemplo: `{"prenda_id": id, "talle": "M", "nuevo_talle": "L"}`.
   - Para cambiar la cantidad de un talle concreto: indicar `prenda_id`, `talle` y la nueva `cantidad`. No afecta a otros talles de la misma prenda.
   - Para agregar un nuevo talle de la misma prenda: indicar `prenda_id`, `talle` y `cantidad`.
   - Para quitar un talle: indicar `prenda_id`, `talle` y `cantidad: 0` (o `accion: "quitar"`).
3. **Lista de items y granularidad**:
   - Al invocar `modificar_presupuesto`, se puede enviar la lista de cambios o items a modificar.
   - Si una prenda tiene varios talles en la propuesta, cada uno se gestiona con su talle respectivo.
4. **Presupuesto original intacto**:
   - Al usar `preparar_modificacion_presupuesto_anterior`, el presupuesto original en la base de datos permanece INTACTO (no se altera ni se borra).
   - Se prepara una NUEVA propuesta pendiente.
   - No se descuenta stock en este paso.
5. **Precios y stock vigentes**:
   - Toda modificación y preparación se calcula con los precios unitarios actuales del catálogo, no con precios históricos desactualizados.
6. **Requerimiento de nueva confirmación**:
   - Toda propuesta modificada vuelve al estado de espera de confirmación.
   - Para confirmarla definitivamente, el cliente debe volver a escribir exactamente:
     `CONFIRMAR PRESUPUESTO`
   - Modificar una propuesta nunca crea un presupuesto definitivo de manera automática.

## Flujo típico
- **Para modificar cantidades de propuesta activa**:
  1. Identificar la nueva cantidad solicitada para el producto.
  2. Ejecutar `modificar_presupuesto(items=[{"prenda_id": id, "cantidad": nueva_cant}])`.
  3. Mostrar al cliente el resumen actualizado con el nuevo total real devuelto por la herramienta.
  4. Recordar que para efectivizarlo debe escribir `CONFIRMAR PRESUPUESTO`.
- **Para modificar un presupuesto anterior**:
  1. Asegurar que el correo esté verificado (responsabilidad de historial-presupuestos).
  2. Ejecutar `preparar_modificacion_presupuesto_anterior(presupuesto_id=...)`.
  3. Presentar los productos y el total de la nueva propuesta preparada.
  4. Consultar qué cambios específicos desea realizar.

