---
name: historial-presupuestos
description: Consulta de historial de presupuestos anteriores, verificación de identidad por correo y descarga de presupuestos en PDF.
version: 1.0.0
tools:
  - solicitar_codigo_verificacion
  - verificar_codigo_verificacion
  - consultar_presupuestos_anteriores
  - obtener_pdf_presupuesto
intents:
  - consultar_historial
  - solicitar_codigo_correo
  - verificar_codigo
  - descargar_pdf
  - ver_presupuestos_anteriores
---

# Skill: Historial y Verificación de Presupuestos

## Objetivo
Gestionar de forma segura el acceso al historial de presupuestos de un cliente, autenticar su identidad mediante códigos de un solo uso enviados por correo electrónico y facilitar la descarga oficial de presupuestos en formato PDF.

## Cuándo activar
- El cliente pide ver, mostrar o consultar sus presupuestos (ej. «mostrame el presupuesto», «quiero ver mi presupuesto», «qué presupuestos tengo», «el presupuesto que hice el mes pasado»).
- El cliente pide ver sus presupuestos anteriores o su historial.
- El cliente solicita descargar o recibir un presupuesto en PDF.
- El cliente proporciona un correo electrónico para verificar su identidad o ingresa el código numérico de 6 dígitos recibido.
- El cliente quiere modificar un presupuesto anterior pero todavía no verificó su identidad.

## Herramientas disponibles
- `solicitar_codigo_verificacion`: Envía un código OTP de 6 dígitos al correo especificado si existen presupuestos asociados a ese correo. Válido por 10 minutos (máximo 3 solicitudes por hora).
- `verificar_codigo_verificacion`: Valida el código de 6 dígitos. Si es correcto, autoriza la sesión durante 24 horas.
- `consultar_presupuestos_anteriores`: Devuelve la lista de presupuestos asociados al correo verificado (número, fecha, estado, productos y total).
- `obtener_pdf_presupuesto`: Genera y retorna el enlace oficial descargable de un presupuesto en PDF.

## Reglas de negocio e instrucciones especializadas
1. **Verificación previa obligatoria**:
   - Para consultar el historial de presupuestos o descargar un PDF, el correo debe estar previamente verificado en la sesión.
   - Si no está verificado, solicitar el correo e invocar `solicitar_codigo_verificacion`.
   - NUNCA consultar presupuestos ni devolver datos privados si la sesión no está autorizada.
2. **Sin enlaces inventados ni ficticios**:
   - PROHIBIDO inventar URLs, rutas ficticias (`/api/v1/...`, dominios externos, etc.).
   - Todo enlace a PDF debe provenir exclusivamente de `obtener_pdf_presupuesto`.
3. **No prometer envíos por correo de PDFs**:
   - La herramienta genera un enlace de descarga en la plataforma; no afirmar que el archivo fue enviado como adjunto al correo.
4. **Respeto a errores de verificación**:
   - Si `solicitar_codigo_verificacion` informa que no hay presupuestos asociados a ese correo, comunicar exactamente esa situación al cliente y no afirmar que se envió un código.
5. **Consultar no es modificar**:
   - Consultar o mostrar presupuestos del historial (ej. «mostrame el presupuesto», «quiero ver mi presupuesto», «qué presupuestos tengo») es una operación de consulta/solo lectura.
   - NUNCA interpretar una consulta de visualización como una solicitud de modificación de propuesta ni pedir al cliente prendas o cantidades para modificar cuando solo quiere ver su presupuesto o historial.
   - Con correo verificado, es obligatorio utilizar la herramienta `consultar_presupuestos_anteriores` para obtener los datos reales desde la base de datos. Si no hay presupuestos, comunicarlo con claridad sin inventar registros.

## Flujo típico
- **Consulta de Historial**:
  1. Si no está verificado: pedir correo -> `solicitar_codigo_verificacion` -> cliente da código -> `verificar_codigo_verificacion`.
  2. Con sesión verificada: ejecutar `consultar_presupuestos_anteriores()`.
  3. Informar número, fecha, estado, detalle de prendas y total de cada presupuesto.
- **Descarga de PDF**:
  1. Con sesión verificada e ID de presupuesto conocido: ejecutar `obtener_pdf_presupuesto(presupuesto_id=...)`.
  2. Proveer el enlace de descarga oficial devuelto por la herramienta.

