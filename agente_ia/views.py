
import json

from django.http import FileResponse, JsonResponse
from django.views.decorators.http import require_GET, require_POST
from django.views.decorators.csrf import csrf_protect

from .models import (
    Conversacion,
    Mensaje,
    Presupuesto,
    VerificacionEmailPresupuesto,
)
from .pdf_presupuestos import generar_pdf_presupuesto

from django.utils import timezone
import re

from .services import (
    conversar_con_agente,
    confirmar_presupuesto_pendiente,
    cancelar_presupuesto_pendiente,
    enviar_codigo_verificacion_presupuestos,
    verificar_codigo_presupuestos,
    consultar_presupuestos_anteriores,
    obtener_pdf_presupuesto,
)

from django.core.exceptions import ValidationError

def iniciar_chat(request):
    """
    Crea o recupera la conversación del visitante
    y devuelve su historial de mensajes.
    """

    if not request.session.session_key:
        request.session.create()
    request.session.modified = True

    session_key = request.session.session_key

    conversacion = Conversacion.objects.filter(
        session_key=session_key,
        estado="abierta",
    ).order_by("-fecha_actualizacion").first()

    nueva = False
    if conversacion is None:
        conversacion = Conversacion.objects.create(
            session_key=session_key,
        )
        nueva = True

    historial = list(
        Mensaje.objects.filter(
            conversacion=conversacion,
        ).order_by(
            "fecha_creacion",
            "id",
        ).values(
            "id",
            "tipo",
            "contenido",
            "fecha_creacion",
        )
    )

    return JsonResponse({
        "conversacion_id": conversacion.id,
        "identificador": str(conversacion.identificador),
        "historial": historial,
        "mensajes": historial,
        "nueva": nueva,
        "mensaje": (
            "¡Hola! Soy el asistente virtual de la tienda. "
            "¿En qué puedo ayudarte?"
        ),
    })


@require_POST
@csrf_protect
def cerrar_chat(request):
    """
    Cierra explícitamente la conversación abierta de la sesión actual.
    """

    session_key = request.session.session_key
    if not session_key:
        return JsonResponse(
            {"error": "No hay una sesión activa."},
            status=400,
        )

    conversacion = Conversacion.objects.filter(
        session_key=session_key,
        estado="abierta",
    ).order_by("-fecha_actualizacion").first()

    if conversacion is None:
        return JsonResponse(
            {"error": "No hay una conversación abierta para cerrar."},
            status=404,
        )

    conversacion.estado = "cerrada"
    conversacion.save(update_fields=["estado"])

    return JsonResponse({
        "cerrada": True,
        "conversacion_id": conversacion.id,
        "identificador": str(conversacion.identificador),
        "mensaje": "Conversación cerrada correctamente.",
    })


@require_POST
@csrf_protect
def enviar_mensaje(request):
    """
    Recibe un mensaje y devuelve la respuesta del agente.
    """

    try:
        datos = json.loads(request.body)

        mensaje = str(datos.get("mensaje", "")).strip()
        conversacion_id = datos.get("conversacion_id")
        identificador = datos.get("identificador")

    except (json.JSONDecodeError, AttributeError, TypeError):
        return JsonResponse(
            {"error": "Los datos enviados no son válidos."},
            status=400,
        )

    if not mensaje:
        return JsonResponse(
            {"error": "Escribí un mensaje."},
            status=400,
        )

    if len(mensaje) > 2000:
        return JsonResponse(
            {"error": "El mensaje no puede superar los 2000 caracteres."},
            status=400,
        )

    session_key = request.session.session_key
    if not session_key:
        return JsonResponse(
            {"error": "La conversación no existe o ya está cerrada."},
            status=404,
        )

    conversacion = None

    if isinstance(conversacion_id, int) and not isinstance(conversacion_id, bool):
        conversacion = Conversacion.objects.filter(
            id=conversacion_id,
            session_key=session_key,
            estado="abierta",
        ).first()
    elif isinstance(conversacion_id, str) and conversacion_id.strip():
        val = conversacion_id.strip()
        if val.isdigit():
            conversacion = Conversacion.objects.filter(
                id=int(val),
                session_key=session_key,
                estado="abierta",
            ).first()
        else:
            try:
                conversacion = Conversacion.objects.filter(
                    identificador=val,
                    session_key=session_key,
                    estado="abierta",
                ).first()
            except (ValidationError, ValueError):
                conversacion = None

    if conversacion is None and isinstance(identificador, str) and identificador.strip():
        try:
            conversacion = Conversacion.objects.filter(
                identificador=identificador.strip(),
                session_key=session_key,
                estado="abierta",
            ).first()
        except (ValidationError, ValueError):
            conversacion = None

    if (
        (conversacion_id is None and identificador is None)
        or (not isinstance(conversacion_id, (int, str)) and not isinstance(identificador, str))
        or isinstance(conversacion_id, bool)
    ):
        return JsonResponse(
            {"error": "La conversación indicada no es válida."},
            status=400,
        )

    if conversacion is None:
        return JsonResponse(
            {"error": "La conversación no existe o ya está cerrada."},
            status=404,
        )

    # Cierre explícito de la conversación.
    if mensaje.upper() in (
        "CERRAR CONVERSACION",
        "CERRAR CONVERSACIÓN",
        "FINALIZAR CONVERSACION",
        "FINALIZAR CONVERSACIÓN",
        "CERRAR CHAT",
        "FINALIZAR CHAT",
    ):
        conversacion.estado = "cerrada"
        conversacion.save(update_fields=["estado"])

        Mensaje.objects.create(
            conversacion=conversacion,
            tipo="cliente",
            contenido=mensaje,
        )

        respuesta = (
            "La conversación fue cerrada correctamente. "
            "Podés iniciar una nueva consulta cuando quieras."
        )

        Mensaje.objects.create(
            conversacion=conversacion,
            tipo="agente",
            contenido=respuesta,
        )

        return JsonResponse({
            "respuesta": respuesta,
            "conversacion_id": conversacion.id,
            "identificador": str(conversacion.identificador),
            "conversacion_cerrada": True,
        })

    # Solicitud de código de verificación por correo.
    if mensaje.upper().startswith("SOLICITAR CODIGO:"):

        email = mensaje.split(":", 1)[1].strip()

        try:
            resultado = enviar_codigo_verificacion_presupuestos(
                conversacion.id,
                email,
            )

            return JsonResponse({
                "respuesta": resultado["mensaje"],
                "conversacion_id": conversacion.id,
                "identificador": str(conversacion.identificador),
            })

        except ValidationError as error:
            return JsonResponse(
                {"error": str(error)},
                status=400,
            )

    # Verificación automática de códigos de seis dígitos.
    if re.fullmatch(r"\d{6}", mensaje):

        verificacion = VerificacionEmailPresupuesto.objects.filter(
            session_key=conversacion.session_key,
            usado=False,
            verificado=False,
            fecha_expiracion__gt=timezone.now(),
        ).order_by("-fecha_creacion").first()

        if verificacion is None:
            return JsonResponse(
                {
                    "error": (
                        "No hay un código pendiente o el código venció. "
                        "Solicitá uno nuevo."
                    )
                },
                status=400,
            )

        try:
            resultado = verificar_codigo_presupuestos(
                conversacion.id,
                verificacion.email,
                mensaje,
            )

            Mensaje.objects.create(
                conversacion=conversacion,
                tipo="cliente",
                contenido=mensaje,
            )

            Mensaje.objects.create(
                conversacion=conversacion,
                tipo="agente",
                contenido=resultado["mensaje"],
            )

            return JsonResponse({
                "respuesta": resultado["mensaje"],
                "conversacion_id": conversacion.id,
                "identificador": str(conversacion.identificador),
            })

        except ValidationError as error:
            return JsonResponse(
                {"error": str(error)},
                status=400,
            )


    # Verificación del código recibido por correo.
    if mensaje.upper().startswith("VERIFICAR CODIGO:"):

        datos_verificacion = mensaje.split(":", 1)[1].strip()

        if "|" not in datos_verificacion:
            return JsonResponse(
                {
                    "error": (
                        "Formato incorrecto. Usá: "
                        "VERIFICAR CODIGO: correo | código"
                    )
                },
                status=400,
            )

        email, codigo = datos_verificacion.split("|", 1)

        try:
            resultado = verificar_codigo_presupuestos(
                conversacion.id,
                email.strip(),
                codigo.strip(),
            )

            return JsonResponse({
                "respuesta": resultado["mensaje"],
                "conversacion_id": conversacion.id,
                "identificador": str(conversacion.identificador),
            })

        except ValidationError as error:
            return JsonResponse(
                {"error": str(error)},
                status=400,
            )


    # Cancelación explícita de la propuesta pendiente.
    if mensaje.upper() == "CANCELAR PRESUPUESTO":

        Mensaje.objects.create(
            conversacion=conversacion,
            tipo="cliente",
            contenido=mensaje,
        )

        try:
            cancelar_presupuesto_pendiente(conversacion.id)

            respuesta = (
                "La propuesta de presupuesto fue cancelada correctamente. "
                "No se creó un presupuesto definitivo ni se modificó el stock."
            )

            Mensaje.objects.create(
                conversacion=conversacion,
                tipo="agente",
                contenido=respuesta,
            )

            return JsonResponse({
                "respuesta": respuesta,
                "conversacion_id": conversacion.id,
                "identificador": str(conversacion.identificador),
            })

        except ValidationError as error:
            return JsonResponse(
                {"error": str(error)},
                status=400,
            )

    # Confirmación explícita del presupuesto.
    if mensaje.upper() == "CONFIRMAR PRESUPUESTO":

        Mensaje.objects.create(
            conversacion=conversacion,
            tipo="cliente",
            contenido=mensaje,
        )

        try:
            presupuesto = confirmar_presupuesto_pendiente(
                conversacion.id
            )

            respuesta = (
                f"¡Listo! El presupuesto #{presupuesto.id} "
                f"se creó correctamente. "
                f"Total: ${presupuesto.total}. "
                f"No se descontó stock ni se generó un pedido."
            )

            Mensaje.objects.create(
                conversacion=conversacion,
                tipo="agente",
                contenido=respuesta,
            )

            return JsonResponse({
                "respuesta": respuesta,
                "conversacion_id": conversacion.id,
                "identificador": str(conversacion.identificador),
            })

        except ValidationError as error:
            return JsonResponse(
                {"error": str(error)},
                status=400,
            )

    # Consulta directa del historial si el correo ya está verificado
    # y la solicitud es exclusivamente de consulta o visualización del historial.
    mensaje_normalizado = mensaje.lower()

    palabras_modificacion = (
        "modificar",
        "modificacion",
        "modificación",
        "cambiar",
        "cambio",
        "cambios",
        "editar",
        "edicion",
        "edición",
        "actualizar",
        "actualizacion",
        "actualización",
        "corregir",
        "correccion",
        "corrección",
        "rehacer",
        "retomar",
        "recuperar",
        "ajustar",
        "ajuste",
        "ajustes",
        "reemplazar",
        "sustituir",
        "poner",
        "dejar",
        "quitar",
        "sacar",
        "eliminar",
        "pasar",
    )

    es_negacion_modificacion = bool(
        re.search(
            r"\b(?:no\s+(?:quiero|deseo|voy\s+a)\s+(?:modificar|modificiar|cambiar|editar)|"
            r"no\s+(?:modificar|modificiar|cambiar|editar)|"
            r"sin\s+(?:modificar|modificiar|cambiar|editar)|"
            r"no\s+es\s+(?:para\s+)?(?:modificar|cambiar)|"
            r"tampoco\s+(?:quiero\s+)?(?:modificar|cambiar))\b",
            mensaje_normalizado,
        )
    )

    es_solicitud_modificacion = (not es_negacion_modificacion) and any(
        palabra in mensaje_normalizado
        for palabra in palabras_modificacion
    )

    solicita_historial = False

    if not es_solicitud_modificacion:
        es_consulta_explicita = any(
            palabra in mensaje_normalizado
            for palabra in (
                "consultar",
                "ver",
                "mostrar",
                "mostrame",
                "visualizar",
                "listar",
                "cuáles",
                "cuales",
                "detalle",
                "revisar",
                "mis presupuestos",
                "historial",
            )
        )

        tiene_referencia_historial = (
            "historial" in mensaje_normalizado
            or "mis presupuestos" in mensaje_normalizado
            or (
                "presupuesto" in mensaje_normalizado
                and any(
                    palabra in mensaje_normalizado
                    for palabra in (
                        "anterior",
                        "anteriores",
                        "previo",
                        "previos",
                        "pasado",
                        "pasados",
                    )
                )
            )
        )

        solicita_historial = tiene_referencia_historial and (
            es_consulta_explicita
            or mensaje_normalizado.strip().rstrip(".") in (
                "presupuestos anteriores",
                "presupuesto anterior",
                "mis presupuestos anteriores",
                "mi presupuesto anterior",
                "historial de presupuestos",
                "historial",
            )
        )

    if solicita_historial:

        verificacion = (
            VerificacionEmailPresupuesto.objects
            .filter(
                session_key=conversacion.session_key,
                verificado=True,
                fecha_expiracion__gt=timezone.now(),
            )
            .order_by("-fecha_creacion")
            .first()
        )

        if verificacion is not None:

            try:
                resultado = consultar_presupuestos_anteriores(
                    conversacion.id
                )

                if resultado["cantidad"] == 0:
                    respuesta = (
                        "Tu correo está verificado, pero todavía "
                        "no encontramos presupuestos anteriores."
                    )

                else:
                    respuesta = (
                        f"Encontré {resultado['cantidad']} "
                        "presupuesto(s) asociado(s) a tu correo:\n\n"
                    )

                    for presupuesto in resultado["presupuestos"]:
                        respuesta += (
                            f"Presupuesto #{presupuesto['numero']}\n"
                            f"Fecha: {presupuesto['fecha']}\n"
                            f"Estado: {presupuesto['estado']}\n"
                            f"Total: ${presupuesto['total']}\n"
                            "Productos:\n"
                        )

                        for producto in presupuesto["productos"]:
                            respuesta += (
                                f"- {producto['nombre']} "
                                f"x {producto['cantidad']} "
                                f"(${producto['subtotal']})\n"
                            )

                        respuesta += "\n"

                Mensaje.objects.create(
                    conversacion=conversacion,
                    tipo="cliente",
                    contenido=mensaje,
                )

                Mensaje.objects.create(
                    conversacion=conversacion,
                    tipo="agente",
                    contenido=respuesta,
                )

                return JsonResponse({
                    "respuesta": respuesta,
                    "conversacion_id": conversacion.id,
                    "identificador": str(conversacion.identificador),
                })

            except ValidationError as error:
                return JsonResponse(
                    {"error": str(error)},
                    status=400,
                )


    # Solicitud de descarga de presupuesto en PDF.
    palabras_descarga = (
        "descargar", "descarga", "descargame", "descargá",
        "bajar", "bajame", "bajá", "pdf",
    )
    menciona_accion_descarga = any(
        palabra in mensaje_normalizado
        for palabra in palabras_descarga
    )
    menciona_presupuesto = (
        "presupuesto" in mensaje_normalizado
        or "presupuestos" in mensaje_normalizado
    )

    es_solicitud_descarga = menciona_accion_descarga and (
        menciona_presupuesto or "pdf" in mensaje_normalizado
    )

    # Si el cliente responde un número o formato "#3" o "el 3" tras haberle pedido elegir
    if not es_solicitud_descarga:
        ultimo_mensaje_agente = conversacion.mensajes.filter(
            tipo="agente"
        ).order_by("-fecha_creacion").first()
        if ultimo_mensaje_agente and any(
            frase in ultimo_mensaje_agente.contenido.lower()
            for frase in (
                "cuál de estos presupuestos deseás descargar",
                "cuál de ellos deseás descargar",
                "cuál presupuesto deseás descargar",
                "descargar en pdf? indicame el número",
            )
        ):
            if re.fullmatch(r"(?:el\s+)?(?:presupuesto\s+)?#?\s*\d+", mensaje_normalizado.strip()):
                es_solicitud_descarga = True

    if es_solicitud_descarga:
        # Extraer ID del presupuesto si fue especificado
        match_id = re.search(
            r"(?:presupuesto|presupuestos)\s*(?:nro|número|numero|id)?\s*#?\s*(\d+)",
            mensaje_normalizado,
        )
        if not match_id:
            match_id = re.search(r"#\s*(\d+)", mensaje_normalizado)
        if not match_id:
            match_id = re.search(r"\b(?:el\s+|descargar\s+|bajar\s+)?(\d+)\b", mensaje_normalizado)

        id_presupuesto = int(match_id.group(1)) if match_id else None

        # Comprobar si el correo está verificado para esta sesión
        verificacion = (
            VerificacionEmailPresupuesto.objects.filter(
                session_key=conversacion.session_key,
                verificado=True,
                fecha_expiracion__gt=timezone.now(),
            )
            .order_by("-fecha_expiracion")
            .first()
        )

        if verificacion is None:
            respuesta = (
                "Para descargar un presupuesto en PDF primero debés verificar tu correo electrónico. "
                "Por favor, indicame tu dirección de correo para enviarte un código de verificación."
            )
            Mensaje.objects.create(
                conversacion=conversacion,
                tipo="cliente",
                contenido=mensaje,
            )
            Mensaje.objects.create(
                conversacion=conversacion,
                tipo="agente",
                contenido=respuesta,
            )
            return JsonResponse({
                "respuesta": respuesta,
                "conversacion_id": conversacion.id,
                "identificador": str(conversacion.identificador),
            })

        if id_presupuesto is None:
            # Consultar historial y pedir que elija uno
            try:
                resultado = consultar_presupuestos_anteriores(conversacion.id)
                if resultado["cantidad"] == 0:
                    respuesta = (
                        "Tu correo está verificado, pero todavía no encontramos presupuestos anteriores en tu historial."
                    )
                else:
                    respuesta = (
                        f"Encontré {resultado['cantidad']} presupuesto(s) asociado(s) a tu correo:\n\n"
                    )
                    for p in resultado["presupuestos"]:
                        respuesta += (
                            f"Presupuesto #{p['numero']}\n"
                            f"Fecha: {p['fecha']}\n"
                            f"Total: ${p['total']}\n"
                            "Productos:\n"
                        )
                        for prod in p["productos"]:
                            respuesta += (
                                f"- {prod['nombre']} x {prod['cantidad']} (${prod['subtotal']})\n"
                            )
                        respuesta += "\n"
                    respuesta += "¿Cuál de estos presupuestos deseás descargar en PDF? Indicame el número de presupuesto."

                Mensaje.objects.create(
                    conversacion=conversacion,
                    tipo="cliente",
                    contenido=mensaje,
                )
                Mensaje.objects.create(
                    conversacion=conversacion,
                    tipo="agente",
                    contenido=respuesta,
                )
                return JsonResponse({
                    "respuesta": respuesta,
                    "conversacion_id": conversacion.id,
                    "identificador": str(conversacion.identificador),
                })
            except ValidationError as error:
                return JsonResponse(
                    {"error": str(error)},
                    status=400,
                )

        # Si especificó ID, generar el enlace mediante obtener_pdf_presupuesto
        try:
            resultado_pdf = obtener_pdf_presupuesto(
                conversacion_id=conversacion.id,
                presupuesto_id=id_presupuesto,
            )
            respuesta = (
                f"Podés descargar tu presupuesto en el siguiente enlace:\n\n"
                f"{resultado_pdf['mensaje']}"
            )
            Mensaje.objects.create(
                conversacion=conversacion,
                tipo="cliente",
                contenido=mensaje,
            )
            Mensaje.objects.create(
                conversacion=conversacion,
                tipo="agente",
                contenido=respuesta,
            )
            return JsonResponse({
                "respuesta": respuesta,
                "conversacion_id": conversacion.id,
                "identificador": str(conversacion.identificador),
            })
        except ValidationError as error:
            respuesta_error = str(error)
            Mensaje.objects.create(
                conversacion=conversacion,
                tipo="cliente",
                contenido=mensaje,
            )
            Mensaje.objects.create(
                conversacion=conversacion,
                tipo="agente",
                contenido=respuesta_error,
            )
            return JsonResponse({
                "respuesta": respuesta_error,
                "conversacion_id": conversacion.id,
                "identificador": str(conversacion.identificador),
            })


    # Mensajes normales: continúa interviniendo el agente Groq.
    try:
        respuesta = conversar_con_agente(
            mensaje=mensaje,
            conversacion_id=conversacion.id,
        )

    except Exception as error:
        print(
            f"ERROR EN ENVIAR_MENSAJE: "
            f"{type(error).__name__}: {error}"
        )

        return JsonResponse(
            {
                "error": "No pudimos procesar tu mensaje. Intentá nuevamente."
            },
            status=503,
        )

    return JsonResponse({
        "respuesta": respuesta,
        "conversacion_id": conversacion.id,
        "identificador": str(conversacion.identificador),
    })


@require_GET
def descargar_presupuesto_pdf(request, presupuesto_id):
    """
    Descarga el PDF de un presupuesto perteneciente
    al correo verificado en la sesión actual.
    """

    session_key = request.session.session_key

    if not session_key:
        return JsonResponse(
            {"error": "Debés verificar tu correo electrónico."},
            status=403,
        )

    verificacion = VerificacionEmailPresupuesto.objects.filter(
        session_key=session_key,
        verificado=True,
        fecha_expiracion__gt=timezone.now(),
    ).order_by("-fecha_expiracion").first()

    if verificacion is not None:
        presupuesto = Presupuesto.objects.filter(
            id=presupuesto_id,
            email_cliente__iexact=verificacion.email,
        ).first()
    else:
        # Flujo A: permitir descarga directa del presupuesto actual de la misma sesión
        presupuesto = (
            Presupuesto.objects.filter(
                id=presupuesto_id,
                conversacion__session_key=session_key,
            )
            .exclude(nombre_cliente="")
            .exclude(email_cliente="")
            .first()
        )
        if presupuesto is None:
            return JsonResponse(
                {"error": "Tu autorización venció. Verificá nuevamente tu correo."},
                status=403,
            )

    if presupuesto is None:
        return JsonResponse(
            {"error": "No se encontró el presupuesto solicitado."},
            status=404,
        )

    pdf = generar_pdf_presupuesto(presupuesto)

    from io import BytesIO

    return FileResponse(
        BytesIO(pdf),
        as_attachment=True,
        filename=f"presupuesto_{presupuesto.id}.pdf",
        content_type="application/pdf",
    )
