
from django.db import transaction
from django.db.models import Q
from django.core.exceptions import ValidationError
from decimal import Decimal

from productos.models import Prenda

from .models import (
    Presupuesto,
    DetallePresupuesto,
    Conversacion,
    Mensaje,
    VerificacionEmailPresupuesto,
)

from django.contrib.auth.hashers import make_password, check_password

import os
import json
import re
from openai import OpenAI

from django.core.validators import validate_email

import secrets
from datetime import timedelta
from django.utils import timezone
from django.core.mail import send_mail
from django.conf import settings


def buscar_prendas(termino="", limite=10):
    """
    Busca prendas disponibles en el catálogo.
    No modifica stock, precios ni pedidos.
    """

    prendas = Prenda.objects.filter(
        disponible=True,
        stock__gt=0,
    )

    termino = str(termino or "").strip()

    if termino:
        prendas = prendas.filter(
            Q(nombre__icontains=termino)
            | Q(descripcion__icontains=termino)
            | Q(categoria__icontains=termino)
        )

    prendas = prendas.order_by("nombre")[:limite]

    resultados = []

    for prenda in prendas:
        resultados.append({
            "id": prenda.id,
            "nombre": prenda.nombre,
            "descripcion": prenda.descripcion,
            "categoria": prenda.get_categoria_display(),
            "precio": str(prenda.precio),
            "stock": prenda.stock,
        })

    return resultados


def obtener_prenda(prenda_id):
    """
    Obtiene los datos de una prenda por su identificador.
    """

    try:
        prenda = Prenda.objects.get(id=prenda_id)
    except (Prenda.DoesNotExist, ValueError, TypeError):
        return None

    return {
        "id": prenda.id,
        "nombre": prenda.nombre,
        "descripcion": prenda.descripcion,
        "categoria": prenda.get_categoria_display(),
        "precio": str(prenda.precio),
        "stock": prenda.stock,
        "disponible": prenda.disponible,
    }

def enviar_codigo_verificacion_presupuestos(conversacion_id, email):
    """
    Envía un código de verificación al correo del cliente.
    Solo envía el código si existe al menos un presupuesto asociado a ese correo.
    Vence a los 10 minutos.
    Limita las solicitudes a 3 por sesión cada hora.
    """

    try:
        conversacion = Conversacion.objects.get(
            id=conversacion_id,
            estado="abierta",
        )
    except Conversacion.DoesNotExist:
        raise ValidationError(
            "La conversación no existe o está cerrada."
        )

    email = str(email or "").strip().lower()

    if not email:
        raise ValidationError("Ingresá tu correo electrónico.")

    validate_email(email)

    existe_presupuesto = Presupuesto.objects.filter(
        email_cliente__iexact=email,
    ).exists()

    if not existe_presupuesto:
        raise ValidationError(
            "No encontramos presupuestos asociados a ese correo electrónico. "
            "Revisá que lo hayas escrito correctamente o ingresá el correo que utilizaste al solicitar tu presupuesto."
        )

    ahora = timezone.now()

    # Limitar solicitudes por sesión.
    solicitudes = VerificacionEmailPresupuesto.objects.filter(
        session_key=conversacion.session_key,
        fecha_creacion__gte=ahora - timedelta(hours=1),
    ).count()

    if solicitudes >= 3:
        raise ValidationError(
            "Alcanzaste el límite de solicitudes. Intentá nuevamente más tarde."
        )

    # Invalidar verificaciones anteriores de esta sesión.
    VerificacionEmailPresupuesto.objects.filter(
        session_key=conversacion.session_key,
    ).update(
        usado=True,
        verificado=False,
    )

    codigo = f"{secrets.randbelow(1000000):06d}"

    verificacion = VerificacionEmailPresupuesto.objects.create(
        email=email,
        session_key=conversacion.session_key,
        codigo_hash=make_password(codigo),
        fecha_expiracion=ahora + timedelta(minutes=10),
    )

    try:
        send_mail(
            subject="Código de verificación - Tienda",
            message=(
                f"Tu código de verificación es: {codigo}\n\n"
                "Este código vence en 10 minutos.\n"
                "Si no solicitaste esta verificación, ignorá este mensaje."
            ),
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[email],
            fail_silently=False,
        )

    except Exception as error:
        print(
            f"ERROR AL ENVIAR CODIGO: "
            f"{type(error).__name__}: {error}"
        )
        VerificacionEmailPresupuesto.objects.filter(
            id=verificacion.id,
        ).update(usado=True)

        raise ValidationError(
            "No pudimos enviar el correo de verificación. Intentá nuevamente."
        )

    return {
        "enviado": True,
        "email": email,
        "mensaje": (
            f"¡Perfecto! Te enviamos un código de verificación al correo {email}. "
            "En cuanto lo recibas, pasámelo por acá para poder consultar tu historial de presupuestos."
        ),
    }

def verificar_codigo_presupuestos(conversacion_id, email, codigo):
    """
    Verifica el código enviado al correo del cliente.
    Permite un máximo de 5 intentos.
    """

    try:
        conversacion = Conversacion.objects.get(
            id=conversacion_id,
            estado="abierta",
        )
    except Conversacion.DoesNotExist:
        raise ValidationError("La conversación no existe o está cerrada.")

    email = str(email or "").strip().lower()
    codigo = str(codigo or "").strip()

    if not email or not codigo:
        raise ValidationError("Ingresá el correo y el código recibido.")

    error = None

    with transaction.atomic():
        verificacion = (
            VerificacionEmailPresupuesto.objects
            .select_for_update()
            .filter(
                email=email,
                session_key=conversacion.session_key,
                usado=False,
                verificado=False,
            )
            .order_by("-fecha_creacion")
            .first()
        )

        if verificacion is None:
            error = "No hay un código pendiente. Solicitá uno nuevo."

        elif timezone.now() >= verificacion.fecha_expiracion:
            verificacion.usado = True
            verificacion.save(update_fields=["usado"])
            error = "El código venció. Solicitá uno nuevo."

        elif verificacion.intentos >= 5:
            verificacion.usado = True
            verificacion.save(update_fields=["usado"])
            error = "Superaste el máximo de intentos. Solicitá otro código."

        elif not check_password(codigo, verificacion.codigo_hash):
            verificacion.intentos += 1

            if verificacion.intentos >= 5:
                verificacion.usado = True

            verificacion.save(
                update_fields=["intentos", "usado"]
            )

            error = "El código ingresado no es correcto."

        else:
            verificacion.usado = True
            verificacion.verificado = True

            verificacion.fecha_expiracion = (
                timezone.now() + timedelta(hours=24)
            )

            verificacion.save(
                update_fields=[
                    "usado",
                    "verificado",
                    "fecha_expiracion",
                ]
            )
    # El error se comunica después de cerrar la transacción,
    # para conservar los intentos y la invalidación del código.
    if error:
        raise ValidationError(error)

    return {
        "verificado": True,
        "email": email,
        "mensaje": "Correo electrónico verificado correctamente.",
    }


def consultar_presupuestos_anteriores(conversacion_id):
    """
    Consulta todos los presupuestos asociados al correo
    verificado en la sesión actual.
    """

    conversacion = Conversacion.objects.filter(
        id=conversacion_id,
        estado="abierta",
    ).first()

    if conversacion is None:
        raise ValidationError(
            "La conversación no existe o está cerrada."
        )

    # Buscar una verificación válida para esta sesión.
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

    if verificacion is None:
        raise ValidationError(
            "Primero tenés que verificar tu correo electrónico."
        )

    # Consultar los presupuestos de todas las conversaciones
    # que estén asociados al correo verificado.
    presupuestos = (
        Presupuesto.objects
        .filter(email_cliente__iexact=verificacion.email)
        .prefetch_related("detalles")
        .order_by("-fecha_creacion")
    )

    resultado = []

    for presupuesto in presupuestos:
        resultado.append({
            "numero": presupuesto.id,
            "fecha": presupuesto.fecha_creacion.strftime(
                "%d/%m/%Y"
            ),
            "estado": presupuesto.get_estado_display(),
            "total": str(presupuesto.total),
            "productos": [
                {
                    "nombre": detalle.nombre_prenda,
                    "cantidad": detalle.cantidad,
                    "precio_unitario": str(
                        detalle.precio_unitario
                    ),
                    "subtotal": str(detalle.subtotal),
                }
                for detalle in presupuesto.detalles.all()
            ],
        })

    return {
        "cantidad": len(resultado),
        "presupuestos": resultado,
    }


def obtener_pdf_presupuesto(conversacion_id, presupuesto_id):
    """
    Devuelve el enlace al PDF de un presupuesto perteneciente
    al correo verificado en la sesión actual.
    """

    from django.urls import reverse

    conversacion = Conversacion.objects.filter(
        id=conversacion_id,
        estado="abierta",
    ).first()

    if conversacion is None:
        raise ValidationError(
            "La conversación no existe o está cerrada."
        )

    verificacion = VerificacionEmailPresupuesto.objects.filter(
        session_key=conversacion.session_key,
        verificado=True,
        fecha_expiracion__gt=timezone.now(),
    ).order_by("-fecha_expiracion").first()

    if verificacion is None:
        raise ValidationError(
            "Para descargar un presupuesto primero debés verificar tu correo."
        )

    if isinstance(presupuesto_id, bool) or presupuesto_id is None:
        raise ValidationError("El número de presupuesto indicado no es válido.")

    if isinstance(presupuesto_id, str):
        presupuesto_id = presupuesto_id.replace("#", "").strip()

    try:
        presupuesto_id = int(presupuesto_id)
    except (ValueError, TypeError):
        raise ValidationError("El número de presupuesto indicado no es válido.")

    presupuesto = Presupuesto.objects.filter(
        id=presupuesto_id,
        email_cliente__iexact=verificacion.email,
    ).first()

    if presupuesto is None:
        raise ValidationError(
            "No se encontró ese presupuesto en tu historial."
        )

    enlace = reverse(
        "agente_ia:descargar_presupuesto_pdf",
        kwargs={"presupuesto_id": presupuesto.id},
    )

    return {
        "presupuesto_id": presupuesto.id,
        "enlace": enlace,
        "mensaje": (
            f"[Descargar presupuesto #{presupuesto.id} en PDF]({enlace})"
        ),
    }

@transaction.atomic
def preparar_modificacion_presupuesto_anterior(
    conversacion_id,
    presupuesto_id,
):
    """
    Recupera un presupuesto histórico del correo verificado
    y prepara una nueva propuesta con precios actuales.

    Nunca modifica el presupuesto original.
    No crea compras ni descuenta stock.
    """

    conversacion = Conversacion.objects.select_for_update().filter(
        id=conversacion_id,
        estado="abierta",
    ).first()

    if conversacion is None:
        raise ValidationError(
            "La conversación no existe o está cerrada."
        )

    # Comprobar que existe una verificación vigente
    # para la sesión actual.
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

    if verificacion is None:
        raise ValidationError(
            "Primero tenés que verificar tu correo electrónico."
        )

    # Evitar reemplazar otra propuesta pendiente.
    pendiente = conversacion.datos_presupuesto_pendiente or {}

    if pendiente.get("estado") in (
        "esperando_datos_cliente",
        "esperando_confirmacion",
        "modificando",
    ):
        raise ValidationError(
            "Ya existe una propuesta pendiente. "
            "Debés modificarla o confirmarla antes de recuperar otra."
        )

    # Validar y comprobar que el número de presupuesto seleccionado sea válido y corresponda al ID real de la base de datos.
    if isinstance(presupuesto_id, bool):
        raise ValidationError("El número de presupuesto indicado no es válido.")

    if isinstance(presupuesto_id, str):
        presupuesto_id = presupuesto_id.replace("#", "").strip()

    try:
        presupuesto_id = int(presupuesto_id)
        if presupuesto_id <= 0:
            raise ValueError
    except (ValueError, TypeError):
        raise ValidationError("El número de presupuesto indicado no es válido.")

    if not Presupuesto.objects.filter(id=presupuesto_id).exists():
        raise ValidationError(
            f"El presupuesto #{presupuesto_id} no existe en la base de datos."
        )

    # Recuperar exclusivamente un presupuesto
    # perteneciente al correo verificado.
    presupuesto = (
        Presupuesto.objects
        .select_for_update()
        .filter(
            id=presupuesto_id,
            email_cliente__iexact=verificacion.email,
        )
        .first()
    )

    if presupuesto is None:
        raise ValidationError(
            f"El presupuesto #{presupuesto_id} no corresponde al correo verificado."
        )

    detalles = list(
        presupuesto.detalles.select_related("prenda").all()
    )

    if not detalles:
        raise ValidationError(
            "El presupuesto original no contiene productos."
        )

    nombre_cliente = presupuesto.nombre_cliente.strip()

    if not nombre_cliente:
        raise ValidationError(
            "El presupuesto original no tiene un nombre de cliente válido."
        )

    # Preparar los identificadores y cantidades originales.
    items = [
        {
            "prenda_id": detalle.prenda_id,
            "cantidad": detalle.cantidad,
        }
        for detalle in detalles
    ]

    # Estado temporal para permitir reutilizar
    # la función existente sin reemplazar otra propuesta activa.
    conversacion.datos_presupuesto_pendiente = {
        "estado": "recuperando_presupuesto_anterior",
    }

    conversacion.save(
        update_fields=["datos_presupuesto_pendiente"]
    )

    # Preparar la propuesta con precios y stock actuales.
    resultado = guardar_presupuesto_pendiente(
        conversacion_id=conversacion.id,
        items=items,
        observaciones=presupuesto.observaciones,
    )

    conversacion.refresh_from_db(
        fields=["datos_presupuesto_pendiente"]
    )

    pendiente_nuevo = conversacion.datos_presupuesto_pendiente

    # Reutilizar los datos del cliente y el correo verificado.
    conversacion.nombre_cliente = nombre_cliente
    conversacion.email_cliente = verificacion.email

    pendiente_nuevo["estado"] = "esperando_confirmacion"
    pendiente_nuevo["presupuesto_original_id"] = presupuesto.id

    conversacion.datos_presupuesto_pendiente = pendiente_nuevo

    conversacion.save(
        update_fields=[
            "nombre_cliente",
            "email_cliente",
            "datos_presupuesto_pendiente",
        ]
    )

    total = sum(
        (Decimal(p["subtotal"]) for p in resultado["productos"]),
        Decimal("0.00"),
    )

    return {
        "preparado": True,
        "presupuesto_original": presupuesto.id,
        "productos": resultado["productos"],
        "total": str(total),
        "mensaje": (
            "Se preparó una nueva propuesta basada en el "
            "presupuesto anterior, con precios y stock actuales. "
            "El presupuesto original permanece intacto."
        ),
    }



@transaction.atomic
def generar_presupuesto(
    nombre_cliente,
    email_cliente="",
    items=None,
    conversacion_id=None,
    observaciones="",
):
    """
    Genera un presupuesto con precios actuales del catálogo.

    No crea pedidos, no inicia pagos y no descuenta stock.

    items debe tener este formato:
    [
        {"prenda_id": 3, "cantidad": 2},
        {"prenda_id": 12, "cantidad": 1},
    ]
    """

    nombre_cliente = str(nombre_cliente or "").strip()
    email_cliente = str(email_cliente or "").strip()

    if not nombre_cliente:
        raise ValidationError("El nombre del cliente es obligatorio.")

    if not isinstance(items, list) or not items:
        raise ValidationError("El presupuesto debe incluir al menos una prenda.")

    # Agrupar productos repetidos y validar cantidades.
    cantidades = {}

    for item in items:
        if not isinstance(item, dict):
            raise ValidationError("Los productos del presupuesto no son válidos.")

        prenda_id = item.get("prenda_id")
        cantidad = item.get("cantidad")

        if (
            isinstance(prenda_id, bool)
            or not isinstance(prenda_id, int)
            or prenda_id <= 0
        ):
            raise ValidationError("El identificador de una prenda no es válido.")

        if (
            isinstance(cantidad, bool)
            or not isinstance(cantidad, int)
            or cantidad <= 0
        ):
            raise ValidationError("Las cantidades deben ser números mayores que cero.")

        cantidades[prenda_id] = cantidades.get(prenda_id, 0) + cantidad

    # Bloquear las prendas durante la operación para comprobar
    # disponibilidad y stock antes de crear el presupuesto.
    prendas = (
        Prenda.objects.select_for_update()
        .filter(id__in=cantidades.keys())
        .order_by("id")
    )

    prendas_por_id = {prenda.id: prenda for prenda in prendas}

    if len(prendas_por_id) != len(cantidades):
        raise ValidationError("Una o más prendas no existen en el catálogo.")

    for prenda_id, cantidad in cantidades.items():
        prenda = prendas_por_id[prenda_id]

        if not prenda.disponible:
            raise ValidationError(
                f"La prenda '{prenda.nombre}' no está disponible."
            )

        if cantidad > prenda.stock:
            raise ValidationError(
                f"Stock insuficiente para '{prenda.nombre}'. "
                f"Stock actual: {prenda.stock}."
            )

    # Comprobar la conversación, si se proporcionó.
    conversacion = None

    if conversacion_id is not None:
        try:
            conversacion = Conversacion.objects.get(id=conversacion_id)
        except Conversacion.DoesNotExist:
            raise ValidationError("La conversación indicada no existe.")

    # Crear el presupuesto.
    presupuesto = Presupuesto.objects.create(
        conversacion=conversacion,
        nombre_cliente=nombre_cliente,
        email_cliente=email_cliente,
        observaciones=observaciones,
    )

    # Crear los detalles. El modelo guarda el nombre y precio
    # vigentes de cada prenda automáticamente.
    for prenda_id, cantidad in cantidades.items():
        DetallePresupuesto.objects.create(
            presupuesto=presupuesto,
            prenda=prendas_por_id[prenda_id],
            cantidad=cantidad,
        )

    return presupuesto


def obtener_cliente_groq():
    """
    Crea el cliente para conectarse con Groq.
    La clave API se obtiene del archivo .env.
    """

    api_key = os.getenv("GROQ_API_KEY")

    if not api_key:
        raise ValidationError(
            "No está configurada la clave API de Groq."
        )

    return OpenAI(
        api_key=api_key,
        base_url="https://api.groq.com/openai/v1",
    )


def consultar_groq(mensaje, instrucciones=""):
    """
    Envía un mensaje a Groq y devuelve la respuesta del agente.
    """

    mensaje = str(mensaje or "").strip()

    if not mensaje:
        raise ValidationError("El mensaje no puede estar vacío.")

    cliente = obtener_cliente_groq()

    respuesta = cliente.responses.create(
        model="openai/gpt-oss-20b",
        instructions=instrucciones or (
            "Sos un asistente comercial amable de una tienda de ropa. "
            "Respondé en español, con claridad y cordialidad. "
            "No inventes productos, precios ni disponibilidad."
        ),
        input=mensaje,
        max_output_tokens=500,
    )

    if respuesta.status != "completed":
        raise ValidationError(
            "El servicio de inteligencia artificial no pudo completar la respuesta."
        )

    return respuesta.output_text.strip()


def consultar_catalogo_para_agente(termino=""):
    """
    Busca prendas reales para responder consultas comerciales.
    Solo devuelve productos disponibles y con stock.
    """

    prendas = buscar_prendas(
        termino=termino,
        limite=10,
    )

    if not prendas:
        return {
            "encontrado": False,
            "mensaje": "No se encontraron prendas disponibles para esa búsqueda.",
            "productos": [],
        }

    return {
        "encontrado": True,
        "mensaje": "Productos encontrados en el catálogo real.",
        "productos": prendas,
    }

def guardar_presupuesto_pendiente(
    conversacion_id,
    items,
    observaciones="",
):
    """
    Guarda los productos de un presupuesto pendiente.
    No crea el presupuesto definitivo ni descuenta stock.
    """

    try:
        conversacion = Conversacion.objects.get(
            id=conversacion_id,
            estado="abierta",
        )
    except Conversacion.DoesNotExist:
        raise ValidationError(
            "La conversación no existe o está cerrada."
        )

    pendiente_actual = (
        conversacion.datos_presupuesto_pendiente or {}
    )

    if pendiente_actual.get("estado") in (
        "esperando_datos_cliente",
        "esperando_confirmacion",
    ):
        raise ValidationError(
            "Ya existe una propuesta pendiente. "
            "Debés modificarla o cancelarla antes de preparar otra."
        )
    if not isinstance(items, list) or not items:
        raise ValidationError(
            "El presupuesto debe incluir al menos una prenda."
        )

    cantidades = {}

    for item in items:
        if not isinstance(item, dict):
            raise ValidationError(
                "Los productos indicados no son válidos."
            )

        prenda_id = item.get("prenda_id")
        cantidad = item.get("cantidad")

        if isinstance(prenda_id, str) and prenda_id.strip().isdigit():
            prenda_id = int(prenda_id.strip())

        if isinstance(cantidad, str) and cantidad.strip().isdigit():
            cantidad = int(cantidad.strip())

        if (
            isinstance(prenda_id, bool)
            or not isinstance(prenda_id, int)
            or prenda_id <= 0
        ):
            raise ValidationError(
                "El identificador de una prenda no es válido."
            )

        if (
            isinstance(cantidad, bool)
            or not isinstance(cantidad, int)
            or cantidad <= 0
        ):
            raise ValidationError(
                "La cantidad debe ser mayor que cero."
            )

        cantidades[prenda_id] = (
            cantidades.get(prenda_id, 0) + cantidad
        )

    prendas = Prenda.objects.filter(
        id__in=cantidades.keys(),
        disponible=True,
        stock__gt=0,
    )

    prendas_por_id = {
        prenda.id: prenda for prenda in prendas
    }

    if len(prendas_por_id) != len(cantidades):
        raise ValidationError(
            "Una o más prendas no están disponibles."
        )

    resumen = []

    for prenda_id, cantidad in cantidades.items():
        prenda = prendas_por_id[prenda_id]

        if cantidad > prenda.stock:
            raise ValidationError(
                f"Stock insuficiente para '{prenda.nombre}'. "
                f"Stock actual: {prenda.stock}."
            )

        resumen.append({
            "prenda_id": prenda.id,
            "nombre": prenda.nombre,
            "cantidad": cantidad,
            "precio": str(prenda.precio),
            "subtotal": str(prenda.precio * cantidad),
        })

    conversacion.datos_presupuesto_pendiente = {
        "items": [
            {
                "prenda_id": prenda_id,
                "cantidad": cantidad,
            }
            for prenda_id, cantidad in cantidades.items()
        ],
        "observaciones": str(observaciones or "").strip(),
        "estado": "esperando_datos_cliente",
    }

    conversacion.save(
        update_fields=["datos_presupuesto_pendiente"]
    )

    total = sum(
        (Decimal(p["subtotal"]) for p in resumen),
        Decimal("0.00"),
    )

    return {
        "guardado": True,
        "productos": resumen,
        "total": str(total),
    }

@transaction.atomic
def modificar_presupuesto_pendiente(
    conversacion_id,
    items,
    observaciones=None,
):
    conversacion = Conversacion.objects.select_for_update().filter(
        id=conversacion_id,
        estado="abierta",
    ).first()

    if conversacion is None:
        raise ValidationError(
            "La conversación no existe o está cerrada."
        )

    pendiente = conversacion.datos_presupuesto_pendiente or {}

    if pendiente.get("estado") not in (
        "esperando_datos_cliente",
        "esperando_confirmacion",
    ):
        raise ValidationError(
            "No hay una propuesta pendiente para modificar."
        )

    presupuesto_original_id = pendiente.get("presupuesto_original_id")
    items_anteriores = pendiente.get("items", [])

    if isinstance(items, dict):
        items = [items]

    if not isinstance(items, list) or not items:
        raise ValidationError(
            "El presupuesto debe incluir al menos una prenda."
        )

    items_normalizados = []
    for item in items:
        if not isinstance(item, dict):
            raise ValidationError("Los productos indicados no son válidos.")

        p_id = item.get("prenda_id") if item.get("prenda_id") is not None else item.get("id")
        cant = item.get("cantidad")

        if isinstance(p_id, str) and p_id.strip().isdigit():
            p_id = int(p_id.strip())
        if isinstance(cant, str) and cant.strip().isdigit():
            cant = int(cant.strip())

        # Si no se pasó prenda_id pero se pasó nombre
        if (p_id is None or p_id <= 0) and item.get("nombre"):
            nombre_busqueda = str(item["nombre"]).strip().lower()
            for it_ant in items_anteriores:
                pr = Prenda.objects.filter(id=it_ant.get("prenda_id")).first()
                if pr and (nombre_busqueda in pr.nombre.lower() or pr.nombre.lower() in nombre_busqueda):
                    p_id = pr.id
                    break
            if not p_id:
                pr = Prenda.objects.filter(
                    nombre__icontains=nombre_busqueda,
                    disponible=True,
                    stock__gt=0,
                ).first()
                if pr:
                    p_id = pr.id

        # Si no se pasó prenda_id y hay exactamente un item en la propuesta anterior
        if (p_id is None or p_id <= 0) and len(items) == 1 and len(items_anteriores) == 1:
            p_id = items_anteriores[0].get("prenda_id")

        items_normalizados.append({
            "prenda_id": p_id,
            "cantidad": cant,
        })

    # Permite la modificación interna sin habilitar
    # el reemplazo accidental desde otras operaciones.
    pendiente["estado"] = "modificando"
    conversacion.datos_presupuesto_pendiente = pendiente
    conversacion.save(
        update_fields=["datos_presupuesto_pendiente"]
    )

    resultado = guardar_presupuesto_pendiente(
        conversacion_id=conversacion.id,
        items=items_normalizados,
        observaciones=(
            observaciones
            if observaciones is not None
            else pendiente.get("observaciones", "")
        ),
    )

    conversacion.refresh_from_db(
        fields=["datos_presupuesto_pendiente"]
    )

    pendiente_nuevo = conversacion.datos_presupuesto_pendiente

    if conversacion.nombre_cliente and conversacion.email_cliente:
        pendiente_nuevo["estado"] = "esperando_confirmacion"
    else:
        pendiente_nuevo["estado"] = "esperando_datos_cliente"

    if presupuesto_original_id:
        pendiente_nuevo["presupuesto_original_id"] = presupuesto_original_id

    conversacion.datos_presupuesto_pendiente = pendiente_nuevo
    conversacion.save(
        update_fields=["datos_presupuesto_pendiente"]
    )

    total = sum(
        (Decimal(p["subtotal"]) for p in resultado["productos"]),
        Decimal("0.00"),
    )
    resultado["total"] = str(total)
    if presupuesto_original_id:
        resultado["presupuesto_original"] = presupuesto_original_id
    resultado["mensaje"] = (
        f"Se modificó la propuesta pendiente correctamente. "
        f"Total actualizado: ${total}."
    )

    return resultado


def guardar_datos_cliente_presupuesto(
    conversacion_id,
    nombre,
    email,
):
    """
    Guarda los datos del cliente para un presupuesto pendiente.
    No crea el presupuesto definitivo.
    """

    try:
        conversacion = Conversacion.objects.get(
            id=conversacion_id,
            estado="abierta",
        )
    except Conversacion.DoesNotExist:
        raise ValidationError(
            "La conversación no existe o está cerrada."
        )

    pendiente = conversacion.datos_presupuesto_pendiente or {}

    if not pendiente.get("items"):
        raise ValidationError(
            "Primero hay que preparar los productos del presupuesto."
        )

    nombre = str(nombre or "").strip()
    email = str(email or "").strip()

    if not nombre:
        raise ValidationError(
            "El nombre del cliente es obligatorio."
        )

    if not email:
        raise ValidationError(
            "El correo electrónico es obligatorio."
        )

    validate_email(email)

    conversacion.nombre_cliente = nombre
    conversacion.email_cliente = email

    pendiente["estado"] = "esperando_confirmacion"
    conversacion.datos_presupuesto_pendiente = pendiente

    conversacion.save(
        update_fields=[
            "nombre_cliente",
            "email_cliente",
            "datos_presupuesto_pendiente",
        ]
    )

    return {
        "guardado": True,
        "nombre": nombre,
        "email": email,
        "estado": pendiente["estado"],
    }




def extraer_cambio_cantidad_simple(mensaje):
    """
    Intenta extraer la nueva cantidad de mensajes comunes de modificación de cantidad,
    por ejemplo: "cambiar la cantidad de 3 a 2", "cambiar de 3 a 2 unidades",
    "quiero 2 en vez de 3", "cambiar a 2", "dejar 2".
    """
    texto = str(mensaje or "").strip().lower()

    # "de 3 a 2", "de 3 unidades a 2", "de 3 a 2 unidades"
    m = re.search(r"\bde\s+\d+(?:\s+unidades|\s+unid|\s+prendas)?\s+a\s+(\d+)\b", texto)
    if m:
        try:
            return int(m.group(1))
        except ValueError:
            pass

    # "2 en vez de 3", "2 unidades en vez de 3"
    m = re.search(r"\b(\d+)(?:\s+unidades|\s+unid|\s+prendas)?\s+(?:en vez|en lugar)\s+de\s+\d+\b", texto)
    if m:
        try:
            return int(m.group(1))
        except ValueError:
            pass

    # "en vez de 3 quiero 2", "en lugar de 3 dejar 2"
    m = re.search(r"\b(?:en vez|en lugar)\s+de\s+\d+.*?\b(?:quiero|dejar|dejá|deja|poner|poné|pone)?\s*(\d+)\b", texto)
    if m:
        try:
            return int(m.group(1))
        except ValueError:
            pass

    # "cambiar a 2", "cambiá la cantidad a 2", "modificar cantidad a 2", "ajustar a 2"
    m = re.search(r"\b(?:cambiar|cambiá|cambia|pasar|pasá|pasa|modificar|modificá|modifica|ajustar|ajustá|ajusta)\s+(?:la\s+cantidad\s+)?(?:a\s+)?(\d+)\b", texto)
    if m:
        try:
            return int(m.group(1))
        except ValueError:
            pass

    # "dejar 2", "poner 2", "solo 2", "solamente 2"
    m = re.search(r"\b(?:dejar|dejá|deja|poner|poné|pone|solo|solamente)\s+(\d+)\b", texto)
    if m:
        try:
            return int(m.group(1))
        except ValueError:
            pass

    return None


def conversar_con_agente(mensaje, conversacion_id):
    """
    Conversa con el cliente, guarda el historial
    y permite consultar el catálogo mediante Groq.
    """

    mensaje = str(mensaje or "").strip()

    if not mensaje:
        raise ValidationError("El mensaje no puede estar vacío.")

    try:
        conversacion = Conversacion.objects.get(
            id=conversacion_id,
            estado="abierta",
        )
    except Conversacion.DoesNotExist:
        raise ValidationError(
            "La conversación no existe o está cerrada."
        )

    # Guardar el mensaje del cliente.
    Mensaje.objects.create(
        conversacion=conversacion,
        tipo="cliente",
        contenido=mensaje,
    )

    # Comprobar si existe una verificación vigente de correo para esta sesión.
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
        contexto_verificacion = f"""
    ESTADO DE AUTORIZACIÓN:
    - El correo del cliente está VERIFICADO y VIGENTE: '{verificacion.email}'.
    - El cliente está plenamente autorizado para consultar sus presupuestos anteriores y para modificar presupuestos asociados a este correo.
    - No le pidas que vuelva a verificar su correo electrónico ni le envíes un nuevo código, ya está verificado en esta sesión.
    """
    else:
        contexto_verificacion = """
    ESTADO DE AUTORIZACIÓN:
    - El cliente todavía NO tiene su correo electrónico verificado en esta sesión.
    - Para consultar presupuestos anteriores o para modificar un presupuesto anterior, es obligatorio exigir la verificación previa del correo electrónico.
    - Solicitale su correo electrónico y utilizá la herramienta solicitar_codigo_verificacion.
    - Nunca consultes presupuestos ni prepares modificaciones de presupuestos anteriores hasta que el correo esté debidamente verificado.
    """

    # Comprobar si existe una propuesta pendiente activa en esta conversación.
    pendiente = conversacion.datos_presupuesto_pendiente or {}
    items_pendientes = pendiente.get("items", [])
    estado_pendiente = pendiente.get("estado")
    tiene_propuesta_activa = bool(
        items_pendientes and estado_pendiente in ("esperando_confirmacion", "esperando_datos_cliente")
    )

    contexto_propuesta = ""
    if tiene_propuesta_activa:
        detalles_propuesta = []
        for it in items_pendientes:
            p_id = it.get("prenda_id")
            cant = it.get("cantidad")
            prenda = Prenda.objects.filter(id=p_id).first()
            if prenda:
                subt = prenda.precio * cant
                detalles_propuesta.append(
                    f"  * Prenda ID: {prenda.id} | Nombre: '{prenda.nombre}' | "
                    f"Cantidad actual: {cant} | Precio unitario vigente: ${prenda.precio} | Subtotal: ${subt}"
                )
        orig_id = pendiente.get("presupuesto_original_id")
        orig_str = f" (preparada a partir del presupuesto anterior #{orig_id})" if orig_id else ""
        contexto_propuesta = f"""
    PROPUESTA DE PRESUPUESTO PENDIENTE ACTUAL EN SISTEMA{orig_str}:
    - Hay una propuesta pendiente activa en estado '{estado_pendiente}'.
    - Productos actualmente incluidos en la propuesta pendiente:
{chr(10).join(detalles_propuesta)}
    - Para modificar cantidades o productos de esta propuesta pendiente, ES OBLIGATORIO llamar a la herramienta 'modificar_presupuesto'.
    - Si el cliente solicita cambiar la cantidad de una prenda ya presente (por ejemplo, cambiar de 3 a 2), utilizá DIRECTAMENTE su Prenda ID indicado arriba con la nueva cantidad en la lista 'items' de 'modificar_presupuesto'. No consultes el catálogo para prendas que ya están en la propuesta.
    - NUNCA afirmes que modificaste la propuesta sin haber ejecutado exitosamente la herramienta 'modificar_presupuesto'.
"""

    instrucciones = f"""
    Sos el asistente comercial de una tienda de ropa.

    Respondé siempre en español argentino, con amabilidad,
    claridad y un tono natural.

    REGLAS GENERALES:

    - Nunca inventes productos, precios ni cantidades de stock.
    - Consultá el catálogo para responder sobre productos,
      precios, categorías o disponibilidad.
    - Utilizá únicamente información real obtenida de Django.
    - No inventes descuentos, promociones, talles ni colores.
    - Si preguntan por talles o colores, explicá que esa
      información no está disponible en el catálogo.
    - No prometas verificar información que no podés consultar.
    - No confirmes compras ni pagos.
    - No solicites datos bancarios ni de tarjetas.


    DESCARGA DE PRESUPUESTOS EN PDF:

    - Cuando el cliente solicite descargar, obtener o recibir un presupuesto en PDF, utilizá la herramienta obtener_pdf_presupuesto.
    - Si el cliente menciona un número de presupuesto, utilizá ese identificador.
    - Si no indica cuál presupuesto desea descargar, consultá primero el historial con consultar_presupuestos_anteriores.
    - Nunca inventes identificadores de presupuestos.
    - Si el correo no está verificado o la herramienta devuelve un error, explicale al cliente qué debe hacer.
    - Cuando la herramienta devuelva un enlace, presentalo como enlace descargable y no afirmes que el archivo fue enviado por correo.
    - PROHIBIDO TERMINANTEMENTE inventar enlaces, dominios, protocolos o rutas ficticias (por ejemplo: dominios de ejemplo, api/v1, presupuestos.tuDominio.com, etc.).
    - Todo enlace a PDF debe provenir exclusivamente de la herramienta obtener_pdf_presupuesto. Nunca devuelvas un enlace inventado en texto.

{contexto_verificacion}
{contexto_propuesta}

    PREPARACIÓN DE PRESUPUESTOS:

    - Si el cliente solicita un presupuesto, identificá primero
      qué prendas quiere y en qué cantidades.
    - Consultá el catálogo antes de preparar el presupuesto.
    - Utilizá exclusivamente los identificadores reales
      devueltos por la consulta del catálogo.
    - Si falta el producto o la cantidad, preguntá antes
      de preparar la propuesta.
    - Utilizá preparar_presupuesto únicamente cuando tengas
      identificados todos los productos y cantidades.
    - Si la herramienta devuelve un error, explicalo sin
      inventar resultados.
    - Después de preparar la propuesta, mostrá los productos,
      cantidades, precios y subtotales devueltos por la herramienta.
    - Luego solicitá nombre y correo electrónico del cliente.
    - Nunca afirmes que el presupuesto definitivo fue creado.
    - La propuesta pendiente no es un presupuesto definitivo.
    - La creación definitiva requiere una confirmación expresa
      del cliente y no debe realizarse automáticamente.
    - Antes de crear un presupuesto definitivo, debes mostrar al cliente
      los productos, cantidades, precios y total de la propuesta.
    - Debes solicitar nombre y correo electrónico del cliente.
      definitivamente el presupuesto debe escribir exactamente:
      CONFIRMAR PRESUPUESTO
    - Aclara que responder solamente "sí", "confirmo" u otra frase
      no confirma el presupuesto.
    - Nunca afirmes que el presupuesto definitivo fue creado hasta que
      el sistema te devuelva el resultado de la confirmación.
    - No intentes confirmar el presupuesto mediante herramientas de Groq.
    - Si el cliente quiere cambiar productos o cantidades de una
      propuesta pendiente, utiliza OBLIGATORIAMENTE la herramienta modificar_presupuesto.
    - Si el cliente solo quiere cambiar la cantidad de una prenda que ya está
      en la propuesta pendiente, NO consultes el catálogo: utilizá directamente
      su prenda_id con la nueva cantidad.
    - Solo consultá el catálogo si el cliente desea agregar una prenda nueva que no
      estaba en la propuesta.
    - Al modificar una propuesta, debes enviar la lista completa
      y actualizada de productos y cantidades en el parámetro 'items'.
    - Nunca inventes identificadores, precios ni stock.
    - Si el cliente quiere agregar una prenda, conserva los productos
      anteriores y agrega la nueva prenda a la lista completa.
    - Si quiere quitar una prenda, envía la lista completa sin esa prenda.
    - Después de modificar, muestra nuevamente los productos,
      cantidades, precios y total actualizado.
    - NUNCA afirmes que la propuesta fue modificada o guardada si no se ejecutó
      exitosamente la herramienta modificar_presupuesto.
    - Una propuesta modificada debe volver a esperar la confirmación
      explícita del cliente.
    - Modificar una propuesta nunca crea un presupuesto definitivo.


    CONSULTA DE PRESUPUESTOS ANTERIORES:

    - Exigir una verificación vigente de correo electrónico antes de consultar presupuestos anteriores.
    - Si todavía no verificó su correo, solicitá su dirección de correo electrónico y utilizá la herramienta solicitar_codigo_verificacion.
    - Si la herramienta solicitar_codigo_verificacion devuelve un error o indica que no hay presupuestos asociados al correo, comunicá exactamente ese mensaje y NUNCA afirmes que enviaste un código de verificación.
    - Cuando el cliente proporcione el código recibido, utilizá verificar_codigo_verificacion con el mismo correo electrónico y el código indicado.
    - Si la verificación falla, explicá el error y no consultes el historial.
    - Si la verificación es correcta o el correo ya está verificado, utilizá consultar_presupuestos_anteriores.
    - Mostrá número (ID), fecha, estado, productos, cantidades y total de cada presupuesto devuelto.
    - Consultá únicamente los presupuestos asociados al correo verificado.
    - No inventes presupuestos, fechas, importes ni estados.
    - Si no hay presupuestos, informá que no existen presupuestos registrados para ese correo.
    - Esta consulta nunca modifica, confirma ni cancela presupuestos.


    MODIFICACIÓN DE PRESUPUESTOS ANTERIORES:

    - Exigir una verificación vigente de correo electrónico antes de consultar o modificar presupuestos anteriores. Si no está verificado, pedile su correo y usá solicitar_codigo_verificacion.
    - Si el cliente solicita modificar un presupuesto anterior y ya indicó o seleccionó el número o ID de presupuesto (por ejemplo: "quiero modificar el presupuesto #3", "modificar el presupuesto 3", "el 3"):
      * Ejecutá directamente la herramienta preparar_modificacion_presupuesto_anterior enviando el número exacto del presupuesto como entero (presupuesto_id), comprobando que corresponda al ID real de la base de datos.
    - Si el cliente solicita modificar un presupuesto anterior pero todavía no indicó cuál:
      * Consultá su historial utilizando consultar_presupuestos_anteriores.
      * Mostrá los presupuestos encontrados con sus números (IDs), fechas, estados y totales.
      * Preguntale cuál de esos presupuestos desea modificar o utilizar como base para la nueva propuesta.
      * Una vez que el cliente elija o indique el número de presupuesto, ejecutá inmediatamente preparar_modificacion_presupuesto_anterior con ese presupuesto_id.
    - Al ejecutar preparar_modificacion_presupuesto_anterior:
      * La herramienta prepara una nueva propuesta en base al presupuesto anterior, con precios y stock actuales del catálogo.
      * El presupuesto original permanece intacto en la base de datos (nunca se modifica ni se sobrescribe).
      * No se descuenta stock ni se crea un presupuesto definitivo en este paso.
    - Si la herramienta devuelve un error, explicalo claramente sin inventar datos.
    - Si la preparación es correcta:
      * Mostrá los productos, cantidades, precios vigentes y total de la nueva propuesta preparada.
      * Aclarale al cliente que se preparó una nueva propuesta y que su presupuesto anterior original permanece sin cambios.
      * Preguntale qué cambios desea realizar (agregar o quitar productos, o modificar cantidades).
    - Para aplicar cambios sobre la nueva propuesta:
      * Si el cliente desea cambiar cantidades de los productos ya presentes, usá DIRECTAMENTE modificar_presupuesto con sus prenda_id y las nuevas cantidades (no consultes el catálogo).
      * Si el cliente desea agregar productos nuevos, consultá previamente el catálogo para obtener IDs reales y comprobar disponibilidad y stock.
      * Utilizá modificar_presupuesto enviando siempre la lista completa y actualizada de productos y cantidades.
      * Mostrá los productos y el total actualizado tras la modificación.
      * NUNCA afirmes que la propuesta fue modificada sin haber ejecutado exitosamente modificar_presupuesto.
    - Para confirmar la nueva propuesta:
      * Explicá que la nueva propuesta requiere confirmación explícita del cliente.
      * Para confirmarla definitivamente, el cliente debe escribir exactamente:
        CONFIRMAR PRESUPUESTO
      * Aclarale que escribir "sí", "ok" o "confirmo" no es suficiente.
      * Nunca confirmes automáticamente ni afirmes que se creó el presupuesto definitivo hasta que el cliente escriba CONFIRMAR PRESUPUESTO y el sistema devuelva el resultado.

    PRECIOS Y STOCK:

    - Mostrá los precios devueltos por el catálogo.
    - Informá únicamente el stock que devuelve Django.
    - No asegures disponibilidad futura.
    """

    herramientas = [
        {
            "type": "function",
            "function": {
                "name": "consultar_catalogo",
                "description": (
                    "Busca prendas reales disponibles en la tienda."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "termino": {
                            "type": "string",
                            "description": "Nombre o categoría de la prenda.",
                        }
                    },
                    "required": ["termino"],
                    "additionalProperties": False,
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "preparar_presupuesto",
                "description": (
                    "Prepara una propuesta de presupuesto pendiente "
                    "cuando el cliente solicita un presupuesto. "
                    "Primero consulta el catálogo y utiliza los "
                    "identificadores reales de las prendas."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "items": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "prenda_id": {
                                        "type": "integer",
                                    },
                                    "cantidad": {
                                        "type": "integer",
                                    },
                                },
                                "required": [
                                    "prenda_id",
                                    "cantidad",
                                ],
                                "additionalProperties": False,
                            },
                        },
                        "observaciones": {
                            "type": "string",
                        },
                    },
                    "required": ["items"],
                    "additionalProperties": False,
                },
            },
        },

        {
            "type": "function",
            "function": {
                "name": "modificar_presupuesto",
                "description": (
                    "Modifica una propuesta de presupuesto que ya está "
                    "pendiente. Se utiliza cuando el cliente quiere cambiar "
                    "cantidades, agregar o quitar productos. Si el cliente solo "
                    "cambia cantidades de prendas ya presentes en la propuesta, "
                    "utiliza directamente sus prenda_id y las nuevas cantidades. "
                    "Si desea agregar una prenda nueva, consultá antes el catálogo."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "items": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "prenda_id": {
                                        "type": "integer",
                                    },
                                    "cantidad": {
                                        "type": "integer",
                                    },
                                },
                                "required": [
                                    "prenda_id",
                                    "cantidad",
                                ],
                                "additionalProperties": False,
                            },
                        },
                        "observaciones": {
                            "type": "string",
                        },
                    },
                    "required": ["items"],
                    "additionalProperties": False,
                },
            },
        },

        {
            "type": "function",
            "function": {
                "name": "guardar_datos_cliente",
                "description": (
                    "Guarda el nombre y el correo electrónico "
                    "del cliente cuando ya fueron proporcionados "
                    "durante la conversación y existe una propuesta "
                    "de presupuesto pendiente."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "nombre": {
                            "type": "string",
                        },
                        "email": {
                            "type": "string",
                        },
                    },
                    "required": ["nombre", "email"],
                    "additionalProperties": False,
                },
            },
        },


        {
            "type": "function",
            "function": {
                "name": "consultar_presupuestos_anteriores",
                "description": (
                    "Consulta todos los presupuestos anteriores asociados al "
                    "correo electrónico verificado del cliente. Se utiliza cuando "
                    "el cliente solicita consultar o ver su historial de presupuestos, "
                    "o cuando desea modificar un presupuesto anterior pero todavía "
                    "no indicó qué número de presupuesto desea modificar."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {},
                    "required": [],
                    "additionalProperties": False,
                },
            },
        },

        {
            "type": "function",
            "function": {
                "name": "preparar_modificacion_presupuesto_anterior",
                "description": (
                    "Prepara una nueva propuesta basada en un presupuesto "
                    "anterior del cliente cuando solicita modificarlo o cuando "
                    "indica/selecciona el número o ID de presupuesto a modificar. "
                    "Recibe el ID numérico real (entero) del presupuesto en la base de datos. "
                    "Verifica que el correo esté verificado y que el presupuesto "
                    "pertenezca a ese correo. Prepara la propuesta con precios y "
                    "stock actuales. No modifica el presupuesto original, no crea "
                    "una compra ni descuenta stock."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "presupuesto_id": {
                            "type": "integer",
                            "description": (
                                "ID numérico real del presupuesto anterior en la base de datos."
                            ),
                        },
                    },
                    "required": ["presupuesto_id"],
                    "additionalProperties": False,
                },
            },
        },


        {
            "type": "function",
            "function": {
                "name": "solicitar_codigo_verificacion",
                "description": (
                    "Solicita un código de verificación por correo "
                    "cuando el cliente quiere consultar sus presupuestos "
                    "anteriores y todavía no verificó su identidad. "
                    "Solo enviará un código si el correo está asociado "
                    "a al menos un presupuesto existente en la tienda."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "email": {
                            "type": "string",
                            "description": "Correo electrónico del cliente.",
                        },
                    },
                    "required": ["email"],
                    "additionalProperties": False,
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "verificar_codigo_verificacion",
                "description": (
                    "Verifica el código de seis dígitos que el cliente "
                    "recibió por correo. Se utiliza después de que el "
                    "cliente proporciona el código."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "email": {
                            "type": "string",
                        },
                        "codigo": {
                            "type": "string",
                        },
                    },
                    "required": ["email", "codigo"],
                    "additionalProperties": False,
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "obtener_pdf_presupuesto",
                "description": (
                    "Obtiene el enlace de descarga en PDF de un presupuesto "
                    "anterior del cliente. Utiliza esta herramienta cuando "
                    "el cliente solicite descargar, obtener o ver un presupuesto "
                    "en PDF. Debe utilizar el ID numérico real del presupuesto, "
                    "obtenido previamente del historial de presupuestos. "
                    "No inventes ni supongas identificadores."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "presupuesto_id": {
                            "type": "integer",
                            "description": "ID numérico real del presupuesto.",
                        },
                    },
                    "required": ["presupuesto_id"],
                    "additionalProperties": False,
                },
            },
        },

    ]

    # Recuperar los últimos mensajes de la conversación.
    historial = list(
        conversacion.mensajes.order_by("-fecha_creacion")[:12]
    )

    historial.reverse()

    mensajes = [
        {
            "role": "system",
            "content": instrucciones,
        }
    ]

    for registro in historial:
        mensajes.append({
            "role": (
                "user" if registro.tipo == "cliente" else "assistant"
            ),
            "content": registro.contenido,
        })

    # Detectar si el cliente está solicitando una modificación de la propuesta pendiente
    mensaje_normalizado = mensaje.lower()
    palabras_modificacion = (
        "modificar", "modificacion", "modificación", "cambiar", "cambio",
        "cambios", "editar", "edicion", "edición", "actualizar", "actualizacion",
        "actualización", "corregir", "correccion", "corrección", "rehacer",
        "retomar", "recuperar", "ajustar", "ajuste", "ajustes", "reemplazar",
        "sustituir", "poner", "dejar", "quitar", "eliminar", "sacar", "agregar", "pasar",
    )
    patron_cambio_cantidad = bool(
        re.search(r"\bde\s+\d+\s+a\s+\d+\b", mensaje_normalizado)
        or re.search(r"\b(?:cambiar|cambiá|cambia|pasar|pasá|pasa|poner|poné|pone|dejar|dejá|deja|quiero)\s+(?:a\s+)?\d+\b", mensaje_normalizado)
        or re.search(r"\b\d+\s+(?:unidades|unid|prendas|camperas|remeras)\b", mensaje_normalizado)
    )
    es_solicitud_modificacion = tiene_propuesta_activa and (
        any(p in mensaje_normalizado for p in palabras_modificacion)
        or patron_cambio_cantidad
    )

    # Detectar si el cliente solicita descargar un presupuesto en PDF
    palabras_descarga = (
        "descargar", "descarga", "descargame", "descargá",
        "bajar", "bajame", "bajá", "pdf",
    )
    es_solicitud_descarga = any(
        p in mensaje_normalizado for p in palabras_descarga
    ) and any(
        k in mensaje_normalizado for k in ("presupuesto", "pdf", "presupuestos")
    )

    modificacion_ejecutada = False
    error_modificacion = None

    cliente = obtener_cliente_groq()

    for intento in range(4):

        respuesta = cliente.chat.completions.create(
            model="qwen/qwen3.8-27b",
            messages=mensajes,
            tools=herramientas,
            tool_choice="auto",
            max_completion_tokens=700,
        )

        mensaje_modelo = respuesta.choices[0].message

        if not mensaje_modelo.tool_calls:
            respuesta_texto = mensaje_modelo.content or (
                "No pude generar una respuesta. "
                "¿Podés reformular tu consulta?"
            )

            # Si el cliente solicitó descargar un presupuesto en PDF pero el modelo respondió en texto sin ejecutar la herramienta:
            if es_solicitud_descarga:
                match_id = re.search(
                    r"(?:presupuesto|presupuestos)\s*(?:nro|número|numero|id)?\s*#?\s*(\d+)",
                    mensaje_normalizado,
                )
                if not match_id:
                    match_id = re.search(r"#\s*(\d+)", mensaje_normalizado)
                if not match_id:
                    match_id = re.search(
                        r"\b(?:el\s+|descargar\s+|bajar\s+)?(\d+)\b",
                        mensaje_normalizado,
                    )

                if match_id:
                    try:
                        p_id = int(match_id.group(1))
                        res_pdf = obtener_pdf_presupuesto(
                            conversacion_id=conversacion.id,
                            presupuesto_id=p_id,
                        )
                        respuesta_texto = (
                            f"Podés descargar tu presupuesto en el siguiente enlace:\n\n"
                            f"{res_pdf['mensaje']}"
                        )
                    except ValidationError as err:
                        respuesta_texto = str(err)
                else:
                    verif = VerificacionEmailPresupuesto.objects.filter(
                        session_key=conversacion.session_key,
                        verificado=True,
                        fecha_expiracion__gt=timezone.now(),
                    ).order_by("-fecha_expiracion").first()

                    if verif is None:
                        respuesta_texto = (
                            "Para descargar un presupuesto en PDF primero debés verificar tu correo electrónico."
                        )
                    else:
                        try:
                            hist = consultar_presupuestos_anteriores(conversacion.id)
                            if hist["cantidad"] == 0:
                                respuesta_texto = (
                                    "Tu correo está verificado, pero todavía no encontramos presupuestos anteriores en tu historial."
                                )
                            else:
                                respuesta_texto = (
                                    f"Encontré {hist['cantidad']} presupuesto(s) asociado(s) a tu correo:\n\n"
                                )
                                for p in hist["presupuestos"]:
                                    respuesta_texto += (
                                        f"Presupuesto #{p['numero']} - Fecha: {p['fecha']} - Total: ${p['total']}\n"
                                    )
                                respuesta_texto += "\n¿Cuál de estos presupuestos deseás descargar en PDF? Indicame el número de presupuesto."
                        except ValidationError as err:
                            respuesta_texto = str(err)

            # Salvaguarda: neutralizar cualquier URL alucinada por Groq
            if es_solicitud_descarga or re.search(r"https?://|api/v1|/api/|\.pdf\b", respuesta_texto, re.IGNORECASE):
                if not ("/chat/presupuestos/" in respuesta_texto and "/pdf/" in respuesta_texto):
                    if any(bad in respuesta_texto.lower() for bad in ("http://", "https://", "api/v1", "/api/")):
                        respuesta_texto = re.sub(
                            r"https?://[^\s\)]+|/api/v1/[^\s\)]+",
                            "",
                            respuesta_texto,
                        ).strip()
                        if es_solicitud_descarga:
                            respuesta_texto = "Para descargar tu presupuesto utilizá el enlace oficial generado por el sistema."

            # Si el cliente solicitó modificar la propuesta pendiente pero no se ejecutó la herramienta:
            if es_solicitud_modificacion and not modificacion_ejecutada:
                nueva_cant = extraer_cambio_cantidad_simple(mensaje)
                if nueva_cant is not None and len(items_pendientes) == 1 and intento < 3:
                    try:
                        p_id = items_pendientes[0]["prenda_id"]
                        res_mod = modificar_presupuesto_pendiente(
                            conversacion_id=conversacion.id,
                            items=[{"prenda_id": p_id, "cantidad": nueva_cant}],
                        )
                        modificacion_ejecutada = True
                        mensajes.append(mensaje_modelo)
                        mensajes.append({
                            "role": "user",
                            "content": (
                                f"El sistema ya guardó en la base de datos la modificación solicitada: "
                                f"{nueva_cant} unidad(es) de la prenda ID {p_id}. "
                                f"Total actualizado: ${res_mod['total']}. "
                                f"Confirmá amablemente al cliente que la propuesta fue modificada con estos datos reales "
                                f"y recordale que para confirmarla definitivamente debe escribir exactamente: CONFIRMAR PRESUPUESTO."
                            ),
                        })
                        continue
                    except ValidationError as err:
                        error_modificacion = str(err)
                elif intento < 2:
                    mensajes.append(mensaje_modelo)
                    mensajes.append({
                        "role": "user",
                        "content": (
                            "ERROR: El cliente solicitó modificar la propuesta pendiente, pero no se ejecutó "
                            "la herramienta obligatoria 'modificar_presupuesto'. Debes ejecutar 'modificar_presupuesto' "
                            "con los items actualizados. No respondas en texto hasta haber ejecutado la herramienta."
                        ),
                    })
                    continue

                # Requisito 5: Si el modelo no ejecuta la herramienta o no proporciona los argumentos correctos,
                # el sistema debe evitar afirmar que la modificación fue guardada.
                palabras_afirmacion = (
                    "modifiqué", "he modificado", "se modificó", "actualicé",
                    "he actualizado", "se actualizó", "cambié", "he cambiado",
                    "nueva propuesta", "propuesta modificada", "total: $", "total de $",
                )
                afirma_modificacion = any(pa in respuesta_texto.lower() for pa in palabras_afirmacion)
                if afirma_modificacion or error_modificacion:
                    if error_modificacion:
                        respuesta_texto = (
                            f"No se pudo guardar la modificación de la propuesta: {error_modificacion}. "
                            "La propuesta pendiente anterior se mantiene sin cambios."
                        )
                    else:
                        respuesta_texto = (
                            "No se pudo registrar la modificación en el sistema porque no se ejecutó la actualización correspondiente. "
                            "Por favor, indicá qué producto y qué cantidad querés modificar para que podamos actualizar tu propuesta."
                        )

            Mensaje.objects.create(
                conversacion=conversacion,
                tipo="agente",
                contenido=respuesta_texto,
            )

            return respuesta_texto

        mensajes.append(mensaje_modelo)

        for llamada in mensaje_modelo.tool_calls:

            try:
                argumentos = json.loads(
                    llamada.function.arguments
                )

                if llamada.function.name == "consultar_catalogo":

                    resultado = consultar_catalogo_para_agente(
                        termino=argumentos.get("termino", "")
                    )

                elif llamada.function.name == "preparar_presupuesto":

                    resultado = guardar_presupuesto_pendiente(
                        conversacion_id=conversacion.id,
                        items=argumentos.get("items", []),
                        observaciones=argumentos.get(
                            "observaciones", ""
                        ),
                    )

                elif llamada.function.name == "modificar_presupuesto":
                    resultado = modificar_presupuesto_pendiente(
                        conversacion_id=conversacion.id,
                        items=argumentos.get("items", []),
                        observaciones=argumentos.get("observaciones"),
                    )
                    modificacion_ejecutada = True


                elif llamada.function.name == "consultar_presupuestos_anteriores":
                    resultado = consultar_presupuestos_anteriores(
                        conversacion_id=conversacion.id,
                    )

                elif llamada.function.name == "preparar_modificacion_presupuesto_anterior":

                    resultado = preparar_modificacion_presupuesto_anterior(
                        conversacion_id=conversacion.id,
                        presupuesto_id=argumentos.get("presupuesto_id"),
                    )

                elif llamada.function.name == "obtener_pdf_presupuesto":

                    resultado = obtener_pdf_presupuesto(
                        conversacion_id=conversacion.id,
                        presupuesto_id=argumentos.get("presupuesto_id"),
                    )

                    respuesta_pdf = (
                        f"Podés descargar tu presupuesto en el siguiente enlace:\n\n"
                        f"{resultado['mensaje']}"
                    )

                    Mensaje.objects.create(
                        conversacion=conversacion,
                        tipo="agente",
                        contenido=respuesta_pdf,
                    )

                    return respuesta_pdf

                elif llamada.function.name == "solicitar_codigo_verificacion":

                    resultado = enviar_codigo_verificacion_presupuestos(
                        conversacion_id=conversacion.id,
                        email=argumentos.get("email", ""),
                    )

                    respuesta_codigo = resultado["mensaje"]

                    Mensaje.objects.create(
                        conversacion=conversacion,
                        tipo="agente",
                        contenido=respuesta_codigo,
                    )

                    return respuesta_codigo

                elif llamada.function.name == "verificar_codigo_verificacion":

                    resultado = verificar_codigo_presupuestos(
                        conversacion_id=conversacion.id,
                        email=argumentos.get("email", ""),
                        codigo=argumentos.get("codigo", ""),
                    )


                elif llamada.function.name == "guardar_datos_cliente":

                    resultado = guardar_datos_cliente_presupuesto(
                        conversacion_id=conversacion.id,
                        nombre=argumentos.get("nombre", ""),
                        email=argumentos.get("email", ""),
                    )

                else:
                    resultado = {
                        "error": "Herramienta no autorizada."
                    }

            except (ValueError, TypeError, ValidationError) as error:
                if llamada.function.name == "modificar_presupuesto":
                    error_modificacion = str(error)
                if llamada.function.name == "obtener_pdf_presupuesto":
                    respuesta_error = str(error)
                    Mensaje.objects.create(
                        conversacion=conversacion,
                        tipo="agente",
                        contenido=respuesta_error,
                    )
                    return respuesta_error
                if llamada.function.name == "solicitar_codigo_verificacion":
                    respuesta_error = str(error)
                    Mensaje.objects.create(
                        conversacion=conversacion,
                        tipo="agente",
                        contenido=respuesta_error,
                    )
                    return respuesta_error
                resultado = {
                    "error": str(error)
                }

            mensajes.append({
                "role": "tool",
                "tool_call_id": llamada.id,
                "content": json.dumps(
                    resultado,
                    ensure_ascii=False,
                ),
            })

    raise ValidationError(
        "El agente alcanzó el límite de consultas permitido."
    )


def generar_presupuesto_desde_agente(
    conversacion_id,
    items,
    observaciones="",
):
    """
    Genera un presupuesto asociado a una conversación existente.
    La confirmación expresa del cliente debe verificarse antes
    de llamar a esta función.
    """

    try:
        conversacion = Conversacion.objects.get(
            id=conversacion_id,
            estado="abierta",
        )
    except Conversacion.DoesNotExist:
        raise ValidationError(
            "La conversación no existe o está cerrada."
        )

    if not conversacion.nombre_cliente.strip():
        raise ValidationError(
            "Primero necesitamos el nombre del cliente."
        )

    presupuesto = generar_presupuesto(
        nombre_cliente=conversacion.nombre_cliente,
        email_cliente=conversacion.email_cliente,
        items=items,
        conversacion_id=conversacion.id,
        observaciones=observaciones,
    )

    return presupuesto
    

@transaction.atomic
def confirmar_presupuesto_pendiente(conversacion_id):
    """
    Crea el presupuesto definitivo únicamente cuando
    existe una propuesta pendiente y el cliente confirmó.
    """

    try:
        conversacion = Conversacion.objects.select_for_update().get(
            id=conversacion_id,
            estado="abierta",
        )
    except Conversacion.DoesNotExist:
        raise ValidationError(
            "La conversación no existe o está cerrada."
        )

    pendiente = conversacion.datos_presupuesto_pendiente or {}

    if pendiente.get("estado") != "esperando_confirmacion":
        raise ValidationError(
            "No hay un presupuesto pendiente de confirmación."
        )

    if not conversacion.nombre_cliente.strip():
        raise ValidationError(
            "Falta el nombre del cliente."
        )

    if not conversacion.email_cliente.strip():
        raise ValidationError(
            "Falta el correo electrónico del cliente."
        )

    items = pendiente.get("items", [])

    if not items:
        raise ValidationError(
            "El presupuesto no contiene productos."
        )

    presupuesto = generar_presupuesto_desde_agente(
        conversacion_id=conversacion.id,
        items=items,
        observaciones=pendiente.get("observaciones", ""),
    )

    pendiente["estado"] = "confirmado"
    pendiente["presupuesto_id"] = presupuesto.id

    conversacion.datos_presupuesto_pendiente = pendiente

    conversacion.save(
        update_fields=["datos_presupuesto_pendiente"]
    )

    return presupuesto

@transaction.atomic
def cancelar_presupuesto_pendiente(conversacion_id):
    conversacion = Conversacion.objects.select_for_update().filter(
        id=conversacion_id,
        estado="abierta",
    ).first()

    if conversacion is None:
        raise ValidationError(
            "La conversación no existe o está cerrada."
        )

    pendiente = conversacion.datos_presupuesto_pendiente or {}

    if pendiente.get("estado") not in (
        "esperando_datos_cliente",
        "esperando_confirmacion",
    ):
        raise ValidationError(
            "No hay una propuesta pendiente para cancelar."
        )

    pendiente["estado"] = "cancelado"

    conversacion.datos_presupuesto_pendiente = pendiente

    conversacion.save(
        update_fields=["datos_presupuesto_pendiente"]
    )

    return True