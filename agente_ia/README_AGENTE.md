# Agente de Inteligencia Artificial – Tienda de Ropa

## 1. Descripción general

El proyecto cuenta con un asistente comercial basado en inteligencia artificial, integrado directamente en la tienda online desarrollada con Django.

Su objetivo es atender a los clientes mediante un chat, ayudarlos a encontrar prendas del catálogo, responder consultas comerciales, preparar presupuestos, modificar propuestas existentes, consultar presupuestos anteriores y generar documentos PDF descargables desde la misma conversación.

El agente utiliza un modelo de lenguaje de Groq conectado mediante una API compatible con OpenAI. La inteligencia artificial interpreta los mensajes del cliente y decide cuándo debe utilizar las herramientas disponibles para consultar o ejecutar operaciones en Django.

**El agente no trabaja con información comercial inventada:** los productos, precios, identificadores, cantidades disponibles y presupuestos deben obtenerse de los datos reales de la aplicación.

## 2. Tecnologías utilizadas

| Tecnología | Función |
|---|---|
| Python | Lenguaje principal del proyecto. |
| Django 5.2.17 | Framework backend y administración de la tienda. |
| Groq API | Proveedor de inteligencia artificial. |
| OpenAI Python SDK | Cliente utilizado para comunicarse con Groq mediante su API compatible. |
| Modelo `openai/gpt-oss-20b` | Modelo de lenguaje utilizado por el agente. |
| SQLite | Base de datos del proyecto en la configuración actual. |
| Docker Compose | Entorno de ejecución de la aplicación. |
| Gmail SMTP | Envío de códigos de verificación por correo electrónico. |
| ReportLab | Generación de presupuestos en PDF. |
| JavaScript | Comunicación entre el chat del navegador y Django. |

Las credenciales y configuraciones privadas se almacenan en variables de entorno, dentro del archivo `.env`. No deben incluirse en documentación, código público ni repositorios.

## 3. Comportamiento comercial del agente

El agente se comunica en español argentino, con un tono amable, natural y profesional.

Su comportamiento está orientado a acompañar al cliente durante todo el proceso de consulta y elaboración de presupuestos.

### 3.1. Atención y comprensión del cliente

El agente interpreta lo que necesita el cliente y puede mantener una conversación comercial para determinar:

- Qué tipo de prenda está buscando.
- Qué producto del catálogo le interesa.
- Qué cantidad necesita.
- Qué productos desea combinar.
- Si quiere agregar, quitar o cambiar productos.
- Si desea preparar un presupuesto nuevo.
- Si quiere consultar o modificar un presupuesto anterior.
- Si necesita descargar un presupuesto en PDF.

No debe limitarse a responder preguntas aisladas: debe utilizar el contexto de la conversación para comprender qué está intentando realizar el cliente.

### 3.2. Preguntas cuando falta información

Cuando el cliente no proporciona todos los datos necesarios para preparar un presupuesto, el agente debe solicitar la información faltante antes de continuar.

Por ejemplo:

- Si indica un producto, pero no la cantidad, debe preguntarla.
- Si menciona varias prendas, debe identificar las cantidades de cada una.
- Si la solicitud es ambigua, debe pedir una aclaración.
- Si quiere agregar un producto nuevo, debe consultar primero el catálogo.
- Si desea modificar una cantidad, debe identificar la prenda correspondiente y la nueva cantidad.

El objetivo es evitar presupuestos incompletos o basados en suposiciones.

### 3.3. Consulta de productos

El agente utiliza el catálogo real de Django.

Puede consultar:

- Nombre de las prendas.
- Categorías.
- Precios.
- Disponibilidad.
- Stock registrado.

Las búsquedas se realizan mediante las funciones del servicio de catálogo.

El agente no debe inventar productos ni utilizar identificadores que no hayan sido obtenidos de Django.

### 3.4. Talles, colores y variantes

El catálogo actual no proporciona información estructurada sobre talles y colores.

Por lo tanto:

- El agente no debe inventar talles.
- No debe asegurar que un producto existe en determinado color.
- No debe prometer variantes que no estén registradas.
- Debe explicar al cliente cuando esa información no está disponible en el catálogo.
- Si una solicitud depende de una variante que el sistema no puede comprobar, debe aclararlo antes de elaborar el presupuesto.

Esto evita ofrecer características que la tienda no puede verificar.

### 3.5. Productos sin stock

El agente debe respetar las cantidades disponibles registradas en Django.

No debe asegurar que un producto puede presupuestarse en una cantidad superior al stock disponible.

Cuando no hay stock suficiente, debe informar la situación y no presentar la cantidad solicitada como disponible.

El stock se consulta desde el sistema de productos, no desde el conocimiento del modelo de inteligencia artificial.

## 4. Elaboración de presupuestos

El agente puede preparar propuestas de presupuesto a partir de los productos del catálogo.

El proceso es el siguiente:

1. El cliente solicita un presupuesto.
2. El agente identifica los productos y las cantidades.
3. Consulta el catálogo para obtener los identificadores reales.
4. Comprueba la disponibilidad y el stock.
5. Prepara una propuesta pendiente.
6. Solicita los datos del cliente cuando son necesarios.
7. Presenta la propuesta para que el cliente la revise.
8. Espera la confirmación explícita del cliente.

La propuesta pendiente se almacena temporalmente en `Conversacion.datos_presupuesto_pendiente`.

**Confirmación del presupuesto**

La creación definitiva del presupuesto requiere la confirmación expresa del cliente mediante la frase:

`CONFIRMAR PRESUPUESTO`

La preparación de una propuesta no equivale a confirmar una compra.

La creación de un presupuesto tampoco genera automáticamente un pedido ni descuenta stock.

## 5. Modificación de presupuestos pendientes

El cliente puede solicitar cambios en una propuesta que todavía no fue confirmada.

El agente puede:

- Cambiar cantidades.
- Agregar productos.
- Quitar productos.
- Actualizar observaciones.
- Volver a consultar el catálogo cuando necesita incorporar una prenda nueva.

La modificación se procesa mediante `modificar_presupuesto_pendiente`.

El sistema vuelve a validar los productos y las cantidades.

La propuesta debe actualizarse con los cambios solicitados y el agente debe comunicar el resultado real de la operación, sin afirmar que una modificación se realizó si Django devolvió un error.

## 6. Memoria e historial de clientes

### 6.1. Memoria de conversaciones

El sistema utiliza la base de datos de Django para conservar la información de las conversaciones.

No depende exclusivamente de la memoria interna del modelo de inteligencia artificial.

La información se organiza mediante los siguientes elementos:

- `Conversacion`: identifica la conversación y su sesión.
- `Mensaje`: almacena los mensajes del cliente y las respuestas del agente.
- `session_key`: permite relacionar la conversación con la sesión del navegador.

La función `iniciar_chat` crea una conversación o recupera una conversación abierta asociada a la sesión actual.

Esto permite mantener el contexto mientras se utiliza la misma sesión y conservar el historial registrado en la base de datos.

### 6.2. Historial de presupuestos

Los presupuestos definitivos se conservan en la base de datos.

El cliente puede consultar sus presupuestos anteriores mediante su correo electrónico, previa verificación de identidad.

El agente puede recuperar información como:

- Número o identificador del presupuesto.
- Productos incluidos.
- Cantidades.
- Precios unitarios históricos.
- Total.
- Fecha de creación.
- Estado.

### 6.3. Verificación de identidad

Para consultar presupuestos anteriores o realizar operaciones sobre ellos, el sistema utiliza una verificación por correo electrónico.

El procedimiento es:

1. El cliente proporciona su correo.
2. Django genera un código de seis dígitos.
3. El código se envía mediante Gmail SMTP.
4. El cliente introduce el código en el chat.
5. Django verifica el código y la sesión.
6. Si es correcto, autoriza las operaciones protegidas.

Características de seguridad:

- El código se almacena mediante un hash.
- El código pendiente vence a los 10 minutos.
- Se limita la cantidad de solicitudes y de intentos.
- Una verificación exitosa autoriza consultas y modificaciones durante 24 horas en la misma sesión.
- La autorización se comprueba nuevamente al ejecutar cada operación protegida.

La verificación evita que una persona pueda consultar o modificar presupuestos pertenecientes a otro correo electrónico.

### 6.4. Modificación de presupuestos anteriores

El cliente puede solicitar modificar un presupuesto que ya había generado.

El procedimiento es:

1. Se comprueba que el correo esté verificado.
2. Se consulta el historial de presupuestos.
3. El cliente selecciona el presupuesto que desea modificar.
4. Django comprueba que el presupuesto pertenezca al correo verificado.
5. Se prepara una nueva propuesta basada en ese presupuesto.
6. Se utilizan los precios y el stock actuales.
7. El cliente puede modificar productos y cantidades.
8. La nueva propuesta requiere confirmación expresa.

**Importante:** el presupuesto original no se sobrescribe ni se elimina. La modificación genera una nueva propuesta y conserva el historial anterior.

### 6.5. Diferencia entre memoria conversacional y memoria persistente

La memoria del agente se implementa principalmente mediante los registros persistentes de Django.

Esto significa que:

- Las conversaciones quedan almacenadas.
- Los presupuestos quedan almacenados.
- Los detalles de cada presupuesto conservan sus precios históricos.
- El cliente puede recuperar presupuestos anteriores mediante su identidad verificada.

No debe confundirse este mecanismo con una memoria autónoma e ilimitada del modelo de lenguaje.

La recuperación del contexto depende de la conversación disponible, de la sesión y de las operaciones de consulta que el agente ejecuta sobre la base de datos.

## 7. Generación y descarga de presupuestos PDF

El sistema permite generar documentos PDF a partir de presupuestos existentes.

La generación se implementa en:

`agente_ia/pdf_presupuestos.py`

Se utiliza la biblioteca ReportLab.

### 7.1. Información incluida en el PDF

El documento contiene:

- Título: PRESUPUESTO.
- Número del presupuesto.
- Fecha de emisión.
- Nombre del cliente.
- Correo electrónico.
- Detalle de productos.
- Cantidades.
- Precios unitarios.
- Subtotales.
- Total general.
- Estado.
- Fecha de vencimiento, si corresponde.
- Observaciones, cuando existen.

Los importes se muestran con formato argentino.

### 7.2. Precios históricos

Una característica importante es que el PDF utiliza los datos históricos almacenados en cada `DetallePresupuesto`:

- `nombre_prenda`
- `cantidad`
- `precio_unitario`

No utiliza el precio actual del catálogo para reconstruir presupuestos anteriores.

Esto permite conservar la información económica con la que se generó cada presupuesto, aunque el precio de una prenda cambie posteriormente.

### 7.3. Descarga desde el chat

La función `generar_pdf_presupuesto` crea el documento en memoria y devuelve sus bytes.

La vista `descargar_presupuesto_pdf`:

1. Comprueba que exista una sesión.
2. Comprueba que haya una verificación de correo vigente.
3. Busca el presupuesto solicitado.
4. Comprueba que pertenezca al correo verificado.
5. Genera el PDF.
6. Devuelve el archivo como descarga mediante `FileResponse`.

La dirección utilizada es:

`/chat/presupuestos/<presupuesto_id>/pdf/`

El archivo no necesita guardarse permanentemente en el servidor: se genera cuando el cliente lo solicita.

### 7.4. Entrega por el mismo chat

El agente dispone de la herramienta `obtener_pdf_presupuesto`.

Cuando el cliente solicita descargar un presupuesto:

1. Groq identifica el presupuesto solicitado.
2. Django verifica la identidad y la propiedad del presupuesto.
3. La herramienta devuelve un enlace de descarga.
4. Groq presenta el enlace en la conversación.
5. El cliente hace clic y descarga el documento.

El PDF se entrega mediante un enlace dentro del mismo chat.

**No se envía automáticamente el PDF por correo electrónico.**

## 8. Herramientas disponibles para el agente

Las herramientas son funciones que el modelo puede solicitar ejecutar. La operación real se realiza en Django.

El modelo no tiene acceso directo e ilimitado a la base de datos: solicita operaciones mediante herramientas definidas y Django controla su ejecución.

| Herramienta | Función |
|---|---|
| `consultar_catalogo` | Busca prendas reales del catálogo. |
| `preparar_presupuesto` | Prepara una nueva propuesta pendiente. |
| `modificar_presupuesto` | Modifica una propuesta pendiente. |
| `guardar_datos_cliente` | Guarda nombre y correo del cliente. |
| `consultar_presupuestos_anteriores` | Recupera el historial del cliente verificado. |
| `preparar_modificacion_presupuesto_anterior` | Prepara una nueva propuesta basada en un presupuesto anterior. |
| `solicitar_codigo_verificacion` | Envía un código de verificación por correo. |
| `verificar_codigo_verificacion` | Comprueba el código recibido. |
| `obtener_pdf_presupuesto` | Obtiene un enlace protegido para descargar un presupuesto en PDF. |

### 8.1. Ejecución de herramientas

Las herramientas se declaran en la lista `herramientas` de `agente_ia/services.py`.

Cada herramienta contiene:

- Nombre.
- Descripción.
- Parámetros.
- Tipos de datos.
- Campos obligatorios.
- Restricciones de argumentos.

Groq recibe estas definiciones y puede devolver una o varias llamadas a herramientas.

Django procesa las llamadas mediante el ciclo:

`for llamada in mensaje_modelo.tool_calls:`

El ejecutor:

1. Lee los argumentos enviados por el modelo.
2. Los convierte desde JSON.
3. Identifica la herramienta solicitada.
4. Ejecuta la función correspondiente.
5. Captura errores controlados.
6. Devuelve el resultado a Groq.
7. Permite que el modelo genere la respuesta final al cliente.

Las operaciones sensibles se validan nuevamente en el backend. La descripción de una herramienta no reemplaza los controles de seguridad de Django.

## 9. Arquitectura general

La arquitectura se divide en cuatro capas principales.

### 9.1. Interfaz del cliente

El navegador contiene:

- Ventana del chat.
- Botón para abrir y cerrar el chat.
- Campo para escribir mensajes.
- Área donde se muestran las conversaciones.
- JavaScript para enviar y recibir mensajes.

Archivo JavaScript del chat:

`agente_ia/static/agente_ia/js/`

El JavaScript utiliza `fetch()` para comunicarse con Django.

Rutas principales:

- `/chat/iniciar/`
- `/chat/enviar/`

El método `agregarMensaje()` muestra los mensajes y convierte los enlaces de descarga autorizados en enlaces HTML clickeables mediante creación de elementos DOM.

### 9.2. Backend Django

Django recibe las solicitudes del navegador y ejecuta las operaciones correspondientes.

Archivos principales:

- `agente_ia/views.py`
- `agente_ia/urls.py`
- `agente_ia/services.py`
- `agente_ia/models.py`
- `agente_ia/pdf_presupuestos.py`

Responsabilidades:

- Administrar sesiones.
- Crear y recuperar conversaciones.
- Guardar mensajes.
- Comunicarse con Groq.
- Ejecutar herramientas.
- Consultar productos.
- Administrar presupuestos.
- Verificar correos.
- Proteger el acceso al historial.
- Generar y entregar documentos PDF.

### 9.3. Inteligencia artificial

Groq recibe:

- Las instrucciones generales del agente.
- El contexto de la conversación disponible.
- Las herramientas declaradas.
- Los mensajes del cliente.

El modelo interpreta la intención y decide si responde directamente o solicita ejecutar una herramienta.

Groq no reemplaza a Django como fuente de información comercial ni como responsable de las operaciones.

### 9.4. Persistencia de datos

La base de datos almacena:

- Conversaciones.
- Mensajes.
- Presupuestos.
- Detalles de presupuestos.
- Verificaciones de correo.

Django mantiene la integridad de los datos y realiza las validaciones necesarias.

## 10. Modelos principales

### Conversacion

Representa una conversación con el asistente.

Incluye información como:

- Identificador.
- Clave de sesión.
- Nombre del cliente.
- Correo electrónico.
- Datos del presupuesto pendiente.
- Estado de la conversación.

### Mensaje

Almacena los mensajes de la conversación.

Permite conservar el historial de lo que escribió el cliente y de las respuestas del agente.

### Presupuesto

Representa un presupuesto definitivo generado después de la confirmación del cliente.

Incluye:

- Conversación asociada, cuando corresponde.
- Nombre del cliente.
- Correo electrónico.
- Estado.
- Fecha de creación.
- Fecha de vencimiento.
- Observaciones.
- Total calculado a partir de sus detalles.

### DetallePresupuesto

Representa cada producto incluido en un presupuesto.

Conserva:

- Producto asociado.
- Nombre histórico de la prenda.
- Cantidad.
- Precio unitario histórico.
- Subtotal calculado.

### VerificacionEmailPresupuesto

Administra las verificaciones de identidad por correo electrónico.

Incluye información de sesión, correo, hash del código, vencimiento, intentos y estado de verificación.

## 11. Seguridad y límites operativos

El agente debe respetar las siguientes reglas:

- No inventar productos.
- No inventar precios.
- No inventar stock.
- No inventar talles ni colores.
- No afirmar que una operación se realizó sin confirmación de Django.
- No confirmar compras ni pagos.
- No solicitar información bancaria ni datos de tarjetas.
- No permitir consultar presupuestos de otro cliente.
- No permitir modificar presupuestos ajenos.
- No permitir descargar documentos sin autorización vigente.
- No modificar el presupuesto original cuando se solicita una modificación histórica.
- No descontar stock por preparar o confirmar un presupuesto.

Las operaciones comerciales y las validaciones de seguridad se realizan en el backend.

## 12. Flujo completo de atención

Un ejemplo de funcionamiento general:

**Cliente:** Hola, quiero comprar camperas.

**Agente:** ¡Hola! Claro, puedo ayudarte. ¿Qué tipo de campera estás buscando?

**Cliente:** Quiero dos camperas Nike.

**Agente:** Consulta el catálogo para identificar los productos reales. Si hay más de una opción, pregunta cuál desea.

**Cliente:** Quiero la Campera Nike Club Pro Hombre.

**Agente:** Comprueba el producto y el stock. Si falta algún dato, pregunta antes de preparar el presupuesto.

**Cliente:** Preparame el presupuesto.

**Agente:** Prepara la propuesta y solicita los datos del cliente cuando corresponda.

**Cliente:** CONFIRMAR PRESUPUESTO.

**Agente:** Confirma la creación del presupuesto mediante Django y comunica el resultado.

**Cliente:** Quiero descargarlo en PDF.

**Agente:** Ejecuta `obtener_pdf_presupuesto`, verifica la autorización y entrega el enlace de descarga en el chat.

## 13. Archivos principales del agente

| Archivo | Responsabilidad |
|---|---|
| `agente_ia/models.py` | Modelos de conversaciones, mensajes, presupuestos y verificaciones. |
| `agente_ia/views.py` | Recepción de mensajes, inicio del chat y descarga de PDF. |
| `agente_ia/services.py` | Lógica comercial, comunicación con Groq y ejecución de herramientas. |
| `agente_ia/urls.py` | Rutas del chat y de descarga de presupuestos. |
| `agente_ia/pdf_presupuestos.py` | Generación de documentos PDF. |
| `agente_ia/tests.py` | Pruebas automatizadas del agente. |
| `agente_ia/static/agente_ia/js/` | Interfaz y comunicación JavaScript del chat. |
| `requirements.txt` | Dependencias Python del proyecto. |
| `.env` | Credenciales y configuración privada. |

## 14. Estado funcional de la implementación

Las siguientes funcionalidades están implementadas y probadas en el proyecto:

- Chat comercial integrado en la tienda.
- Comunicación con Groq.
- Consulta del catálogo real.
- Preparación de presupuestos.
- Validación de productos y stock.
- Modificación de propuestas pendientes.
- Confirmación explícita de presupuestos.
- Almacenamiento de conversaciones y mensajes.
- Verificación de identidad mediante correo electrónico.
- Consulta del historial de presupuestos.
- Modificación de presupuestos anteriores sin alterar los originales.
- Conservación de precios históricos.
- Generación de PDF con ReportLab.
- Descarga protegida de presupuestos.
- Entrega de enlaces PDF clickeables desde el chat.

Las pruebas automatizadas existentes se ejecutan mediante:

```powershell
docker compose exec web python manage.py check
```

```powershell
docker compose exec web python manage.py test agente_ia
```

```powershell
docker compose exec web python manage.py test
```

## 15. Posibles mejoras futuras

La arquitectura permite incorporar nuevas funcionalidades sin necesidad de reemplazar el funcionamiento actual.

Algunas mejoras posibles:

- Incorporar talles y colores estructurados al catálogo.
- Agregar imágenes de productos dentro de las respuestas del agente.
- Mejorar la recuperación del contexto de conversaciones anteriores.
- Permitir recuperar conversaciones anteriores después de cerrar la sesión o cambiar de dispositivo, previa identificación del cliente.
- Incorporar envío del PDF por correo electrónico, si se desea.
- Agregar estadísticas de consultas y presupuestos.
- Incorporar seguimiento del estado de presupuestos.
- Mejorar las recomendaciones de productos según el historial del cliente.

Estas mejoras deben implementarse sin alterar innecesariamente las funcionalidades comerciales que ya están operativas.

---

**Conclusión**

El agente de inteligencia artificial es un asistente comercial integrado con Django, no un simple chatbot de respuestas automáticas.

Combina interpretación del lenguaje natural mediante Groq, operaciones reales mediante herramientas, persistencia de información en la base de datos, verificación de identidad y generación de documentos PDF.

Su principal característica es que la inteligencia artificial comprende las solicitudes del cliente, pero las operaciones comerciales, los datos, las autorizaciones y las validaciones permanecen bajo el control del backend Django.