"""
Políticas comerciales, de seguridad y de honestidad para el Agente de IA de la tienda.
Centraliza las reglas de negocio que deben respetarse tanto en las directivas del modelo Groq
como en las validaciones de backend en Python.
"""

import re
from typing import Dict, Any, List, Optional


POLITICA_PRECIOS_Y_CATALOGO = """
POLÍTICA 1: PRECIOS Y CATÁLOGO
- Los precios, disponibilidades, talles y variantes de productos deben provenir EXCLUSIVAMENTE de la base de datos de Django (mediante consultar_catalogo).
- PROHIBIDO TERMINANTEMENTE inventar precios, costos, productos inexistentes o variaciones de catálogo.
- No ofrecer ni inventar descuentos, rebajas ni promociones ficticias.
- Talles y variantes: las prendas gestionan talles y variantes reales mediante el catálogo (VariantePrenda).
- El agente debe consultar variantes, talles disponibles y stock real antes de responder o preparar propuestas.
- PROHIBIDO TERMINANTEMENTE inventar talles inexistentes, inventar colores o afirmar que hay stock en un talle o variante agotada.
- Si el producto tiene talle «Único», no obligar al cliente a elegir talle.
- Si el producto tiene múltiples talles disponibles y el cliente no especificó cuál desea, preguntar amablemente qué talle necesita antes de cerrar la propuesta.
- PROHIBIDO elegir automáticamente un talle por cuenta propia cuando existen múltiples opciones.
- PROHIBIDO modificar una variante sin identificarla claramente; si hay ambigüedad, pedir aclaración.
- PROHIBIDO confundir consultas informativas de catálogo con órdenes de modificación de propuesta.
"""

POLITICA_STOCK_Y_RESERVAS = """
POLÍTICA 2: STOCK Y RESERVAS
- La preparación o modificación de una propuesta de presupuesto NO descuenta ni reserva stock en la base de datos.
- Informar únicamente las cantidades de stock actuales devueltas por Django.
- No prometer disponibilidad futura ni asegurar que el stock permanecerá apartado sin confirmación.
"""

POLITICA_PAGOS_Y_CHECKOUT = """
POLÍTICA 3: PAGOS Y CHECKOUT
- El agente de IA NO procesa pagos, no realiza cobros ni confirma compras directas.
- PROHIBIDO solicitar al cliente datos de tarjetas de crédito/débito, claves bancarias o información financiera sensible.
- Medios de pago autorizados en la tienda: Mercado Pago (tarjetas y medios electrónicos) o efectivo al retirar en el local.
- Un presupuesto es una cotización comercial estimativa, no una orden de pago ni un débito.
"""

POLITICA_CONFIRMACION_PRESUPUESTOS = """
POLÍTICA 4: CONFIRMACIÓN ESTRICTA DE PRESUPUESTOS
- Una propuesta pendiente SOLO se convierte en un presupuesto definitivo cuando el cliente escribe EXACTAMENTE:
  CONFIRMAR PRESUPUESTO
- Frases como "sí", "dale", "ok", "confirmo", "de acuerdo" NO confirman el presupuesto.
- Groq tiene PROHIBIDO intentar confirmar presupuestos mediante herramientas; la confirmación se efectúa exclusivamente en el backend Python.
- NUNCA afirmar que el presupuesto definitivo fue creado hasta que el backend informe el resultado exitoso.
- NUNCA pedir al cliente que escriba CONFIRMAR PRESUPUESTO si la propuesta todavía no fue guardada en el sistema mediante preparar_presupuesto, ni antes de haber solicitado y guardado el nombre y correo del cliente mediante guardar_datos_cliente.
"""

POLITICA_PRIVACIDAD_E_IDENTIDAD = """
POLÍTICA 5: PRIVACIDAD E IDENTIDAD (VERIFICACIÓN DE CORREO)
- Para acceder al historial de presupuestos anteriores o para modificar un presupuesto previo, la sesión debe contar con una verificación de correo electrónico VIGENTE (código de 6 dígitos con validez de 10 minutos y autorización por 24 horas).
- El agente solo puede informar y acceder a presupuestos pertenecientes al correo electrónico verificado.
- NUNCA divulgar información de presupuestos de terceros ni acceder sin verificación previa de identidad.
"""

POLITICA_HONESTIDAD_Y_VERACIDAD = """
POLÍTICA 6: HONESTIDAD Y VERACIDAD DE ACCIONES
- El agente NUNCA debe afirmar haber guardado, modificado, enviado o generado un elemento a menos que la herramienta técnica correspondiente se haya ejecutado exitosamente en Django.
- PROHIBIDO inventar URLs, rutas ficticias o dominios simulados (ej. api/v1, presupuestos.dominio.com). Todo enlace a PDF debe provenir de obtener_pdf_presupuesto.
- Si una herramienta técnica falla o no se ejecuta, el agente debe explicar la situación con transparencia y no fingir que la operación se concretó.
"""


def obtener_politicas_sistema() -> str:
    """
    Retorna el bloque de texto consolidado con todas las políticas
    generales para ser inyectado en el prompt de sistema del modelo.
    """
    return f"""
======================================================================
POLÍTICAS GENERALES OBLIGATORIAS DE LA TIENDA (ENFORCED BY SYSTEM)
======================================================================
{POLITICA_PRECIOS_Y_CATALOGO}
{POLITICA_STOCK_Y_RESERVAS}
{POLITICA_PAGOS_Y_CHECKOUT}
{POLITICA_CONFIRMACION_PRESUPUESTOS}
{POLITICA_PRIVACIDAD_E_IDENTIDAD}
{POLITICA_HONESTIDAD_Y_VERACIDAD}
======================================================================
"""


def validar_politica_verificacion_historial(correo_verificado: bool, nombre_herramienta: str) -> Optional[str]:
    """
    Verifica en backend que una llamada a herramientas de historial esté amparada
    por una verificación de correo vigente.
    """
    herramientas_protegidas = (
        "consultar_presupuestos_anteriores",
        "preparar_modificacion_presupuesto_anterior",
        "obtener_pdf_presupuesto",
    )
    if nombre_herramienta in herramientas_protegidas and not correo_verificado:
        return (
            "Acceso denegado por política de privacidad: se requiere verificar la identidad "
            "del cliente mediante un código de verificación por correo electrónico antes de "
            "acceder o modificar presupuestos anteriores."
        )
    return None


def aplicar_guardrail_honestidad_modificacion(
    respuesta_texto: str,
    modificacion_ejecutada: bool,
    error_modificacion: Optional[str] = None,
    es_solicitud_modificacion: bool = True,
    tiene_propuesta_activa: bool = True,
) -> str:
    """
    Asegura que el modelo no afirme falsamente haber guardado una modificación
    en la base de datos si la herramienta modificar_presupuesto no se ejecutó con éxito.
    Solo se aplica cuando existe una intención real de modificación de propuesta.
    """
    if not es_solicitud_modificacion or modificacion_ejecutada:
        return respuesta_texto

    if not tiene_propuesta_activa:
        return (
            "Actualmente no tenés ninguna propuesta de presupuesto pendiente guardada en esta conversación para modificar. "
            "La consulta anterior fue un cálculo informativo de precios. "
            "Si querés, podés pedirme que te arme una propuesta de presupuesto formal con las prendas y cantidades que elijas para confirmarla."
        )

    palabras_afirmacion = (
        "modifiqué", "he modificado", "se modificó", "actualicé",
        "he actualizado", "se actualizó", "cambié", "he cambiado",
        "nueva propuesta", "propuesta modificada", "total: $", "total de $",
    )
    afirma_modificacion = any(pa in respuesta_texto.lower() for pa in palabras_afirmacion)

    if afirma_modificacion or error_modificacion:
        if error_modificacion:
            return (
                f"No se pudo guardar la modificación de la propuesta: {error_modificacion}. "
                "La propuesta pendiente anterior se mantiene sin cambios."
            )
        return (
            "No se pudo registrar la modificación en el sistema porque no se ejecutó la actualización correspondiente. "
            "Por favor, indicá qué producto y qué cantidad querés modificar para que podamos actualizar tu propuesta."
        )

    return respuesta_texto


def aplicar_guardrail_enlaces_pdf(respuesta_texto: str, es_solicitud_descarga: bool) -> str:
    """
    Neutraliza URLs o rutas ficticias alucinadas por el LLM fuera de las oficiales del sistema.
    """
    patron_enlace_ficticio = re.search(r"https?://|api/v1|/api/|\.pdf\b", respuesta_texto, re.IGNORECASE)
    if es_solicitud_descarga or patron_enlace_ficticio:
        if not ("/chat/presupuestos/" in respuesta_texto and "/pdf/" in respuesta_texto):
            if any(bad in respuesta_texto.lower() for bad in ("http://", "https://", "api/v1", "/api/")):
                respuesta_texto = re.sub(
                    r"https?://[^\s\)]+|/api/v1/[^\s\)]+",
                    "",
                    respuesta_texto,
                ).strip()
                if es_solicitud_descarga:
                    return "Para descargar tu presupuesto utilizá el enlace oficial generado por el sistema."
    return respuesta_texto


def aplicar_guardrail_honestidad_presupuesto(
    respuesta_texto: str,
    propuesta_guardada: bool,
    error_preparar: Optional[str] = None,
    es_solicitud_presupuesto: bool = False,
    estado_pendiente: Optional[str] = None,
) -> str:
    """
    Salvaguarda de backend: asegura que el agente no afirme haber guardado una propuesta
    ni solicite confirmar un presupuesto si la herramienta 'preparar_presupuesto'
    no se ejecutó exitosamente. Si la propuesta está guardada pero esperando datos del cliente,
    evita solicitar prematuramente la confirmación definitiva.
    """
    if not propuesta_guardada:
        texto_lower = respuesta_texto.lower()
        indicadores_propuesta = (
            "confirmar presupuesto",
            "propuesta pendiente",
            "presupuesto pendiente",
            "registré tu selección",
            "registramos tu selección",
            "registré la propuesta",
            "registramos la propuesta",
            "registré el presupuesto",
            "registramos el presupuesto",
            "propuesta registrada",
            "presupuesto registrado",
            "total estimado",
        )
        afirma_propuesta = any(ind in texto_lower for ind in indicadores_propuesta)

        if afirma_propuesta or (es_solicitud_presupuesto and ("| cantidad |" in texto_lower or "| producto |" in texto_lower or "propuesta" in texto_lower)):
            if error_preparar:
                return (
                    f"No pudimos registrar la propuesta en el sistema debido al siguiente inconveniente: {error_preparar}. "
                    "Por favor, revisá los productos y cantidades para que podamos asistirte a armar tu presupuesto."
                )
            return (
                "No se pudo registrar la propuesta en el sistema porque no se ejecutó la preparación técnica correspondiente. "
                "Por favor, indicá qué prendas y cantidades necesitás para que podamos consultar el catálogo y preparar tu propuesta."
            )
        return respuesta_texto

    # Si la propuesta fue guardada pero todavía espera datos del cliente
    if estado_pendiente == "esperando_datos_cliente":
        if "CONFIRMAR PRESUPUESTO" in respuesta_texto.upper():
            respuesta_texto = re.sub(
                r"(?:Para\s+confirmar[^\.\n]*CONFIRMAR PRESUPUESTO[^\.\n]*\.?|Escrib[ií]\s+exactamente:?\s*[`\"']?CONFIRMAR PRESUPUESTO[`\"']?[^\.\n]*\.?)",
                "Para avanzar con la propuesta, por favor indicame tu nombre completo y correo electrónico.",
                respuesta_texto,
                flags=re.IGNORECASE,
            ).strip()

    return respuesta_texto


