# Documentación Técnica Integral del Agente IA (`agente_ia`)

Documentación técnica de referencia del agente comercial de inteligencia artificial del proyecto Django `tienda`.

---

## Índice

- [A. Descripción general](#a-descripción-general)
- [B. Arquitectura general](#b-arquitectura-general)
- [C. Estructura de archivos](#c-estructura-de-archivos)
- [D. Orquestador (`orchestrator.py`)](#d-orquestador-orchestratorpy)
- [E. Sistema de Policies (`policies.py`)](#e-sistema-de-policies-policiespy)
- [F. Sistema de Skills (`skill_loader.py` y `skills/`)](#f-sistema-de-skills-skill_loaderpy-y-skills)
- [G. Catálogo completo de herramientas (Tools)](#g-catálogo-completo-de-herramientas-tools)
- [H. Modelos y base de datos (`models.py`)](#h-modelos-y-base-de-datos-modelspy)
- [I. Flujos conversacionales completos](#i-flujos-conversacionales-completos)
- [J. Seguridad y reglas de negocio](#j-seguridad-y-reglas-de-negocio)
- [K. Proveedores de inteligencia artificial](#k-proveedores-de-inteligencia-artificial)
- [L. Docker e infraestructura](#l-docker-e-infraestructura)
- [M. Testing y diagnóstico](#m-testing-y-diagnóstico)
- [N. Guía para futuras modificaciones](#n-guía-para-futuras-modificaciones)
- [O. Problemas conocidos y limitaciones](#o-problemas-conocidos-y-limitaciones)

---

## A. Descripción general

`agente_ia` es el asistente comercial conversacional de la tienda online `tienda` (Django 5.2.17 + PostgreSQL 16 + Docker Compose).

- **Qué problemas resuelve:** permite a los clientes consultar el catálogo real (por categoría, marca, talle y color), calcular totales, armar y modificar presupuestos formales con variantes reales (`VariantePrenda`), descargar presupuestos actuales en PDF y consultar/descargar presupuestos históricos previa verificación de identidad por correo electrónico (OTP).
- **Responsabilidades del LLM (Ollama `qwen3:1.7b` / Groq):** interpretar lenguaje natural y redactar respuestas conversacionales cuando no aplica un flujo determinista.
- **Responsabilidades del backend Django + PostgreSQL:** ser la **fuente de verdad comercial** (catálogo, precios, stock, variantes, validaciones, cálculo de subtotales/totales, persistencia de presupuestos, generación de PDF y seguridad OTP).

---

## B. Arquitectura general

```mermaid
flowchart TD
    C["Cliente (Widget Chat)"] --> V["agente_ia/views.py"]
    V --> S["services.conversar_con_agente()"]
    S --> O["orchestrator.AgenteOrquestador"]
    O --> DET{"¿Flujo determinista?"}
    DET -- "Sí (Catálogo/Selección/OTP/PDF/Talles)" --> SRV["Servicios Django (services.py)"]
    DET -- "No" --> SK["SkillSelector + SkillRegistry (skill_loader.py)"]
    SK --> POL["Policies (policies.py)"]
    POL --> LLM["Proveedor LLM (Ollama / Groq)"]
    LLM -- "tool_calls" --> EH["ejecutar_herramienta()"]
    EH --> SRV
    SRV --> DB[("PostgreSQL 16")]
    DB --> SRV
    SRV --> O
    LLM -- "texto + guardrails" --> O
    O --> V
    V --> C
```

---

## C. Estructura de archivos

| Archivo / Directorio | Responsabilidad | Clases / Funciones clave |
|---|---|---|
| `agente_ia/models.py` | Persistencia de conversaciones, mensajes, presupuestos, detalles y verificaciones OTP | `ConfiguracionAgente`, `Conversacion`, `Mensaje`, `Presupuesto`, `DetallePresupuesto`, `VerificacionEmailPresupuesto` |
| `agente_ia/views.py` | Endpoints HTTP del widget de chat y descarga PDF | `iniciar_conversacion`, `enviar_mensaje`, `descargar_presupuesto_pdf` |
| `agente_ia/urls.py` | Rutas del namespace `agente_ia` (`/chat/...`) | `iniciar/`, `enviar/`, `presupuestos/<id>/pdf/` |
| `agente_ia/orchestrator.py` | Ciclo principal del agente, enrutamiento determinista, ejecución de herramientas y guardrails | `AgenteOrquestador`, `conversar`, `ejecutar_ciclo`, `ejecutar_herramienta` |
| `agente_ia/policies.py` | Políticas del sistema y guardrails post-respuesta | `obtener_politicas_sistema`, `validar_politica_verificacion_historial`, `aplicar_guardrail_honestidad_modificacion`, `aplicar_guardrail_enlaces_pdf`, `aplicar_guardrail_honestidad_presupuesto` |
| `agente_ia/skill_loader.py` | Carga y selección dinámica de skills desde `SKILL.md` | `Skill`, `SkillRegistry`, `SkillSelector`, `parsear_skill_md` |
| `agente_ia/skills/` | Instrucciones especializadas en Markdown por dominio | `atencion-cliente`, `catalogo-productos`, `gestion-presupuestos`, `historial-presupuestos`, `modificacion-presupuestos` |
| `agente_ia/services.py` | Lógica de negocio, catálogo, selección informativa, presupuestos, OTP, PDF y cliente IA | `buscar_prendas`, `resolver_consulta_catalogo_directa`, `_resolver_consulta_total_productos`, `resolver_respuesta_a_solicitud_pendiente`, `guardar_presupuesto_pendiente`, `confirmar_presupuesto_pendiente`, `enviar_codigo_verificacion_presupuestos`, `verificar_codigo_presupuestos`, `consultar_presupuestos_anteriores`, `obtener_pdf_presupuesto`, `generar_presupuesto` |
| `agente_ia/tests.py` y `agente_ia/test_arquitectura.py` | Suites de pruebas unitarias, de integración y regresión | `Fase8*`, `Fase81*`, `Fase82*`, `Regresion*`, `FlujoA*`, `DescargaPresupuestoHistorico*`, `VerificacionOTPContinuaHistorialTests`, `Auditoria*` |

---

## D. Orquestador (`orchestrator.py`)

`AgenteOrquestador` recibe el `conversacion_id` y coordina cada turno en `conversar()` → `ejecutar_ciclo()`:

1. **Persistencia del mensaje entrante:** guarda el `Mensaje` del usuario y almacena `self._ultimo_mensaje_usuario`.
2. **Recuperación de contexto:**
   - `recuperar_contexto_verificacion()` → verifica si existe `VerificacionEmailPresupuesto` vigente (`verificado=True`, `fecha_expiracion > now()`) para la `session_key`.
   - `recuperar_contexto_propuesta_activa()` → lee `datos_presupuesto_pendiente` (`items`, `datos_cliente`).
   - `recuperar_historial_mensajes(limite=6)` → últimos 6 mensajes para contexto del LLM.
3. **Prioridad de enrutamiento determinista (antes de llamar al LLM):**
   1. Respuesta a solicitud pendiente de talle (`resolver_respuesta_a_solicitud_pendiente`).
   2. Consulta directa de catálogo, filtros marca+categoría, erratas de marcas, despedidas, presupuesto nuevo, mostrar selección actual y cálculo de totales (`resolver_consulta_catalogo_directa`).
   3. **Flujo B (historial verificado):** descarga directa de presupuesto histórico único o selección entre varios (`#N`, `el primero`, `el segundo`).
   4. **Flujo A (presupuesto actual):** descarga de PDF del presupuesto actual solicitando nombre, apellido y correo electrónico **sin OTP**.
   5. **Formalización determinista:** `"armame un presupuesto"` sobre `seleccion_informativa` acumulada, solicitando talles faltantes secuencialmente.
   6. **Modificaciones deterministas:** `interpretar_y_aplicar_modificacion` (`sacar`, `quitar`, `añadir`, `agregar`, `cambiar`).
   7. **OTP determinista:** ingreso de código de 6 dígitos (valida OTP y continúa automáticamente mostrando el historial), envío de correo para verificación o solicitud de reenvío (`"no me llegó el código"`).
4. **Ciclo LLM + Tools:** si no aplicó un flujo determinista, selecciona la skill (`SkillSelector`), arma el prompt (`construir_prompt_sistema` + `obtener_politicas_sistema`), llama a `obtener_cliente_ia()` y ejecuta `tool_calls` mediante `ejecutar_herramienta()`.
5. **Guardrails finales:** aplica `aplicar_guardrail_enlaces_pdf`, `aplicar_guardrail_honestidad_modificacion`, `aplicar_guardrail_honestidad_presupuesto` y bloqueo de exposición de códigos OTP o mensajes de espera de 10 minutos.

---

## E. Sistema de Policies (`policies.py`)

- `obtener_politicas_sistema()`: inyecta las reglas de veracidad comercial (prohibido inventar productos, precios, talles, colores o stock).
- `validar_politica_verificacion_historial(correo_verificado, nombre_herramienta)`: bloquea herramientas sensibles de historial/PDF si `correo_verificado` es `False`.
- `aplicar_guardrail_honestidad_modificacion(...)`: impide que el modelo afirme haber modificado un presupuesto si no se ejecutó la modificación real en Django.
- `aplicar_guardrail_enlaces_pdf(respuesta_texto, es_solicitud_descarga)`: bloquea URLs inventadas o enlaces PDF no generados por Django.
- `aplicar_guardrail_honestidad_presupuesto(...)`: impide que el modelo afirme haber guardado o confirmado un presupuesto sin ejecución real en PostgreSQL.

---

## F. Sistema de Skills (`skill_loader.py` y `skills/`)

`SkillRegistry` carga todos los archivos `agente_ia/skills/*/SKILL.md` mediante `parsear_skill_md()`. `SkillSelector` selecciona la skill adecuada según palabras clave y estado de la conversación:

| Skill | Directorio | Objetivo | Herramientas habituales |
|---|---|---|---|
| `atencion-cliente` | `skills/atencion-cliente/SKILL.md` | Saludos, orientación general y derivación | `consultar_catalogo` |
| `catalogo-productos` | `skills/catalogo-productos/SKILL.md` | Búsqueda y consulta de prendas, precios, stock y variantes | `consultar_catalogo` |
| `gestion-presupuestos` | `skills/gestion-presupuestos/SKILL.md` | Preparación, datos del cliente y confirmación de presupuestos | `preparar_presupuesto`, `guardar_datos_cliente`, `confirmar_presupuesto`, `consultar_propuesta_actual` |
| `modificacion-presupuestos` | `skills/modificacion-presupuestos/SKILL.md` | Cambios de cantidad, talle, agregado o quita de ítems | `modificar_presupuesto`, `preparar_modificacion_presupuesto_anterior` |
| `historial-presupuestos` | `skills/historial-presupuestos/SKILL.md` | Verificación OTP, consulta de presupuestos anteriores y descarga PDF | `solicitar_codigo_verificacion`, `verificar_codigo_verificacion`, `consultar_presupuestos_anteriores`, `obtener_pdf_presupuesto` |

---

## G. Catálogo completo de herramientas (Tools)

| Nombre exacto | Función ejecutada (`services.py`) | Parámetros | Qué consulta / modifica |
|---|---|---|---|
| `consultar_catalogo` | `consultar_catalogo_para_agente` | `termino`, `talle`, `color` | Consulta `Prenda` y `VariantePrenda` en PostgreSQL |
| `preparar_presupuesto` | `guardar_presupuesto_pendiente` | `items` (`prenda_id`, `variante_id`, `talle`, `cantidad`) | Valida stock/talles y persiste propuesta en `Conversacion.datos_presupuesto_pendiente` |
| `modificar_presupuesto` | `modificar_presupuesto_pendiente` | `items_modificacion` | Actualiza cantidades/talles/ítems de la propuesta pendiente |
| `consultar_propuesta_actual` | `consultar_propuesta_actual` | `conversacion_id` | Lee la propuesta pendiente actual |
| `guardar_datos_cliente` | `guardar_datos_cliente_presupuesto` | `nombre`, `email` | Valida (rechaza placeholders) y guarda datos del cliente |
| `confirmar_presupuesto` | `confirmar_presupuesto_pendiente` | `conversacion_id` | Crea `Presupuesto` y `DetallePresupuesto` en PostgreSQL |
| `cancelar_presupuesto` | `cancelar_presupuesto_pendiente` | `conversacion_id` | Limpia `datos_presupuesto_pendiente` |
| `solicitar_codigo_verificacion` | `enviar_codigo_verificacion_presupuestos` | `email` | Genera OTP (10 min), valida `send_mail() == 1` y guarda `VerificacionEmailPresupuesto` |
| `verificar_codigo_verificacion` | `verificar_codigo_presupuestos` | `email`, `codigo` | Valida hash OTP, extiende vigencia a 24 h y dispara consulta de historial |
| `consultar_presupuestos_anteriores` | `consultar_presupuestos_anteriores` | `conversacion_id` | Lee `Presupuesto` y `DetallePresupuesto` del correo verificado |
| `obtener_pdf_presupuesto` | `obtener_pdf_presupuesto` | `presupuesto_id` | Valida pertenencia/OTP y retorna enlace `/chat/presupuestos/<id>/pdf/` |
| `preparar_modificacion_presupuesto_anterior` | `preparar_modificacion_presupuesto_anterior` | `presupuesto_id` | Carga un presupuesto histórico en propuesta pendiente para modificarlo |

---

## H. Modelos y base de datos (`models.py`)

```mermaid
erDiagram
    Conversacion ||--o{ Mensaje : "tiene"
    Conversacion ||--o{ Presupuesto : "origina"
    Presupuesto ||--|{ DetallePresupuesto : "contiene"
    Prenda ||--o{ VariantePrenda : "tiene"
    Prenda ||--o{ DetallePresupuesto : "referencia"
    VariantePrenda ||--o{ DetallePresupuesto : "referencia"
```

- **`ConfiguracionAgente`:** configuración activa del agente.
- **`Conversacion`:** `id` (UUID/PK), `session_key`, `estado` (`abierta`/`cerrada`), `datos_presupuesto_pendiente` (`JSONField` con `items`, `seleccion_informativa`, `solicitud_pendiente_talle`, `ultimo_catalogo_consultado`, `datos_cliente`, flags de flujo).
- **`Mensaje`:** `conversacion`, `tipo` (`usuario`/`agente`), `contenido`, `fecha_creacion`.
- **`Presupuesto`:** `conversacion`, `nombre_cliente`, `email_cliente`, `observaciones`, `fecha_creacion`, `total`.
- **`DetallePresupuesto`:** `presupuesto`, `prenda`, `variante`, `talle` (histórico), `nombre_prenda`, `cantidad`, `precio_unitario`.
- **`VerificacionEmailPresupuesto`:** `email`, `session_key`, `codigo_hash`, `fecha_creacion`, `fecha_expiracion` (10 min inicial → 24 h al verificar), `usado`, `verificado`.

---

## I. Flujos conversacionales completos

1. **Saludo y atención general:** manejado por `atencion-cliente` + LLM.
2. **Consulta de catálogo y filtros marca+categoría:** `resolver_consulta_catalogo_directa` aplica filtros combinados estrictos en PostgreSQL (`"remeras Adidas"` → solo `categoria="remeras"` con `"adidas"`), corrige erratas conservadoras (`"nick"` → `"nike"`) y guarda `ultimo_catalogo_consultado`.
3. **Selección acumulativa de productos y talles:** `_resolver_consulta_total_productos` acumula productos distintos en `seleccion_informativa` (sin sobrescribir categorías previas). `interpretar_y_aplicar_modificacion` suma, quita o cambia cantidades.
4. **Armado de presupuesto:** `"Armame un presupuesto"` formaliza `seleccion_informativa`; si faltan talles, `solicitud_pendiente_talle` los solicita secuencialmente uno por uno (`"Selecciono XL"`, `"Selecciono 42"`) sin perder la referencia ni consultar el catálogo, y al completarlos genera la propuesta formal con `CONFIRMAR PRESUPUESTO`.
5. **Flujo A (descarga PDF del presupuesto actual, sin OTP):** solicita nombre, apellido y correo electrónico si faltan, valida formato, registra el `Presupuesto` en PostgreSQL y entrega el enlace PDF directamente dentro de la misma `session_key`.
6. **Flujo B (historial y descarga PDF histórica, con OTP):** solicita correo → `enviar_codigo_verificacion_presupuestos` (10 min, máx 3/hora/sesión) → ingreso de OTP de 6 dígitos → `verificar_codigo_presupuestos` (autoriza 24 h en la misma `session_key`) → muestra automáticamente el historial completo → `"Sí, quiero descargar"` (si hay 1 presupuesto, entrega el PDF directo; si hay varios, pregunta cuál y acepta `#N`, `"el primero"`, `"el segundo"`).

---

## J. Seguridad y reglas de negocio

- PostgreSQL es la única fuente de verdad comercial; el agente no puede inventar productos, precios, stock, talles ni colores.
- `generar_presupuesto()` rechaza `items=[]` (`ValidationError`).
- `guardar_datos_cliente_presupuesto()` rechaza placeholders genéricos (`"Cliente"`, `"cliente@example.com"`, etc.).
- El código OTP tiene vigencia de **10 minutos**, límite de **3 solicitudes por hora y sesión**, y se valida mediante hash (`make_password` / `check_password`).
- `send_mail()` debe retornar `1`; si retorna `0` o lanza excepción, la verificación se invalida (`usado=True`) y no se afirma el envío.
- El código OTP nunca se incluye en respuestas, logs ni historial de `Mensaje`.
- La verificación exitosa autoriza **24 horas** únicamente para la misma `session_key`.

---

## K. Proveedores de inteligencia artificial

- **Proveedor por defecto en Docker (`compose.yaml`):** `AGENTE_IA_PROVIDER=ollama`.
- **Modelo Ollama:** `qwen3:1.7b` ejecutándose en el servicio `ollama` (`http://ollama:11434/v1`).
- **Proveedor alternativo:** `groq` (usado en tests automatizados con `-e AGENTE_IA_PROVIDER=groq` y mocks).
- **Variables de entorno (solo nombres):** `AGENTE_IA_PROVIDER`, `OLLAMA_BASE_URL`, `OLLAMA_MODEL`, `GROQ_API_KEY`, `GROQ_MODEL`.

---

## L. Docker e infraestructura

- `compose.yaml` define tres servicios:
  - `web` (`tienda_django`): Django 5.2.17 en puerto `8000:8000`, `depends_on: db (service_healthy)`.
  - `db` (`tienda_postgres`): `postgres:16-alpine` con volumen `postgres_data` y healthcheck `pg_isready`.
  - `ollama` (`tienda_ollama`): `ollama/ollama` con volumen `ollama_data` y reserva GPU NVIDIA.

---

## M. Testing y diagnóstico

Comandos desde PowerShell (siempre dentro del contenedor `web`):

```powershell
# Suite completa sobre PostgreSQL
docker compose exec -e AGENTE_IA_PROVIDER=groq web python manage.py test

# Tests específicos del agente
docker compose exec -e AGENTE_IA_PROVIDER=groq web python manage.py test agente_ia.tests.VerificacionOTPContinuaHistorialTests

# Logs del servicio web
docker compose logs web --tail 50
```

---

## N. Guía para futuras modificaciones

- **Agregar una herramienta:** definirla en `orchestrator.py` (esquema + rama en `ejecutar_herramienta`), implementar la lógica en `services.py` y autorizarla en `SKILL.md` / `policies.py`.
- **Agregar o modificar una skill:** editar `agente_ia/skills/<nombre>/SKILL.md` y verificar `SkillSelector` en `skill_loader.py`.
- **Agregar un flujo determinista:** ubicarlo en `AgenteOrquestador.ejecutar_ciclo()` respetando el orden de prioridad (talles pendientes → catálogo directo → Flujo B historial → Flujo A PDF actual → formalización → modificaciones → OTP) y cubrirlo en `agente_ia/tests.py`.

---

## O. Problemas conocidos y limitaciones

- **Corregidos:** alucinación de productos/OTP con `qwen3:1.7b`, pérdida de contexto en selección de talles, sobrescritura de selección acumulativa, filtros mezclados de marca+categoría, creación de presupuestos vacíos, enrutamiento al catálogo al descargar PDF histórico y continuación automática del historial tras verificar OTP.
- **Limitaciones actuales:** `qwen3:1.7b` (modelo local de 1.7B parámetros) puede omitir `tool_calls` en instrucciones ambiguas; por ello los flujos críticos de negocio y seguridad se resuelven determinísticamente en Django.
