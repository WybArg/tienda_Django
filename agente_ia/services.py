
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


def buscar_prendas(termino="", talle=None, color=None, limite=10):
    """
    Busca prendas disponibles en el catálogo admitiendo filtros por talle y color.
    Devuelve datos de la prenda y sus variantes activas con stock > 0.
    No modifica stock, precios ni pedidos.
    """

    prendas = Prenda.objects.filter(
        disponible=True,
        stock__gt=0,
    )

    termino_crudo = str(termino or "").strip()
    talle_filtro = str(talle or "").strip().upper() if talle else None
    color_filtro = str(color or "").strip() if color else None

    # Extraer y limpiar mención de talle de término
    m_talle = re.search(r"\b(?:talles?|en\s+talle)\s+([a-zA-Z0-9]+)\b", termino_crudo, re.IGNORECASE)
    if not m_talle:
        m_talle = re.search(r"\b(?:en\s+)?(xxxl|xxl|xl|xs|[sml])\b", termino_crudo, re.IGNORECASE)
    if m_talle:
        if not talle_filtro:
            talle_filtro = m_talle.group(1).upper()
        termino_crudo = re.sub(r"\b(?:talles?|en\s+talle)\s+[a-zA-Z0-9]+\b", "", termino_crudo, flags=re.IGNORECASE)
        termino_crudo = re.sub(r"\b(?:en\s+)?(?:xxxl|xxl|xl|xs|[sml])\b", "", termino_crudo, flags=re.IGNORECASE).strip()

    # Extraer y limpiar mención de color de término
    COLORES_COMUNES = (
        "azul", "rojo", "negro", "blanco", "verde", "gris",
        "amarillo", "bordo", "bordó", "marino", "marron", "marrón",
        "rosa", "naranja", "beige", "violeta"
    )
    for col in COLORES_COMUNES:
        if re.search(rf"\b(?:color\s+)?{col}\b", termino_crudo, re.IGNORECASE):
            if not color_filtro:
                color_filtro = col.capitalize()
            termino_crudo = re.sub(rf"\b(?:color\s+)?{col}\b", "", termino_crudo, flags=re.IGNORECASE).strip()
            break

    termino_limpio = termino_crudo.strip().rstrip(".,;!?")

    if termino_limpio:
        prendas = prendas.filter(
            Q(nombre__icontains=termino_limpio)
            | Q(descripcion__icontains=termino_limpio)
            | Q(categoria__icontains=termino_limpio)
        )

    if talle_filtro:
        prendas = prendas.filter(
            variantes__talle__iexact=talle_filtro,
            variantes__disponible=True,
            variantes__stock__gt=0,
        )

    if color_filtro:
        prendas = prendas.filter(
            variantes__color__icontains=color_filtro,
            variantes__disponible=True,
            variantes__stock__gt=0,
        )

    prendas = prendas.prefetch_related("variantes").distinct().order_by("nombre")[:limite]

    resultados = []

    for prenda in prendas:
        variantes_query = prenda.variantes.filter(disponible=True, stock__gt=0)
        variantes_activas = [
            {
                "id": v.id,
                "talle": v.talle,
                "color": v.color or "",
                "stock": v.stock,
                "sku": v.sku or "",
            }
            for v in variantes_query
        ]
        talles_disponibles = [v["talle"] for v in variantes_activas]
        colores_disponibles = list(dict.fromkeys(v["color"] for v in variantes_activas if v["color"]))

        # Stock específico si se filtró por talle
        stock_talle = None
        if talle_filtro:
            var_t = next((v for v in variantes_activas if v["talle"].upper() == talle_filtro.upper()), None)
            if var_t:
                stock_talle = var_t["stock"]

        resultados.append({
            "id": prenda.id,
            "nombre": prenda.nombre,
            "descripcion": prenda.descripcion,
            "categoria": prenda.get_categoria_display(),
            "precio": str(prenda.precio),
            "stock": prenda.stock,
            "stock_talle_filtrado": stock_talle,
            "talle_filtrado": talle_filtro,
            "color_filtrado": color_filtro,
            "variantes": variantes_activas,
            "talles_disponibles": talles_disponibles,
            "colores_disponibles": colores_disponibles,
        })

    return resultados


def obtener_prenda(prenda_id):
    """
    Obtiene los datos de una prenda por su identificador incluyendo variantes activas.
    """

    try:
        prenda = Prenda.objects.prefetch_related("variantes").get(id=prenda_id)
    except (Prenda.DoesNotExist, ValueError, TypeError):
        return None

    variantes_activas = [
        {
            "id": v.id,
            "talle": v.talle,
            "color": v.color or "",
            "stock": v.stock,
            "sku": v.sku or "",
        }
        for v in prenda.variantes.all()
        if v.disponible and v.stock > 0
    ]
    talles_disponibles = [v["talle"] for v in variantes_activas]
    colores_disponibles = list(dict.fromkeys(v["color"] for v in variantes_activas if v["color"]))

    return {
        "id": prenda.id,
        "nombre": prenda.nombre,
        "descripcion": prenda.descripcion,
        "categoria": prenda.get_categoria_display(),
        "precio": str(prenda.precio),
        "stock": prenda.stock,
        "disponible": prenda.disponible,
        "variantes": variantes_activas,
        "talles_disponibles": talles_disponibles,
        "colores_disponibles": colores_disponibles,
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
        enviados = send_mail(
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
        if enviados != 1:
            VerificacionEmailPresupuesto.objects.filter(
                id=verificacion.id,
            ).update(usado=True)
            raise ValidationError(
                "El servidor de correo no aceptó el envío del código. Intentá nuevamente."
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



def _normalizar_y_validar_items_presupuesto(items):
    """
    Normaliza y valida los artículos de un presupuesto o propuesta.
    Resuelve variantes y talles contra VariantePrenda de Django.
    Garantiza:
    - Agrupación por (prenda_id, variante_id, talle).
    - Validación de existencia y disponibilidad de prendas y variantes.
    - Validación de stock suficiente para cada variante o prenda base.
    - Exigencia de selección de talle cuando la prenda tiene múltiples variantes activas.
    - Asignación transparente para prendas con talle único 'Único' o sin variantes.
    Retorna (items_finales, resumen, total, prendas_db, variantes_map).
    """
    if not isinstance(items, list) or not items:
        raise ValidationError("El presupuesto debe incluir al menos una prenda.")

    items_procesados = []
    prenda_ids = set()

    for item in items:
        if not isinstance(item, dict):
            raise ValidationError("Los productos indicados no son válidos.")

        prenda_id = item.get("prenda_id") if item.get("prenda_id") is not None else item.get("id")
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
            raise ValidationError("El identificador de una prenda no es válido.")

        if (
            isinstance(cantidad, bool)
            or not isinstance(cantidad, int)
            or cantidad <= 0
        ):
            raise ValidationError("La cantidad debe ser mayor que cero.")

        variante_id = item.get("variante_id")
        if isinstance(variante_id, str) and variante_id.strip().isdigit():
            variante_id = int(variante_id.strip())
        elif isinstance(variante_id, bool) or not isinstance(variante_id, int):
            variante_id = None

        talle = str(item.get("talle") or "").strip()

        prenda_ids.add(prenda_id)
        items_procesados.append({
            "prenda_id": prenda_id,
            "cantidad": cantidad,
            "variante_id": variante_id,
            "talle": talle,
        })

    prendas_db = {
        p.id: p
        for p in Prenda.objects.prefetch_related("variantes")
        .filter(id__in=prenda_ids)
    }

    if len(prendas_db) != len(prenda_ids):
        raise ValidationError("Una o más prendas no existen en el catálogo.")

    for p in prendas_db.values():
        if not p.disponible:
            raise ValidationError(f"La prenda '{p.nombre}' no está disponible.")

    agrupados = {}
    variantes_map = {}

    for it in items_procesados:
        p = prendas_db[it["prenda_id"]]
        var_id = it["variante_id"]
        talle_str = it["talle"]
        cant = it["cantidad"]

        variante = None
        talle_final = ""

        if var_id:
            variante = p.variantes.filter(id=var_id).first()
            if not variante:
                raise ValidationError(f"La variante indicada no corresponde a la prenda '{p.nombre}'.")
            talle_final = variante.talle
        elif talle_str:
            variante = p.variantes.filter(talle__iexact=talle_str).first()
            if not variante:
                talles_disp = [v.talle for v in p.variantes.filter(disponible=True, stock__gt=0)]
                talles_texto = f" Talles disponibles: {', '.join(talles_disp)}." if talles_disp else ""
                raise ValidationError(f"El talle '{talle_str}' no existe o no está disponible para '{p.nombre}'.{talles_texto}")
            talle_final = variante.talle
        else:
            variantes_activas = list(p.variantes.filter(disponible=True))
            if len(variantes_activas) == 1 and variantes_activas[0].talle == "Único":
                variante = variantes_activas[0]
                talle_final = "Único"
            elif len(variantes_activas) > 1:
                talles_disp = [v.talle for v in variantes_activas if v.stock > 0]
                talles_texto = f" Talles disponibles: {', '.join(talles_disp)}." if talles_disp else ""
                raise ValidationError(f"Por favor indicá qué talle necesitás para '{p.nombre}'.{talles_texto}")
            elif len(variantes_activas) == 1:
                variante = variantes_activas[0]
                talle_final = variante.talle
            else:
                variante = None
                talle_final = ""

        key = (p.id, variante.id if variante else None, talle_final)
        agrupados[key] = agrupados.get(key, 0) + cant
        if variante:
            variantes_map[variante.id] = variante

    resumen = []
    total = Decimal("0.00")
    items_finales = []

    for (p_id, v_id, talle_final), cantidad_total in agrupados.items():
        prenda = prendas_db[p_id]
        variante = variantes_map.get(v_id)

        if variante:
            if not variante.disponible or variante.stock <= 0:
                raise ValidationError(f"El talle {variante.talle} de '{prenda.nombre}' no está disponible.")
            if cantidad_total > variante.stock:
                raise ValidationError(
                    f"Stock insuficiente para '{prenda.nombre}' en talle {variante.talle}. "
                    f"Stock actual: {variante.stock}."
                )
        else:
            if prenda.stock <= 0:
                raise ValidationError(f"La prenda '{prenda.nombre}' no está disponible.")
            if cantidad_total > prenda.stock:
                raise ValidationError(
                    f"Stock insuficiente para '{prenda.nombre}'. "
                    f"Stock actual: {prenda.stock}."
                )

        subtotal = prenda.precio * cantidad_total
        total += subtotal

        resumen.append({
            "prenda_id": prenda.id,
            "variante_id": v_id,
            "talle": talle_final,
            "nombre": prenda.nombre,
            "cantidad": cantidad_total,
            "precio": str(prenda.precio),
            "precio_unitario": str(prenda.precio),
            "subtotal": str(subtotal),
        })
        items_finales.append({
            "prenda_id": prenda.id,
            "variante_id": v_id,
            "talle": talle_final,
            "cantidad": cantidad_total,
        })

    return items_finales, resumen, total, prendas_db, variantes_map


@transaction.atomic
def generar_presupuesto(
    nombre_cliente,
    email_cliente="",
    items=None,
    conversacion_id=None,
    observaciones="",
):
    """
    Genera un presupuesto con precios actuales del catálogo y variantes seleccionadas.
    No crea pedidos, no inicia pagos y no descuenta stock.
    """

    nombre_cliente = str(nombre_cliente or "").strip()
    email_cliente = str(email_cliente or "").strip()

    if not nombre_cliente:
        raise ValidationError("El nombre del cliente es obligatorio.")

    items_finales, resumen, total, prendas_db, variantes_map = _normalizar_y_validar_items_presupuesto(items)
    if not items_finales:
        raise ValidationError("No se puede crear un presupuesto sin productos.")

    conversacion = None
    if conversacion_id is not None:
        try:
            conversacion = Conversacion.objects.get(id=conversacion_id)
        except Conversacion.DoesNotExist:
            raise ValidationError("La conversación indicada no existe.")

    presupuesto = Presupuesto.objects.create(
        conversacion=conversacion,
        nombre_cliente=nombre_cliente,
        email_cliente=email_cliente,
        observaciones=observaciones,
    )

    for item in items_finales:
        prenda = prendas_db[item["prenda_id"]]
        variante = variantes_map.get(item["variante_id"])
        DetallePresupuesto.objects.create(
            presupuesto=presupuesto,
            prenda=prenda,
            variante=variante,
            talle=item["talle"],
            nombre_prenda=prenda.nombre,
            precio_unitario=prenda.precio,
            cantidad=item["cantidad"],
        )

    return presupuesto


_clientes_ia = {}


def obtener_proveedor_ia():
    """
    Devuelve el proveedor de IA activo según la variable de entorno AGENTE_IA_PROVIDER.
    Por defecto utiliza 'groq' para conservar el comportamiento original.
    """
    proveedor = str(os.getenv("AGENTE_IA_PROVIDER", "groq") or "groq").strip().lower()
    if proveedor not in ("groq", "ollama"):
        raise ValidationError(
            f"Proveedor de IA no soportado: '{proveedor}'. Valores válidos: 'groq', 'ollama'."
        )
    return proveedor


def obtener_modelo_ia(proveedor=None):
    """
    Devuelve el nombre del modelo correspondiente al proveedor indicado.
    """
    prov = proveedor or obtener_proveedor_ia()
    if prov == "ollama":
        return str(os.getenv("OLLAMA_MODEL", "qwen3:1.7b") or "qwen3:1.7b").strip()
    return "qwen/qwen3.8-27b"


def _obtener_cliente_singleton(proveedor, api_key, base_url):
    """
    Crea o reutiliza una instancia singleton de OpenAI por proveedor, URL y API key.
    """
    global _clientes_ia
    clave_cache = (proveedor, base_url, api_key)
    cliente = _clientes_ia.get(clave_cache)
    if cliente is None:
        cliente = OpenAI(
            api_key=api_key,
            base_url=base_url,
        )
        _clientes_ia[clave_cache] = cliente
    return cliente


def obtener_cliente_groq():
    """
    Crea o reutiliza el cliente para conectarse con Groq.
    La clave API se obtiene del archivo .env.
    """
    api_key = os.getenv("GROQ_API_KEY")

    if not api_key:
        raise ValidationError(
            "No está configurada la clave API de Groq."
        )

    return _obtener_cliente_singleton(
        proveedor="groq",
        api_key=api_key,
        base_url="https://api.groq.com/openai/v1",
    )


def obtener_cliente_ia(proveedor=None):
    """
    Devuelve el cliente OpenAI-compatible singleton para el proveedor activo ('groq' u 'ollama').
    """
    prov = proveedor or obtener_proveedor_ia()
    if prov == "ollama":
        base_url = str(
            os.getenv("OLLAMA_BASE_URL", "http://ollama:11434/v1")
            or "http://ollama:11434/v1"
        ).strip()
        api_key = str(os.getenv("OLLAMA_API_KEY", "ollama") or "ollama").strip()
        return _obtener_cliente_singleton(
            proveedor="ollama",
            api_key=api_key,
            base_url=base_url,
        )
    return obtener_cliente_groq()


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


def consultar_catalogo_para_agente(termino="", talle=None, color=None):
    """
    Busca prendas reales para responder consultas comerciales.
    Solo devuelve productos disponibles y con stock.
    Distingue variante existente, disponible, sin stock o inexistente.
    """
    termino_str = str(termino or "").strip()
    talle_busqueda = talle
    color_busqueda = color

    if not talle_busqueda:
        m_t = re.search(r"\b(?:talles?|en\s+talle)\s+([a-zA-Z0-9]+)\b", termino_str, re.IGNORECASE)
        if not m_t:
            m_t = re.search(r"\b(?:en\s+)?(xxxl|xxl|xl|xs|[sml])\b", termino_str, re.IGNORECASE)
        if m_t:
            talle_busqueda = m_t.group(1).upper()

    prendas = buscar_prendas(
        termino=termino_str,
        talle=talle_busqueda,
        color=color_busqueda,
        limite=10,
    )

    if not prendas:
        termino_sin_talle = re.sub(r"\b(?:talles?|en\s+talle)\s+[a-zA-Z0-9]+\b", "", termino_str, flags=re.IGNORECASE)
        termino_sin_talle = re.sub(r"\b(?:en\s+)?(?:xxxl|xxl|xl|xs|[sml])\b", "", termino_sin_talle, flags=re.IGNORECASE).strip()
        prendas_base = Prenda.objects.filter(disponible=True).filter(
            Q(nombre__icontains=termino_sin_talle) | Q(descripcion__icontains=termino_sin_talle) | Q(categoria__icontains=termino_sin_talle)
        ) if termino_sin_talle else []

        if prendas_base and talle_busqueda:
            p_ej = prendas_base.first()
            var_existente = p_ej.variantes.filter(talle__iexact=talle_busqueda).first()
            talles_disponibles = [v.talle for v in p_ej.variantes.filter(disponible=True, stock__gt=0)]
            talles_str = f" Talles disponibles con stock: {', '.join(talles_disponibles)}." if talles_disponibles else " Actualmente no tiene stock en ningún talle."
            if var_existente:
                mensaje_no = f"La prenda '{p_ej.nombre}' existe pero actualmente no tiene stock disponible en talle {talle_busqueda}.{talles_str}"
            else:
                mensaje_no = f"La prenda '{p_ej.nombre}' no se ofrece en talle {talle_busqueda}.{talles_str}"
            return {
                "encontrado": False,
                "mensaje": mensaje_no,
                "productos": [],
            }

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


def _formatear_precio_ar(precio_valor):
    """Formatea un precio numérico/string al estilo argentino (ej: $15.000)."""
    try:
        dec = Decimal(str(precio_valor))
    except Exception:
        return f"${precio_valor}"
    entero = int(dec)
    decimales = dec - entero
    entero_fmt = f"{entero:,}".replace(",", ".")
    if decimales == 0:
        return f"${entero_fmt}"
    centavos = f"{decimales:.2f}".split(".")[1]
    return f"${entero_fmt},{centavos}"


def _formatear_respuesta_catalogo(productos, titulo_intro):
    """Construye una respuesta clara y natural manteniendo el formato del chat."""
    lineas = [titulo_intro, ""]
    for idx, p in enumerate(productos, 1):
        precio_fmt = _formatear_precio_ar(p["precio"])
        stock = p["stock"]
        unidad_txt = "unidad" if stock == 1 else "unidades"
        lineas.append(f"**{idx}. {p['nombre']}**")
        if p.get("descripcion"):
            lineas.append(f"- {p['descripcion']}")
        lineas.append(f"- Precio: **{precio_fmt}**")

        talle_filtrado = p.get("talle_filtrado")
        stock_talle = p.get("stock_talle_filtrado")
        if talle_filtrado and stock_talle is not None:
            u_txt = "unidad" if stock_talle == 1 else "unidades"
            lineas.append(f"- Stock en talle {talle_filtrado}: **{stock_talle} {u_txt}** (Stock total: {stock})")
        else:
            lineas.append(f"- Stock: {stock} {unidad_txt}")

        talles = p.get("talles_disponibles", [])
        if talles and not (len(talles) == 1 and talles[0] == "Único"):
            lineas.append(f"- Talles disponibles: {', '.join(talles)}")
        colores = p.get("colores_disponibles", [])
        if colores:
            lineas.append(f"- Colores disponibles: {', '.join(colores)}")

        lineas.append("")
    lineas.append("Si querés consultar por otro producto o armar un presupuesto, avisame.")
    return "\n".join(lineas).strip()


def _normalizar_nombre_prenda_para_busqueda(txt):
    """Normaliza el texto de búsqueda removiendo símbolos de marca, menciones de talle y palabras comunes."""
    t = str(txt or "").lower()
    t = re.sub(r"[®™]", "", t)
    t = re.sub(r"\b(?:talles?|en\s+talle)\s+[a-zA-Z0-9]+", " ", t)
    t = re.sub(
        r"\b(remeras?|camisetas?|camperas?|pantalones?|pantal[oó]n|buzos?|zapatillas?|zaparillas?|calzado|prendas?|m/l|manga\s+larga|hombre|mujer|para|con|de|del|en|unisex|talles?)\b",
        " ",
        t,
    )
    t = re.sub(r"\s+", " ", t).strip()
    return t


def _buscar_prenda_en_catalogo_por_mencion(nombre_crudo):
    """
    Busca una prenda en el catálogo activo a partir de una mención informal,
    abreviada o completa del cliente.
    """
    nombre_limpio = str(nombre_crudo or "").strip().rstrip(".,;!?")
    if not nombre_limpio:
        return None

    prendas_activas = list(Prenda.objects.filter(disponible=True))

    # 1. Coincidencia exacta o subcadena directa en el nombre oficial
    nl_lower = nombre_limpio.lower()
    for p in prendas_activas:
        if nl_lower == p.nombre.lower() or nl_lower in p.nombre.lower():
            return p

    # 2. Búsqueda por palabras normalizadas y puntuación de relevancia estricta
    nc_norm = _normalizar_nombre_prenda_para_busqueda(nombre_limpio)
    palabras = [w for w in nc_norm.split() if len(w) >= 3]
    if not palabras:
        return None

    mejor_prenda = None
    mejor_puntaje = 0
    for p in prendas_activas:
        p_norm = _normalizar_nombre_prenda_para_busqueda(p.nombre)
        puntos = 0
        if nc_norm and nc_norm in p_norm:
            puntos = len(nc_norm) * 10
        elif p_norm and p_norm in nc_norm and len(p_norm) >= 4:
            puntos = len(p_norm) * 8
        else:
            coincidencias = [w for w in palabras if w in p_norm]
            # Si el cliente especificó 2 o más palabras (ej. "nike air jordan"),
            # exigir que coincidan al menos 2 palabras para evitar sustituir por otra
            # prenda de la misma marca (ej. "nike pegasus 41").
            if len(palabras) >= 2 and len(coincidencias) < 2:
                continue
            # Si solo especificó 1 palabra, exigir coincidencia completa de esa palabra
            if len(palabras) == 1 and not coincidencias:
                continue
            puntos = sum(len(w) for w in coincidencias)
        if puntos > mejor_puntaje and puntos >= 3:
            mejor_puntaje = puntos
            mejor_prenda = p

    return mejor_prenda


def guardar_seleccion_informativa(conversacion_id, items):
    """
    Guarda o actualiza la selección informativa de productos consultados en la conversación.
    Conserva variantes y talles si fueron seleccionados.
    No crea una propuesta formal ni modifica stock ni crea presupuestos en BD.
    """
    try:
        conversacion = Conversacion.objects.get(id=conversacion_id, estado="abierta")
    except Conversacion.DoesNotExist:
        return None

    if not items or not isinstance(items, list):
        return None

    items_agrupados = {}
    for it in items:
        p_id = it.get("prenda_id")
        cant = it.get("cantidad", 1)
        v_id = it.get("variante_id")
        talle = str(it.get("talle") or "").strip()
        if isinstance(p_id, int) and p_id > 0 and isinstance(cant, int) and cant > 0:
            key = (p_id, v_id, talle)
            items_agrupados[key] = items_agrupados.get(key, 0) + cant

    if not items_agrupados:
        return None

    prenda_ids = {k[0] for k in items_agrupados.keys()}
    prendas = Prenda.objects.filter(id__in=prenda_ids, disponible=True)
    prendas_map = {p.id: p for p in prendas}

    resumen = []
    total = Decimal("0.00")
    items_validos = []

    for (p_id, v_id, talle), cant in items_agrupados.items():
        if p_id in prendas_map:
            p = prendas_map[p_id]
            subt = p.precio * cant
            total += subt
            resumen.append({
                "prenda_id": p.id,
                "variante_id": v_id,
                "talle": talle,
                "nombre": p.nombre,
                "cantidad": cant,
                "precio_unitario": str(p.precio),
                "subtotal": str(subt),
            })
            items_validos.append({
                "prenda_id": p.id,
                "variante_id": v_id,
                "talle": talle,
                "cantidad": cant,
            })

    if not items_validos:
        return None

    pendiente = conversacion.datos_presupuesto_pendiente or {}
    pendiente["seleccion_informativa"] = {
        "items": items_validos,
        "productos": resumen,
        "total": f"{total:.2f}",
        "fecha_actualizacion": timezone.now().isoformat(),
    }
    conversacion.datos_presupuesto_pendiente = pendiente
    conversacion.save(update_fields=["datos_presupuesto_pendiente"])

    return {
        "items": items_validos,
        "productos": resumen,
        "total": f"{total:.2f}",
    }


def obtener_seleccion_informativa(conversacion_id):
    """
    Recupera la selección informativa vigente de la conversación si existe,
    actualizada con precios y disponibilidad reales del catálogo, conservando talles.
    """
    try:
        conversacion = Conversacion.objects.get(id=conversacion_id, estado="abierta")
    except Conversacion.DoesNotExist:
        return None

    pendiente = conversacion.datos_presupuesto_pendiente or {}
    sel = pendiente.get("seleccion_informativa")
    if not sel or not isinstance(sel, dict) or not sel.get("items"):
        return None

    items = sel.get("items", [])
    prendas_db = {p.id: p for p in Prenda.objects.filter(id__in=[it["prenda_id"] for it in items], disponible=True)}

    resumen = []
    total = Decimal("0.00")
    items_actualizados = []

    for it in items:
        p_id = it.get("prenda_id")
        cant = it.get("cantidad", 1)
        v_id = it.get("variante_id")
        talle = it.get("talle", "")
        if p_id in prendas_db:
            p = prendas_db[p_id]
            subt = p.precio * cant
            total += subt
            resumen.append({
                "prenda_id": p.id,
                "variante_id": v_id,
                "talle": talle,
                "nombre": p.nombre,
                "cantidad": cant,
                "precio_unitario": p.precio,
                "subtotal": subt,
                "stock": p.stock,
            })
            items_actualizados.append({
                "prenda_id": p.id,
                "variante_id": v_id,
                "talle": talle,
                "cantidad": cant,
            })

    if not items_actualizados:
        return None

    return {
        "items": items_actualizados,
        "productos": resumen,
        "total": total,
    }

    if not items_actualizados:
        return None

    return {
        "items": items_actualizados,
        "productos": resumen,
        "total": total,
    }


def modificar_seleccion_informativa(conversacion_id, items_modificacion):
    """
    Aplica modificaciones a la selección informativa conservando los artículos no mencionados.
    Permite reducir cantidades, eliminar (cantidad=0 o accion='quitar'), cambiar talle o agregar prendas.
    """
    sel_actual = obtener_seleccion_informativa(conversacion_id)
    if not sel_actual:
        raise ValidationError("No hay una selección informativa previa para modificar.")

    items_actuales = [dict(it) for it in sel_actual["items"]]

    for mod in items_modificacion:
        p_id = mod.get("prenda_id")
        cant = mod.get("cantidad")
        talle = str(mod.get("talle") or "").strip()
        nuevo_talle = str(mod.get("nuevo_talle") or "").strip()
        accion = mod.get("accion")

        if not p_id and mod.get("nombre"):
            p_obj = _buscar_prenda_en_catalogo_por_mencion(mod["nombre"])
            if p_obj:
                p_id = p_obj.id

        if not p_id:
            raise ValidationError("No se pudo identificar el producto a modificar.")

        target = None
        for it in items_actuales:
            if it.get("prenda_id") == p_id:
                if talle and it.get("talle") and it.get("talle").upper() == talle.upper():
                    target = it
                    break
                elif not talle and target is None:
                    target = it

        if nuevo_talle:
            p_obj = Prenda.objects.filter(id=p_id).first()
            if not p_obj:
                raise ValidationError("La prenda no existe.")
            var_dest = p_obj.variantes.filter(talle__iexact=nuevo_talle, disponible=True).first()
            if not var_dest:
                raise ValidationError(f"El talle '{nuevo_talle}' no está disponible.")
            if target:
                target["variante_id"] = var_dest.id
                target["talle"] = var_dest.talle
                if cant is not None and cant > 0:
                    target["cantidad"] = cant
            else:
                items_actuales.append({
                    "prenda_id": p_id,
                    "variante_id": var_dest.id,
                    "talle": var_dest.talle,
                    "cantidad": cant or 1,
                })
        elif cant == 0 or accion == "quitar":
            if target:
                items_actuales.remove(target)
            else:
                items_actuales = [it for it in items_actuales if it.get("prenda_id") != p_id]
        elif cant is not None and cant > 0:
            if target:
                target["cantidad"] = cant
            else:
                items_actuales.append({
                    "prenda_id": p_id,
                    "variante_id": mod.get("variante_id"),
                    "talle": talle,
                    "cantidad": cant,
                })

    if not items_actuales:
        raise ValidationError("La selección no puede quedar vacía.")

    return guardar_seleccion_informativa(conversacion_id, items_actuales)


def _resolver_consulta_total_productos(texto, conversacion_id=None):
    """
    Detecta y resuelve consultas directas donde el cliente menciona productos con cantidades
    y solicita el precio, cálculo o total de los mismos.
    Calcula deterministamente los precios y el total sin llamar al LLM.
    Si se proporciona conversacion_id, persiste la selección informativa en la conversación.
    Si algún producto no se puede identificar, solicita aclaración en lugar de entregar
    un total parcial incompleto.
    """
    txt = str(texto or "").strip()
    if not txt:
        return None

    msg_norm = txt.lower()

    # Exclusiones que requieren intervención del orquestador / historial / confirmación / modificación
    if any(
        ex in msg_norm
        for ex in (
            "historial", "anterior", "anteriores", "previo", "previos", "pasado", "pasados",
            "pdf", "descargar", "codigo", "código", "confirmar", "cancelar",
            "modificar", "modificame", "modificá", "modifica",
            "cambiar", "cambiame", "cambiá", "cambia",
            "sacar", "sacame", "sacá", "saca",
            "quitar", "quitame", "quitá", "quita",
            "añadir", "añadime", "añadí", "añade",
            "agregar", "agregame", "agregá", "agrega",
            "sumar", "sumame", "sumá", "suma",
            "eliminar", "eliminame", "eliminá", "elimina",
            "borrar", "borrame", "borrá", "borra",
            "presupuesto", "presupuestar", "cotizar", "cotizacion", "cotización", "propuesta",
        )
    ):
        return None

    patron_cantidad_nc = r"(?:\b(?:\d+|un|una|uno|dos|tres|cuatro|cinco|seis|siete|ocho|nueve|diez)\b)"
    patron_cantidad_cap = r"(?:\b(\d+|un|una|uno|dos|tres|cuatro|cinco|seis|siete|ocho|nueve|diez)\b)"

    patron_pregunta_total_check = bool(
        re.search(
            r"\b(?:cu[aá]nto\s+(?:me\s+)?(?:sale|saldr[ií]a|cuesta|costar[ií]a|es|ser[ií]a)|"
            r"cu[aá]l\s+es\s+el\s+total|total\s+de\s+todo|qu[eé]\s+precio\s+tiene\s+todo|"
            r"cu[aá]nto\s+(?:me\s+)?sale|cu[aá]nto\s+es\s+por\s+todo|total\s+de\s+(?:las\s+)?prendas)\b",
            msg_norm,
        )
    )

    # Si menciona talle explícitamente sin consultar total/precio, derivar al orquestador para gestión de variantes/propuestas
    if not patron_pregunta_total_check and re.search(r"\btalles?\b", msg_norm):
        return None

    # Si la consulta no tiene cantidades, verificar si es una consulta sobre la selección informativa previa
    if not re.search(patron_cantidad_nc, msg_norm):
        if patron_pregunta_total_check and conversacion_id:
            sel = obtener_seleccion_informativa(conversacion_id)
            if sel and sel.get("productos"):
                lineas = ["El cálculo del total para los productos de tu selección actual es:\n"]
                for it in sel["productos"]:
                    subtotal_fmt = _formatear_precio_ar(it["subtotal"])
                    unitario_fmt = _formatear_precio_ar(it["precio_unitario"])
                    lineas.append(
                        f"- {it['cantidad']} x {it['nombre']}: {subtotal_fmt} "
                        f"(Precio unitario: {unitario_fmt})"
                    )
                total_fmt = _formatear_precio_ar(sel["total"])
                lineas.append(f"\n**Total: {total_fmt}**\n")
                lineas.append(
                    "Si querés que te arme una propuesta de presupuesto formal con estas prendas para confirmarla, avisame."
                )
                return "\n".join(lineas).strip()
        return None

    mapa_numeros = {
        "un": 1, "una": 1, "uno": 1, "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5,
        "seis": 6, "siete": 7, "ocho": 8, "nueve": 9, "diez": 10,
    }

    # 1. Si la pregunta está al inicio: remover sólo el encabezado de pregunta
    patron_pregunta_inicial = (
        r"^[¿?\s]*\b(?:cu[aá]nto\s+(?:me\s+)?(?:sale|saldr[ií]a|cuesta|costar[ií]a|es|ser[ií]a)(?:\s+(?:en\s+total|el\s+total|todo))?|"
        r"cu[aá]l\s+es\s+el\s+total|total\s+de\s+todo|qu[eé]\s+precio\s+tiene\s+todo|"
        r"cu[aá]nto\s+(?:me\s+)?sale|cu[aá]nto\s+es\s+por\s+todo|total\s+de\s+(?:las\s+)?prendas)\s*(?:de\s+|por\s+|si\s+(?:compro|llevo|pido)\s+)?\s*"
    )
    txt_sin_pregunta = re.sub(patron_pregunta_inicial, "", txt, flags=re.IGNORECASE).strip()

    # 2. Si la pregunta está al final (precedida por coma, signo o espacio)
    patron_pregunta_final = (
        r"(?:,\s*|\s+)[¿?]?\s*\b(?:cu[aá]nto\s+(?:me\s+)?(?:sale|saldr[ií]a|cuesta|costar[ií]a|es|ser[ií]a)|"
        r"cu[aá]l\s+es\s+el\s+total|total\s+de\s+todo|qu[eé]\s+precio\s+tiene\s+todo|"
        r"cu[aá]nto\s+(?:me\s+)?sale|cu[aá]nto\s+es\s+por\s+todo|total\s+de\s+(?:las\s+)?prendas)\b.*$"
    )
    txt_sin_pregunta = re.sub(patron_pregunta_final, "", txt_sin_pregunta, flags=re.IGNORECASE).strip()
    txt_sin_pregunta = txt_sin_pregunta.rstrip("?¿.,;!")

    # 2. Remover prefijos de saludo o verbos iniciales de solicitud
    txt_limpio = re.sub(
        r"^[¿?\s]*(?:hola|buen\s+d[ií]a|buenas\s+(?:tardes?|d[ií]as?|noches?)|por\s+favor|"
        r"quiero\s+comprar|quiero|quisiera|necesito|me\s+gustar[ií]a\s+comprar|me\s+gustar[ií]a|"
        r"cotizame|cotizar|me\s+llevo|llevo|llevar[ií]a|voy\s+a\s+llevar|voy\s+a\s+comprar|"
        r"precio\s+(?:de|por)|dame|separame|apartame|anotame)\s*",
        "",
        txt_sin_pregunta,
        flags=re.IGNORECASE,
    ).strip().rstrip(":,¿?")

    # 3. Separar por conectores entre items cuando van seguidos de otra cantidad
    patron_separador = r"(?:,\s*(?:y\s+|e\s+)?|\s+(?:y|e|m[aá]s|junto\s+con|y\s+tambi[eé]n)\s+)(?=" + patron_cantidad_nc + r"\b)"
    fragmentos = re.split(patron_separador, txt_limpio, flags=re.IGNORECASE)

    items_raw = []
    for frag in fragmentos:
        frag_str = frag.strip()
        if not frag_str:
            continue
        m = re.search(
            patron_cantidad_cap + r"\s*(?:de\s+|unidades?\s+(?:de\s+)?)?(.+)",
            frag_str,
            flags=re.IGNORECASE,
        )
        if m:
            cant_str, prod_str = m.groups()
            cant = int(cant_str) if cant_str.isdigit() else mapa_numeros.get(cant_str.lower(), 1)
            # Limpiar posibles restos de pregunta en el fragmento del producto
            prod_str = re.split(r"[,;]?\s*[¿?]|,\s*(?:cu[aá]nto|cu[aá]l|qu[eé]|total)", prod_str, flags=re.IGNORECASE)[0].strip()
            items_raw.append((cant, prod_str.strip().rstrip(".,;!?")))
        else:
            items_raw.append((None, frag_str))

    if not items_raw:
        return None

    cantidades_por_item = {}
    prendas_encontradas = {}
    productos_no_encontrados = []

    for cant, prod_str in items_raw:
        if cant is None:
            productos_no_encontrados.append(prod_str)
            continue

        m_talle = re.search(r"\b(?:talles?|en\s+talle)\s+([a-zA-Z0-9]+)\b", prod_str, flags=re.IGNORECASE)
        talle_mencion = m_talle.group(1).upper() if m_talle else ""

        prenda = _buscar_prenda_en_catalogo_por_mencion(prod_str)
        if prenda:
            variante = None
            if talle_mencion:
                variante = prenda.variantes.filter(talle__iexact=talle_mencion, disponible=True).first()
                talle_final = variante.talle if variante else talle_mencion
            else:
                unica_var = prenda.variantes.filter(disponible=True).first() if prenda.variantes.filter(disponible=True).count() == 1 else None
                talle_final = unica_var.talle if (unica_var and unica_var.talle == "Único") else ""
                variante = unica_var if talle_final else None

            item_key = (prenda.id, variante.id if variante else None, talle_final)
            cantidades_por_item[item_key] = cantidades_por_item.get(item_key, 0) + cant
            prendas_encontradas[prenda.id] = prenda
        else:
            productos_no_encontrados.append(prod_str)

    if productos_no_encontrados:
        if cantidades_por_item:
            # Hay productos identificados pero otros no: NO devolver total parcial engañoso
            lineas = ["Pudimos identificar los siguientes productos en nuestro catálogo:\n"]
            for (p_id, v_id, t_final), cant in cantidades_por_item.items():
                p = prendas_encontradas[p_id]
                sub = p.precio * cant
                t_label = f" (Talle {t_final})" if t_final and t_final != "Único" else ""
                lineas.append(f"- {cant} x {p.nombre}{t_label}: {_formatear_precio_ar(sub)}")
            lineas.append(f"\nSin embargo, no encontramos en el catálogo: {', '.join(productos_no_encontrados)}.")
            lineas.append("Por favor, indicame el nombre o modelo exacto de esas prendas para poder calcular el total completo.")
            return "\n".join(lineas).strip()
        else:
            return None

    if not cantidades_por_item:
        return None

    # Guardar selección informativa si se proporciona la conversación
    if conversacion_id:
        items_guardar = [
            {
                "prenda_id": pid,
                "variante_id": vid,
                "talle": t_fin,
                "cantidad": c,
            }
            for (pid, vid, t_fin), c in cantidades_por_item.items()
        ]
        sel_prev = obtener_seleccion_informativa(conversacion_id)
        if sel_prev and sel_prev.get("items"):
            combinados = {}
            for it_prev in sel_prev["items"]:
                k = (it_prev.get("prenda_id"), it_prev.get("variante_id"), it_prev.get("talle") or "")
                combinados[k] = dict(it_prev)
            for it_new in items_guardar:
                k = (it_new.get("prenda_id"), it_new.get("variante_id"), it_new.get("talle") or "")
                combinados[k] = dict(it_new)
            items_guardar = list(combinados.values())
        guardar_seleccion_informativa(conversacion_id, items_guardar)

    items_calculados = []
    total = Decimal("0.00")
    for (p_id, v_id, t_final), cant in cantidades_por_item.items():
        prenda = prendas_encontradas[p_id]
        subtotal = prenda.precio * cant
        total += subtotal
        items_calculados.append({
            "nombre": prenda.nombre,
            "talle": t_final,
            "cantidad": cant,
            "precio_unitario": prenda.precio,
            "subtotal": subtotal,
        })

    lineas = ["El cálculo del total para los productos consultados es:\n"]
    for it in items_calculados:
        subtotal_fmt = _formatear_precio_ar(it["subtotal"])
        unitario_fmt = _formatear_precio_ar(it["precio_unitario"])
        t_label = f" (Talle {it['talle']})" if it.get("talle") and it["talle"] != "Único" else ""
        lineas.append(
            f"- {it['cantidad']} x {it['nombre']}{t_label}: {subtotal_fmt} "
            f"(Precio unitario: {unitario_fmt})"
        )
    total_fmt = _formatear_precio_ar(total)
    lineas.append(f"\n**Total: {total_fmt}**\n")
    lineas.append(
        "Si querés que te arme una propuesta de presupuesto formal con estas prendas para confirmarla, avisame."
    )
    return "\n".join(lineas).strip()


def resolver_consulta_catalogo_directa(mensaje, conversacion_id=None):
    """
    Resuelve consultas directas y simples del catálogo (categorías, catálogo general,
    precio o stock de un producto nombrado, y cálculo de total de varios productos)
    directamente desde Django sin llamar a Groq.
    Retorna el texto de respuesta si aplica de forma conservadora, o None para derivar a Groq.
    """
    texto = str(mensaje or "").strip()
    if not texto:
        return None

    msg_norm_pre = texto.lower()

    # -2. Despedidas frecuentes (no alteran estado ni arrastran palabras a búsquedas)
    if re.search(
        r"^(?:bueno[\s,]+eso\s+es\s+todo|eso\s+es\s+todo|nada\s+m[aá]s(?:[\s,]+gracias)?|"
        r"muchas\s+gracias|gracias|hasta\s+luego|chau|adi[oó]s|nos\s+vemos)[!.\s]*$",
        msg_norm_pre,
    ):
        return "¡Gracias por tu consulta! Si necesitás algo más, acá estoy. ¡Hasta luego!"

    # -1. Intención explícita de iniciar un presupuesto nuevo
    if re.search(
        r"\b(?:otro\s+presupuesto\s+nuevo|presupuesto\s+nuevo|nuevo\s+presupuesto|"
        r"(?:empezar|comenzar|iniciar|crear|armar|hacer)\s+(?:otro|un\s+nuevo)\s+presupuesto)\b",
        msg_norm_pre,
    ):
        if conversacion_id:
            conv_obj = Conversacion.objects.filter(id=conversacion_id).first()
            if conv_obj:
                pend = dict(conv_obj.datos_presupuesto_pendiente or {})
                pend.pop("seleccion_informativa", None)
                pend.pop("items", None)
                pend.pop("datos_cliente", None)
                conv_obj.datos_presupuesto_pendiente = pend
                conv_obj.save(update_fields=["datos_presupuesto_pendiente"])
        return (
            "¡Claro! Podemos comenzar un presupuesto nuevo desde cero. "
            "¿Qué productos y cantidades te gustaría agregar?"
        )

    # -0.5. Mostrar selección actual si el cliente la solicita explícitamente
    if conversacion_id and re.search(
        r"\b(?:mostrar|mostrame|ver|cu[aá]l\s+es)\s+(?:mi\s+)?selecci[oó]n(?:\s+actual)?\b",
        msg_norm_pre,
    ):
        sel = obtener_seleccion_informativa(conversacion_id)
        if not sel or not sel.get("productos"):
            return "Tu selección actual está vacía. Contame qué productos querés agregar."
        lineas = ["Tu selección actual es:\n"]
        for it in sel["productos"]:
            subtotal_fmt = _formatear_precio_ar(it["subtotal"])
            talle_txt = f" (Talle {it['talle']})" if it.get("talle") else ""
            lineas.append(f"- {it['cantidad']} x {it['nombre']}{talle_txt}: {subtotal_fmt}")
        lineas.append(f"\n**Total:** {_formatear_precio_ar(sel['total'])}")
        return "\n".join(lineas)

    # 0. Detección y cálculo directo de total para múltiples productos con cantidades
    res_total = _resolver_consulta_total_productos(texto, conversacion_id=conversacion_id)
    if res_total is not None:
        return res_total

    msg_norm = texto.lower()

    # 1. Exclusiones conservadoras: cualquier señal de presupuesto, modificación,
    # historial, recomendación, asesoramiento, atributos no soportados o referencia ambigua -> Groq.
    exclusiones = (
        "presupuesto", "cotizar", "cotizacion", "cotización", "comprar", "compro",
        "carrito", "pago", "pagos", "mercado pago", "envio", "envios", "envíos",
        "cuota", "cuotas", "confirmar", "cancelar",
        "modificar", "modificacion", "modificación", "modificame", "modificá", "modifica",
        "cambiar", "cambio", "cambiame", "cambiá", "cambia",
        "agregar", "agregame", "agregá", "agrega",
        "quitar", "quitame", "quitá", "quita",
        "sacar", "sacame", "sacá", "saca",
        "eliminar", "eliminame", "eliminá", "elimina",
        "borrar", "borrame", "borrá", "borra",
        "historial", "anteriores", "previos", "pasados", "pdf", "descargar",
        "bajar", "codigo", "código", "verific", "reenviar", "@",
        "recomend", "conviene", "mejor", "actividad fisica", "actividad física",
        "invierno", "verano", "otoño", "primavera", "escalada", "trekking",
        "running", "esqui", "esquí", "snowboard", "conjunto", "combinar",
        "para que", "para qué", "sirve", "diferencia", "compar", "ayuda",
        "talle", "talles", "color", "colores", "descuento", "descuentos",
        "promocion", "promoción", "promo", "local", "horario", "horarios", "retirar",
    )
    if any(ex in msg_norm for ex in exclusiones):
        return None

    # Excluir solicitudes con cantidades explícitas (posible armado de presupuesto)
    if re.search(
        r"\b(?:quiero|quisiera|necesito|me\s+llevo|llevo|dame|separame|apartame|armame|haceme|preparame|anotame)\b"
        r".*?(?:\b\d+\b|\b(?:dos|tres|cuatro|cinco|seis|siete|ocho|nueve|diez)\b)",
        msg_norm,
    ):
        return None

    # Excluir referencias anafóricas que dependen del historial de conversación
    if re.search(
        r"\b(?:este|esta|ese|esa|aquel|aquella)\s+(?:producto|prenda|remera|campera|pantal[oó]n|buzo|art[ií]culo)\b"
        r"|\b(?:el\s+primero|la\s+primera|el\s+segundo|la\s+segunda|el\s+otro|la\s+otra)\b",
        msg_norm,
    ):
        return None

    # 2. Detección de consulta directa de precio o stock de un producto nombrado
    match_producto = (
        re.search(
            r"(?:cu[aá]nto\s+(?:cuesta|sale|vale)|qu[eé]\s+precio\s+tiene|precio\s+de(?:l|\s+la)?|valor\s+de(?:l|\s+la)?)\s+(.+)",
            msg_norm,
        )
        or re.search(
            r"(?:cu[aá]nto\s+stock\s+(?:queda|hay|tiene|tienen)\s+de(?:l|\s+la)?|hay\s+stock\s+de(?:l|\s+la)?|tienen\s+stock\s+de(?:l|\s+la)?|stock\s+de(?:l|\s+la)?)\s+(.+)",
            msg_norm,
        )
    )
    if match_producto:
        termino = re.sub(r"[?!.,;]+$", "", match_producto.group(1)).strip()
        termino = re.sub(r"^(?:la|el|las|los|un|una)\s+", "", termino).strip()
        if termino and termino not in ("producto", "prenda", "articulo", "artículo"):
            res = consultar_catalogo_para_agente(termino=termino)
            if not res["encontrado"]:
                termino_sin_cat = re.sub(
                    r"\b(?:remeras?|camisetas?|camperas?|pantal[oó]n|pantalones|buzos?|prendas?)\b",
                    "",
                    termino,
                ).strip()
                if termino_sin_cat and len(termino_sin_cat) >= 3:
                    res = consultar_catalogo_para_agente(termino=termino_sin_cat)
            if res["encontrado"]:
                if conversacion_id:
                    guardar_ultimo_catalogo_consultado(conversacion_id, termino, res["productos"])
                return _formatear_respuesta_catalogo(
                    res["productos"],
                    "Acá tenés la información actualizada de precio y stock:",
                )
            # Si no hubo coincidencia exacta, derivar a Groq para mayor flexibilidad
            return None

    # 3. Detección de listado por categoría
    mapa_categorias = {
        "remera": ("remeras", "remeras"),
        "remeras": ("remeras", "remeras"),
        "camiseta": ("remeras", "remeras"),
        "camisetas": ("remeras", "remeras"),
        "pantalon": ("pantalones", "pantalones"),
        "pantalón": ("pantalones", "pantalones"),
        "pantalones": ("pantalones", "pantalones"),
        "campera": ("camperas", "camperas"),
        "camperas": ("camperas", "camperas"),
        "buzo": ("buzos", "buzos"),
        "buzos": ("buzos", "buzos"),
        "calzado": ("calzado", "calzado"),
        "zapatilla": ("calzado", "zapatillas"),
        "zapatillas": ("calzado", "zapatillas"),
        "zaparilla": ("calzado", "zapatillas"),
        "zaparillas": ("calzado", "zapatillas"),
        "accesorio": ("accesorios", "accesorios"),
        "accesorios": ("accesorios", "accesorios"),
    }

    intencion_ver_listado = bool(
        re.search(
            r"\b(?:ver|mostrar|mostrame|mostranos|tienen|ten[eé]s|hay|disponibles?|stock|cat[aá]logo|venden|ofrecen|opciones?|modelos?)\b",
            msg_norm,
        )
    )

    if intencion_ver_listado:
        for palabra, (cat_valor, cat_label) in mapa_categorias.items():
            if re.search(rf"\b{re.escape(palabra)}\b", msg_norm):
                # Extraer posibles filtros adicionales (ej: marca "nike", "adidas")
                stopwords_cat = {
                    "buenas", "tarde", "tardes", "dias", "días", "noches", "hola",
                    "me", "gustaria", "gustaría", "quiero", "quisiera", "necesito", "busco",
                    "ver", "mostrar", "mostrame", "mostranos",
                    "las", "los", "la", "el", "un", "una", "unas", "unos", "de", "del",
                    "que", "qué", "tengas", "tienen", "tenes", "tenés", "hay", "en",
                    "tienda", "disponibles", "disponible", "stock", "catalogo", "catálogo",
                    "venden", "ofrecen", "algunas", "algunos", "opciones", "modelos", "por", "favor",
                    palabra,
                }
                tokens_extra = [
                    w for w in re.findall(r"[a-zA-Z0-9áéíóúñü]+", msg_norm)
                    if len(w) >= 3 and w not in stopwords_cat
                ]
                if tokens_extra:
                    erratas_marcas = {
                        "nick": "nike",
                        "nyke": "nike",
                        "adiddas": "adidas",
                        "addidas": "adidas",
                        "rebook": "reebok",
                        "anslita": "ansilta",
                    }
                    tokens_corregidos = [erratas_marcas.get(t, t) for t in tokens_extra]
                    termino_busqueda = " ".join(tokens_corregidos)
                    res = consultar_catalogo_para_agente(termino=termino_busqueda)
                    productos_filtrados = []
                    if res["encontrado"]:
                        for prod in res["productos"]:
                            cat_prod = (prod.get("categoria") or "").lower()
                            nom_prod = (prod.get("nombre") or "").lower()
                            if cat_prod == cat_valor or (cat_valor == "calzado" and "zapatilla" in nom_prod):
                                productos_filtrados.append(prod)
                    if not productos_filtrados:
                        return (
                            f"En este momento no tenemos {cat_label} '{termino_busqueda}' disponibles en la tienda."
                        )
                    if conversacion_id:
                        guardar_ultimo_catalogo_consultado(conversacion_id, termino_busqueda, productos_filtrados)
                    return _formatear_respuesta_catalogo(
                        productos_filtrados,
                        f"Estas son las opciones de {cat_label} ({termino_busqueda}) disponibles en la tienda:",
                    )

                res = consultar_catalogo_para_agente(termino=cat_valor)
                if not res["encontrado"] and cat_valor.endswith("s"):
                    # Fallback al singular por si el nombre contiene la palabra aunque la categoría sea 'otros'
                    res = consultar_catalogo_para_agente(termino=cat_valor[:-1])
                if not res["encontrado"]:
                    return (
                        f"En este momento no tenemos {cat_label} disponibles con stock en la tienda. "
                        "Si querés, podés consultarme por otras categorías como remeras, camperas o pantalones."
                    )
                if conversacion_id:
                    guardar_ultimo_catalogo_consultado(conversacion_id, cat_valor, res["productos"])
                return _formatear_respuesta_catalogo(
                    res["productos"],
                    f"Con gusto te muestro las opciones de {cat_label} disponibles en la tienda:",
                )

        # Catálogo general (ej: "¿Qué productos tienen disponibles?", "Ver catálogo", "mostrame algunas opciones")
        if re.search(
            r"\b(?:productos?|prendas?|ropa|cat[aá]logo|art[ií]culos?|todo|opciones?|modelos?)\b",
            msg_norm,
        ):
            prendas = buscar_prendas(termino="", limite=20)
            if not prendas:
                return "En este momento no hay prendas disponibles con stock en la tienda."
            if conversacion_id:
                guardar_ultimo_catalogo_consultado(conversacion_id, "catalogo", prendas)
            return _formatear_respuesta_catalogo(
                prendas,
                "Estas son las prendas disponibles actualmente en la tienda:",
            )

    return None

def guardar_solicitud_pendiente_talle(conversacion_id, prenda_id, cantidad=1, accion="preparar", talles_disponibles=None):
    """
    Registra en la conversación una solicitud pendiente que requiere definición de talle
    para poder concretar la propuesta o modificación.
    """
    try:
        conversacion = Conversacion.objects.get(id=conversacion_id, estado="abierta")
    except Conversacion.DoesNotExist:
        return None

    prenda = Prenda.objects.filter(id=prenda_id).first()
    if not prenda:
        return None

    if talles_disponibles is None:
        talles_disponibles = [v.talle for v in prenda.variantes.filter(disponible=True, stock__gt=0)]

    pendiente = conversacion.datos_presupuesto_pendiente or {}
    pendiente["solicitud_pendiente"] = {
        "tipo": "talle",
        "prenda_id": prenda.id,
        "nombre": prenda.nombre,
        "cantidad": int(cantidad or 1),
        "accion": accion,  # 'preparar', 'agregar', 'modificar'
        "talles_disponibles": talles_disponibles,
        "fecha": timezone.now().isoformat(),
    }
    conversacion.datos_presupuesto_pendiente = pendiente
    conversacion.save(update_fields=["datos_presupuesto_pendiente"])
    return pendiente["solicitud_pendiente"]


def obtener_solicitud_pendiente_talle(conversacion_id):
    """Recupera la solicitud pendiente de talle si existe en la conversación."""
    try:
        conversacion = Conversacion.objects.get(id=conversacion_id, estado="abierta")
    except Conversacion.DoesNotExist:
        return None
    pendiente = conversacion.datos_presupuesto_pendiente or {}
    return pendiente.get("solicitud_pendiente")


def limpiar_solicitud_pendiente_talle(conversacion_id):
    """Elimina la solicitud pendiente de talle de la conversación."""
    try:
        conversacion = Conversacion.objects.get(id=conversacion_id, estado="abierta")
    except Conversacion.DoesNotExist:
        return
    pendiente = conversacion.datos_presupuesto_pendiente or {}
    if "solicitud_pendiente" in pendiente:
        del pendiente["solicitud_pendiente"]
        conversacion.datos_presupuesto_pendiente = pendiente
        conversacion.save(update_fields=["datos_presupuesto_pendiente"])


def guardar_ultimo_catalogo_consultado(conversacion_id, termino, productos):
    """Guarda en la conversación el último conjunto de prendas consultadas en catálogo."""
    try:
        conversacion = Conversacion.objects.get(id=conversacion_id, estado="abierta")
    except Conversacion.DoesNotExist:
        return
    pendiente = conversacion.datos_presupuesto_pendiente or {}
    prods_resumen = []
    for p in productos:
        prods_resumen.append({
            "prenda_id": p.get("id") or p.get("prenda_id"),
            "nombre": p.get("nombre", ""),
            "precio": str(p.get("precio", "")),
            "talles_disponibles": p.get("talles_disponibles", []),
            "colores_disponibles": p.get("colores_disponibles", []),
        })
    pendiente["ultimo_catalogo_consultado"] = {
        "termino": str(termino or ""),
        "productos": prods_resumen,
        "fecha": timezone.now().isoformat(),
    }
    conversacion.datos_presupuesto_pendiente = pendiente
    conversacion.save(update_fields=["datos_presupuesto_pendiente"])


def obtener_ultimo_catalogo_consultado(conversacion_id):
    """Recupera los productos de la última consulta de catálogo realizada en la conversación."""
    try:
        conversacion = Conversacion.objects.get(id=conversacion_id, estado="abierta")
    except Conversacion.DoesNotExist:
        return None
    pendiente = conversacion.datos_presupuesto_pendiente or {}
    return pendiente.get("ultimo_catalogo_consultado")


def _parsear_distribucion_talles(texto, cantidad_total=1, talles_disponibles=None):
    """
    Interpreta respuestas en lenguaje natural donde el cliente especifica o distribuye
    talles (ej: 'Una M y otra L', 'L', 'Las dos en M', '2 M y 1 L', 'la primera en S y la segunda en L',
    'una de cada talle').
    Retorna lista de dicts [{'talle': 'M', 'cantidad': 1}, ...] o None si no se reconoce.
    """
    if not texto:
        return None

    txt = str(texto).strip().lower()
    talles_disp_upper = [t.upper() for t in (talles_disponibles or []) if t != "Único"]
    mapa_numeros = {
        "un": 1, "una": 1, "uno": 1, "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5,
        "seis": 6, "siete": 7, "ocho": 8, "nueve": 9, "diez": 10,
    }

    # Caso A: 'Una de cada talle' / 'uno de cada uno'
    if re.search(r"\b(?:una?|uno)\s+de\s+cada\s+(?:talle|uno)\b", txt):
        if talles_disp_upper:
            items = []
            cant_rest = cantidad_total
            for t in talles_disp_upper:
                if cant_rest <= 0:
                    break
                items.append({"talle": t, "cantidad": 1})
                cant_rest -= 1
            if not items:
                items = [{"talle": talles_disp_upper[0], "cantidad": cantidad_total}]
            return items

    # Caso B: 'Las dos en M' / 'ambas en M' / 'las 2 en M' / 'todas en L'
    m_colectivo = re.search(
        r"\b(?:las\s+dos|ambas|los\s+dos|las\s+\d+|los\s+\d+|todas?|todos?)\s+(?:en\s+|talle\s+)?([a-zA-Z0-9]+)\b",
        txt,
    )
    if m_colectivo:
        talle_cand = m_colectivo.group(1).upper()
        if not talles_disp_upper or talle_cand in talles_disp_upper or talle_cand in ("XS", "S", "M", "L", "XL", "XXL"):
            return [{"talle": talle_cand, "cantidad": cantidad_total}]

    # Caso C: 'La primera en S y la segunda en L'
    m_ordinal = re.search(
        r"primera?\s+(?:en\s+|talle\s+)?([a-zA-Z0-9]+).*?segunda?\s+(?:en\s+|talle\s+)?([a-zA-Z0-9]+)",
        txt,
    )
    if m_ordinal:
        t1, t2 = m_ordinal.group(1).upper(), m_ordinal.group(2).upper()
        return [{"talle": t1, "cantidad": 1}, {"talle": t2, "cantidad": 1}]

    # Caso C-bis: Respuesta corta pura de un solo talle (ej: 'L', 'M', 'talle M', 'en L', '42')
    palabras_no_talle = {
        "y", "e", "en", "talle", "talles", "de", "la", "el", "los", "las",
        "otra", "otro", "por", "favor", "quiero", "para", "campera", "remera",
        "pantalon", "buzo", "si", "ok", "dale", "bueno", "hola",
    }
    m_simple = re.search(r"^[¿?\s]*(?:talles?|en\s+talle|en)?\s*([a-zA-Z0-9]+)[\s.?!]*$", txt)
    if m_simple:
        talle_c = m_simple.group(1).upper()
        if talle_c.lower() not in palabras_no_talle:
            if talles_disp_upper and talle_c in talles_disp_upper:
                return [{"talle": talle_c, "cantidad": cantidad_total}]
            elif talle_c in ("XS", "S", "M", "L", "XL", "XXL", "XXXL") or talle_c.isdigit():
                return [{"talle": talle_c, "cantidad": cantidad_total}]

    # Caso D: 'Una M y otra L' / '1 M y 1 L' / 'dos M y una L' / '2 en S y 1 en L'
    patron_par = re.compile(
        r"(?:(\d+|un|una|uno|dos|tres|cuatro|cinco|otra|otro)\s+)?(?:en\s+|talle\s+)?([a-zA-Z0-9]+)",
        re.IGNORECASE,
    )

    partes = re.split(r"[,;]|\s+(?:y|e|m[aá]s)\s+", txt)
    items_encontrados = []
    for parte in partes:
        p_str = parte.strip()
        if not p_str:
            continue
        m = patron_par.search(p_str)
        if m:
            cant_raw = m.group(1)
            talle_raw = m.group(2).upper()
            if talle_raw.lower() in palabras_no_talle:
                continue
            if talles_disp_upper and talle_raw not in talles_disp_upper:
                if talle_raw not in ("XS", "S", "M", "L", "XL", "XXL", "XXXL") and not talle_raw.isdigit():
                    continue

            cant = 1
            if cant_raw:
                c_low = cant_raw.lower()
                if c_low.isdigit():
                    cant = int(c_low)
                elif c_low in ("otra", "otro"):
                    cant = 1
                else:
                    cant = mapa_numeros.get(c_low, 1)
            items_encontrados.append({"talle": talle_raw, "cantidad": cant})

    if items_encontrados:
        return items_encontrados

    return None


def resolver_respuesta_a_solicitud_pendiente(conversacion_id, mensaje):
    """
    Comprueba si existe una solicitud de talle pendiente (por ejemplo, tras haber
    preguntado '¿Qué talle necesitás?') y si el mensaje del cliente es la respuesta.
    Si se reconocen los talles, prepara o modifica la propuesta según corresponda.
    Retorna dict con resultado o None si no corresponde.
    """
    solicitud = obtener_solicitud_pendiente_talle(conversacion_id)
    if not solicitud:
        return None

    msg_norm = str(mensaje or "").strip()
    if not msg_norm:
        return None

    # Si el cliente cancela explícitamente
    if re.search(r"\b(?:no|cancelar|mejor\s+no|dej[aá]|olvidate)\b", msg_norm.lower()) and len(msg_norm.split()) <= 4:
        limpiar_solicitud_pendiente_talle(conversacion_id)
        return {
            "exito": True,
            "cancelado": True,
            "mensaje": "Entendido, dejamos sin efecto esa solicitud. ¿En qué más puedo ayudarte?",
        }

    prenda_id = solicitud.get("prenda_id")
    nombre_prenda = solicitud.get("nombre")
    cantidad_total = solicitud.get("cantidad", 1)
    accion = solicitud.get("accion", "preparar")
    talles_disp = solicitud.get("talles_disponibles", [])

    prenda = Prenda.objects.filter(id=prenda_id).first()
    if not prenda:
        limpiar_solicitud_pendiente_talle(conversacion_id)
        return None

    distribucion = _parsear_distribucion_talles(msg_norm, cantidad_total=cantidad_total, talles_disponibles=talles_disp)
    if not distribucion and talles_disp:
        for t_d in talles_disp:
            if re.search(rf"\b{re.escape(str(t_d).lower())}\b", msg_norm.lower()):
                distribucion = [{"talle": str(t_d), "cantidad": cantidad_total}]
                break
    if not distribucion:
        # No fue una respuesta de talle. Puede ser una consulta nueva.
        return None

    # Validar que los talles existan y tengan stock
    items_nuevos = []
    for item_d in distribucion:
        t_req = item_d["talle"]
        c_req = item_d["cantidad"]
        var = prenda.variantes.filter(talle__iexact=t_req, disponible=True).first()
        if not var:
            talles_disponibles_str = f" Talles disponibles con stock: {', '.join(talles_disp)}." if talles_disp else ""
            return {
                "exito": False,
                "error": f"El talle '{t_req}' no está disponible para '{nombre_prenda}'.",
                "mensaje": f"El talle '{t_req}' no está disponible para '{nombre_prenda}'.{talles_disponibles_str} ¿Cuál preferís?",
            }
        if c_req > var.stock:
            return {
                "exito": False,
                "error": f"Stock insuficiente para '{nombre_prenda}' en talle {t_req}. Stock actual: {var.stock}.",
                "mensaje": f"No disponemos de stock suficiente para '{nombre_prenda}' en talle {t_req} (solicitaste {c_req}, stock disponible: {var.stock}). Por favor indicame si deseás ajustar la cantidad.",
            }
        items_nuevos.append({
            "prenda_id": prenda.id,
            "variante_id": var.id,
            "talle": var.talle,
            "cantidad": c_req,
        })

    # Ejecutar la acción correspondiente
    limpiar_solicitud_pendiente_talle(conversacion_id)

    if accion == "seleccionar_talle_para_presupuesto":
        sel_act = obtener_seleccion_informativa(conversacion_id)
        items_sel = list((sel_act or {}).get("items") or [])
        nuevos_items_sel = []
        reemplazado = False
        for it_s in items_sel:
            if not reemplazado and it_s.get("prenda_id") == prenda_id and not it_s.get("talle"):
                for it_n in items_nuevos:
                    nuevos_items_sel.append(it_n)
                reemplazado = True
            else:
                nuevos_items_sel.append(it_s)
        if not reemplazado:
            nuevos_items_sel.extend(items_nuevos)
        guardar_seleccion_informativa(conversacion_id, nuevos_items_sel)

        # Verificar si queda otro producto en la selección sin talle obligatorio
        for it_pend in nuevos_items_sel:
            if not it_pend.get("talle"):
                p_sig = Prenda.objects.filter(id=it_pend.get("prenda_id"), disponible=True).first()
                if p_sig:
                    talles_sig = [
                        v.talle for v in p_sig.variantes.filter(disponible=True, stock__gt=0).order_by("id")
                        if v.talle != "Único"
                    ]
                    if talles_sig:
                        guardar_solicitud_pendiente_talle(
                            conversacion_id,
                            prenda_id=p_sig.id,
                            cantidad=it_pend.get("cantidad", 1),
                            accion="seleccionar_talle_para_presupuesto",
                            talles_disponibles=talles_sig,
                        )
                        t_sel_str = ", ".join(f"{x['cantidad']} x talle {x['talle']}" for x in items_nuevos)
                        return {
                            "exito": True,
                            "mensaje": (
                                f"Perfecto, registré '{prenda.nombre}' ({t_sel_str}).\n"
                                f"Ahora indicame qué talle necesitás para '{p_sig.nombre}'. "
                                f"Talles disponibles: {', '.join(talles_sig)}."
                            ),
                        }

        res_prep = guardar_presupuesto_pendiente(conversacion_id, nuevos_items_sel)
        lineas_p = ["¡Perfecto! Preparé tu propuesta de presupuesto con todos los productos seleccionados:\n"]
        for it in res_prep.get("productos", []):
            t_lbl = f" (Talle {it['talle']})" if it.get("talle") and it["talle"] != "Único" else ""
            lineas_p.append(f"- {it['cantidad']} x {it['nombre']}{t_lbl}: {_formatear_precio_ar(it['subtotal'])}")
        lineas_p.append(f"\n**Total: {_formatear_precio_ar(res_prep['total'])}**")
        lineas_p.append("\nSi estás de acuerdo, indicame tu nombre, apellido y correo electrónico o respondé **CONFIRMAR PRESUPUESTO** para registrarlo.")
        return {"exito": True, "mensaje": "\n".join(lineas_p)}

    if accion == "preparar":
        try:
            res_prep = guardar_presupuesto_pendiente(conversacion_id, items=items_nuevos)
            lineas = [f"¡Listo! Preparé tu propuesta formal de presupuesto para {nombre_prenda}:\n"]
            for p in res_prep["productos"]:
                t_lbl = f" (Talle {p['talle']})" if p.get("talle") and p["talle"] != "Único" else ""
                lineas.append(
                    f"- {p['cantidad']} x {p['nombre']}{t_lbl}: {_formatear_precio_ar(p['subtotal'])} "
                    f"(Precio unitario: {_formatear_precio_ar(p['precio'])})"
                )
            lineas.append(f"\n**Total: {_formatear_precio_ar(res_prep['total'])}**\n")
            lineas.append("Para avanzar con la confirmación de tu presupuesto, por favor indicame tu nombre completo y correo electrónico.")
            return {
                "exito": True,
                "resultado": res_prep,
                "mensaje": "\n".join(lineas).strip(),
            }
        except ValidationError as err:
            return {"exito": False, "error": str(err), "mensaje": str(err)}

    elif accion in ("agregar", "modificar"):
        try:
            res_mod = modificar_presupuesto_pendiente(conversacion_id, items=items_nuevos)
            lineas = ["Actualicé tu propuesta de presupuesto con la prenda agregada:\n"]
            for p in res_mod["productos"]:
                t_lbl = f" (Talle {p['talle']})" if p.get("talle") and p["talle"] != "Único" else ""
                lineas.append(
                    f"- {p['cantidad']} x {p['nombre']}{t_lbl}: {_formatear_precio_ar(p['subtotal'])} "
                    f"(Precio unitario: {_formatear_precio_ar(p['precio'])})"
                )
            lineas.append(f"\n**Total actualizado: {_formatear_precio_ar(res_mod['total'])}**\n")
            conv_act = Conversacion.objects.filter(id=conversacion_id).first()
            estado_act = (conv_act.datos_presupuesto_pendiente or {}).get("estado") if conv_act else ""
            if estado_act == "esperando_confirmacion":
                lineas.append("Tu propuesta está lista para ser confirmada escribiendo exactamente: CONFIRMAR PRESUPUESTO.")
            else:
                lineas.append("Para avanzar con la confirmación de tu presupuesto, por favor indicame tu nombre completo y correo electrónico.")
            return {
                "exito": True,
                "resultado": res_mod,
                "mensaje": "\n".join(lineas).strip(),
            }
        except ValidationError as err:
            return {"exito": False, "error": str(err), "mensaje": str(err)}

    return None


def guardar_presupuesto_pendiente(
    conversacion_id,
    items,
    observaciones="",
):
    """
    Guarda los productos de un presupuesto pendiente con soporte para variantes y talles.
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

    try:
        items_finales, resumen, total, prendas_db, variantes_map = _normalizar_y_validar_items_presupuesto(items)
    except ValidationError as val_err:
        msg_err = str(val_err)
        if "indicá qué talle necesitás" in msg_err.lower() or "talles disponibles:" in msg_err.lower():
            if items and isinstance(items, list) and isinstance(items[0], dict):
                p_id = items[0].get("prenda_id") or items[0].get("id")
                cant = items[0].get("cantidad", 1)
                if p_id:
                    guardar_solicitud_pendiente_talle(conversacion_id, prenda_id=p_id, cantidad=cant, accion="preparar")
        raise

    nuevo_pendiente = {
        "items": items_finales,
        "observaciones": str(observaciones or "").strip(),
        "estado": "esperando_datos_cliente",
        "productos": resumen,
        "total": float(total),
    }
    if "ultimo_catalogo_consultado" in pendiente_actual:
        nuevo_pendiente["ultimo_catalogo_consultado"] = pendiente_actual["ultimo_catalogo_consultado"]

    conversacion.datos_presupuesto_pendiente = nuevo_pendiente

    conversacion.save(
        update_fields=["datos_presupuesto_pendiente"]
    )

    return {
        "guardado": True,
        "productos": resumen,
        "total": str(total),
    }


def consultar_propuesta_actual(conversacion_id):
    """
    Consulta y devuelve los datos estructurados de la propuesta de presupuesto
    pendiente en la conversación activa, mostrando los talles seleccionados.
    No exige verificación de correo.
    No crea ni confirma presupuestos.
    No modifica stock.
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
    items = pendiente.get("items", [])
    estado = pendiente.get("estado")

    if not items or estado not in ("esperando_datos_cliente", "esperando_confirmacion"):
        return {
            "existe_propuesta": False,
            "estado": "sin_propuesta",
            "productos": [],
            "total": "0.00",
            "mensaje": (
                "No tenés ninguna propuesta de presupuesto pendiente "
                "en esta conversación. Si querés, podés pedirme que te arme una con las prendas que elijas."
            ),
        }

    resumen = []
    total = Decimal("0.00")

    for item in items:
        prenda_id = item.get("prenda_id")
        cantidad = item.get("cantidad", 0)
        talle = item.get("talle", "")
        prenda = Prenda.objects.filter(id=prenda_id).first()
        if prenda:
            subtotal = prenda.precio * cantidad
            total += subtotal
            resumen.append({
                "prenda_id": prenda.id,
                "variante_id": item.get("variante_id"),
                "talle": talle,
                "nombre": prenda.nombre,
                "cantidad": cantidad,
                "precio": str(prenda.precio),
                "precio_unitario": str(prenda.precio),
                "subtotal": str(subtotal),
            })
        else:
            resumen.append({
                "prenda_id": prenda_id,
                "variante_id": None,
                "talle": talle,
                "nombre": "Prenda no encontrada",
                "cantidad": cantidad,
                "precio": "0.00",
                "precio_unitario": "0.00",
                "subtotal": "0.00",
            })

    detalles_texto = "\n".join([
        f"- {p['nombre']}{' (Talle ' + p['talle'] + ')' if p.get('talle') and p['talle'] != 'Único' else ''} x {p['cantidad']} (Precio unitario: ${p['precio']} | Subtotal: ${p['subtotal']})"
        for p in resumen
    ])

    msg_estado = (
        "lista para ser confirmada escribiendo exactamente: CONFIRMAR PRESUPUESTO"
        if estado == "esperando_confirmacion"
        else "esperando tus datos de contacto (nombre y correo electrónico) para poder confirmarse"
    )

    mensaje_respuesta = (
        f"Tu propuesta de presupuesto actual incluye:\n\n"
        f"{detalles_texto}\n\n"
        f"**Total: ${total}**\n\n"
        f"Estado: {msg_estado}."
    )

    return {
        "existe_propuesta": True,
        "estado": estado,
        "productos": resumen,
        "total": str(total),
        "nombre_cliente": conversacion.nombre_cliente,
        "email_cliente": conversacion.email_cliente,
        "mensaje": mensaje_respuesta,
    }

@transaction.atomic
def modificar_presupuesto_pendiente(
    conversacion_id,
    items,
    observaciones=None,
):
    """
    Modifica una propuesta pendiente admitiendo cambios de cantidad, adición,
    eliminación y cambio de talle o variante.
    """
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
            "No tenés ninguna propuesta pendiente para modificar en esta conversación. "
            "Si querés, podés pedirme que te prepare una."
        )

    presupuesto_original_id = pendiente.get("presupuesto_original_id")
    items_anteriores = pendiente.get("items", [])

    if isinstance(items, dict):
        items = [items]

    if not isinstance(items, list) or not items:
        raise ValidationError(
            "El presupuesto debe incluir al menos una prenda."
        )

    # Copia mutable de los items existentes
    lista_items = [dict(it) for it in items_anteriores]

    for item in items:
        if not isinstance(item, dict):
            raise ValidationError("Los productos indicados no son válidos.")

        p_id = item.get("prenda_id") if item.get("prenda_id") is not None else item.get("id")
        cant = item.get("cantidad")
        talle_mod = str(item.get("talle") or "").strip()
        nuevo_talle = str(item.get("nuevo_talle") or "").strip()
        nuevo_color = str(item.get("nuevo_color") or item.get("color") or "").strip()
        accion = item.get("accion", "").strip().lower()

        if isinstance(p_id, str) and p_id.strip().isdigit():
            p_id = int(p_id.strip())
        if isinstance(cant, str) and cant.strip().isdigit():
            cant = int(cant.strip())

        # Si no se pasó prenda_id pero se pasó nombre
        if (p_id is None or p_id <= 0) and item.get("nombre"):
            nombre_busqueda = str(item["nombre"]).strip().lower()
            for it_ant in lista_items:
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
        if (p_id is None or p_id <= 0) and len(items) == 1 and len(lista_items) == 1:
            p_id = lista_items[0].get("prenda_id")

        if p_id is None or p_id <= 0:
            raise ValidationError("La prenda especificada no existe en el catálogo.")

        prenda_obj = Prenda.objects.filter(id=p_id, disponible=True).first()
        if not prenda_obj:
            raise ValidationError("La prenda especificada no existe en el catálogo o no está disponible.")

        # Buscar el item objetivo dentro de lista_items
        target_item = None
        for it in lista_items:
            if it.get("prenda_id") == p_id:
                if talle_mod and it.get("talle") and it.get("talle").upper() == talle_mod.upper():
                    target_item = it
                    break
                elif not talle_mod and target_item is None:
                    target_item = it

        # Caso 0: Cambio de color (con o sin cambio de talle)
        if nuevo_color and accion != "quitar":
            talle_buscar = nuevo_talle or (target_item.get("talle") if target_item else talle_mod)
            qs_var_col = prenda_obj.variantes.filter(color__icontains=nuevo_color, disponible=True, stock__gt=0)
            if talle_buscar and talle_buscar.lower() not in ("único", "unico"):
                var_col = qs_var_col.filter(talle__iexact=talle_buscar).first()
            else:
                var_col = qs_var_col.first()

            if not var_col:
                colores_disp = list(dict.fromkeys(
                    v.color for v in prenda_obj.variantes.filter(disponible=True, stock__gt=0) if v.color
                ))
                colores_str = f" Colores disponibles: {', '.join(colores_disp)}." if colores_disp else " No hay otros colores disponibles."
                raise ValidationError(
                    f"El color '{nuevo_color}' no está disponible para '{prenda_obj.nombre}'"
                    f"{f' en talle {talle_buscar}' if talle_buscar else ''}.{colores_str}"
                )

            if target_item:
                target_item["variante_id"] = var_col.id
                target_item["talle"] = var_col.talle
                if cant is not None and cant > 0:
                    target_item["cantidad"] = cant
            else:
                lista_items.append({
                    "prenda_id": p_id,
                    "variante_id": var_col.id,
                    "talle": var_col.talle,
                    "cantidad": cant if (cant and cant > 0) else 1,
                })

        # Caso 1: Cambio de talle
        elif nuevo_talle or (talle_mod and target_item and target_item.get("talle", "").upper() != talle_mod.upper() and accion != "quitar"):
            talle_destino = nuevo_talle or talle_mod
            var_destino = None
            if target_item and target_item.get("variante_id"):
                var_actual = prenda_obj.variantes.filter(id=target_item["variante_id"]).first()
                if var_actual and var_actual.color:
                    var_destino = prenda_obj.variantes.filter(
                        talle__iexact=talle_destino,
                        color__iexact=var_actual.color,
                        disponible=True,
                        stock__gt=0,
                    ).first()
            if not var_destino:
                var_destino = prenda_obj.variantes.filter(talle__iexact=talle_destino, disponible=True).first()
            if not var_destino:
                talles_disp = [v.talle for v in prenda_obj.variantes.filter(disponible=True, stock__gt=0)]
                talles_str = f" Talles disponibles: {', '.join(talles_disp)}." if talles_disp else ""
                raise ValidationError(f"El talle '{talle_destino}' no existe o no está disponible para '{prenda_obj.nombre}'.{talles_str}")

            if target_item:
                target_item["variante_id"] = var_destino.id
                target_item["talle"] = var_destino.talle
                if cant is not None and cant > 0:
                    target_item["cantidad"] = cant
            else:
                lista_items.append({
                    "prenda_id": p_id,
                    "variante_id": var_destino.id,
                    "talle": var_destino.talle,
                    "cantidad": cant if (cant and cant > 0) else 1,
                })

        # Caso 2: Quitar / Eliminar
        elif cant == 0 or accion == "quitar":
            if target_item and target_item in lista_items:
                lista_items.remove(target_item)
            elif not talle_mod:
                # Quitar todos los de esa prenda si no había talle específico
                lista_items = [it for it in lista_items if it.get("prenda_id") != p_id]

        # Caso 3: Modificar cantidad o agregar
        elif cant is not None and cant > 0:
            if target_item:
                target_item["cantidad"] = cant
            else:
                # Agregar nueva variante o prenda
                variante_id = item.get("variante_id")
                lista_items.append({
                    "prenda_id": p_id,
                    "variante_id": variante_id,
                    "talle": talle_mod,
                    "cantidad": cant,
                })
        else:
            raise ValidationError("La cantidad debe ser mayor que cero o indicar cero para quitar la prenda.")

    if not lista_items:
        raise ValidationError("El presupuesto debe incluir al menos una prenda.")

    # Permite la modificación interna sin habilitar
    # el reemplazo accidental desde otras operaciones.
    pendiente["estado"] = "modificando"
    conversacion.datos_presupuesto_pendiente = pendiente
    conversacion.save(
        update_fields=["datos_presupuesto_pendiente"]
    )

    resultado = guardar_presupuesto_pendiente(
        conversacion_id=conversacion.id,
        items=lista_items,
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


def interpretar_y_aplicar_modificacion(conversacion_id, mensaje):
    """
    Interpreta solicitudes en lenguaje natural para modificar la propuesta pendiente
    o la selección informativa activa (ej: 'sacar 1 Remera Aeris', 'quitar una unidad',
    'dejar 2', 'cambiar cantidad a 1') y aplica la modificación de forma determinista y persistente.
    Conserva siempre todos los productos no mencionados.
    Retorna dict con resultado o None si no se puede determinar la modificación.
    """
    try:
        conversacion = Conversacion.objects.get(id=conversacion_id, estado="abierta")
    except Conversacion.DoesNotExist:
        return None

    pendiente = conversacion.datos_presupuesto_pendiente or {}
    items_pendientes = pendiente.get("items", [])
    estado = pendiente.get("estado")
    tiene_propuesta = (
        estado in ("esperando_datos_cliente", "esperando_confirmacion")
        and bool(items_pendientes)
    )

    sel_inf = obtener_seleccion_informativa(conversacion_id)
    tiene_seleccion = bool(sel_inf and sel_inf.get("items"))

    if not tiene_propuesta and not tiene_seleccion:
        return {
            "exito": False,
            "sin_propuesta": True,
            "mensaje": (
                "Actualmente no tenés ninguna propuesta ni selección de productos guardada en esta conversación para modificar. "
                "Por favor, indicame qué prendas y cantidades necesitás para que podamos consultar el catálogo y preparar tu presupuesto."
            ),
        }

    items_base = items_pendientes if tiene_propuesta else sel_inf["items"]
    msg_norm = mensaje.lower().strip()
    mapa_numeros = {
        "un": 1, "una": 1, "uno": 1, "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5,
        "seis": 6, "siete": 7, "ocho": 8, "nueve": 9, "diez": 10,
    }

    # 1. Identificar qué prenda y talle de items_base se mencionan en el mensaje
    prendas_coincidentes = []
    for it in items_base:
        p_id = it.get("prenda_id")
        p = Prenda.objects.filter(id=p_id).first()
        if not p:
            continue
        p_nom_lower = p.nombre.lower()
        palabras_clave = [
            w for w in re.split(r"[\s/®\-_]+", p_nom_lower)
            if len(w) >= 3 and w not in ("para", "hombre", "mujer", "manga", "corta", "larga", "con", "del", "por")
        ]
        if p_nom_lower in msg_norm or any(w in msg_norm for w in palabras_clave):
            prendas_coincidentes.append((p, it))

    if len(prendas_coincidentes) > 1:
        exactas = [(p, it) for p, it in prendas_coincidentes if p.nombre.lower() in msg_norm]
        if len(exactas) == 1:
            prendas_coincidentes = exactas

    # También identificar mención de prenda fuera de items_base (ej: para agregar nueva prenda)
    prenda_nueva_catalogo = None
    ids_items_base = {it.get("prenda_id") for it in items_base}
    for p_cand in Prenda.objects.filter(disponible=True):
        if p_cand.id not in ids_items_base and p_cand.nombre.lower() in msg_norm:
            prenda_nueva_catalogo = p_cand
            break
    if not prenda_nueva_catalogo and not prendas_coincidentes:
        for p_cand in Prenda.objects.filter(disponible=True):
            p_nom_l = p_cand.nombre.lower()
            pal_cand = [
                w for w in re.split(r"[\s/®\-_]+", p_nom_l)
                if len(w) >= 3 and w not in ("para", "hombre", "mujer", "manga", "corta", "larga", "con", "del", "por")
            ]
            if p_nom_l in msg_norm or any(re.search(rf"\b{re.escape(w)}\b", msg_norm) for w in pal_cand):
                prenda_nueva_catalogo = p_cand
                break

    # Extraer posible talle mencionado en el mensaje (evitar confundir M/L = manga larga)
    msg_sin_ml = re.sub(r"\bm/l\b", " ", msg_norm)
    m_talle_explicit = re.search(r"\b(?:talles?|en\s+talle)\s+([a-zA-Z0-9]+)\b", msg_sin_ml)
    talle_en_msg = m_talle_explicit.group(1).upper() if m_talle_explicit else None
    if not talle_en_msg:
        m_talle_corto = re.search(r"\b(xxxl|xxl|xl|xs|[sml])\b", msg_sin_ml)
        if m_talle_corto:
            talle_en_msg = m_talle_corto.group(1).upper()

    prenda_match = None
    item_match = None
    items_misma_prenda = []

    if prendas_coincidentes:
        prenda_match = prendas_coincidentes[0][0]
        items_misma_prenda = [it for p_c, it in prendas_coincidentes if p_c.id == prenda_match.id]
        if talle_en_msg:
            for it_c in items_misma_prenda:
                if (it_c.get("talle") or "").upper() == talle_en_msg:
                    item_match = it_c
                    break
        if not item_match:
            item_match = items_misma_prenda[0]
    elif len({it.get("prenda_id") for it in items_base}) == 1:
        # Solo hay un modelo de prenda en la propuesta
        items_misma_prenda = list(items_base)
        if talle_en_msg:
            for it_c in items_misma_prenda:
                if (it_c.get("talle") or "").upper() == talle_en_msg:
                    item_match = it_c
                    break
        if not item_match:
            item_match = items_misma_prenda[0]
        prenda_match = Prenda.objects.filter(id=item_match.get("prenda_id")).first()

    nueva_cantidad = None
    nuevo_talle = None
    nuevo_color = None
    target_prenda_id = prenda_match.id if prenda_match else None
    items_modificacion_multiples = None

    # Caso 0a: Combinación "sacá el talle S y dejá solamente el L"
    m_saca_y_deja = re.search(
        r"(?:sac[aá]|quit[aá]|elimin[aá])\s+(?:el\s+)?(?:talle\s+)?([a-zA-Z0-9]+).*?(?:dej[aá]|dejar)\s+(?:solo|solamente)?\s*(?:el\s+)?(?:talle\s+)?([a-zA-Z0-9]+)",
        msg_norm,
    )
    if m_saca_y_deja and target_prenda_id:
        t_quitar = m_saca_y_deja.group(1).upper()
        t_dejar = m_saca_y_deja.group(2).upper()
        mods_comb = []
        for it_c in items_misma_prenda:
            t_c = (it_c.get("talle") or "").upper()
            if t_c == t_quitar or (t_c and t_c != t_dejar):
                mods_comb.append({"prenda_id": target_prenda_id, "talle": it_c.get("talle"), "cantidad": 0, "accion": "quitar"})
        if mods_comb:
            items_modificacion_multiples = mods_comb

    # Caso 0b: Reemplazo distribuido ("dejá una en M y otra en L")
    if not items_modificacion_multiples and target_prenda_id and re.search(r"\b(?:dej[aá]|dejar|pon[eé]|poner)\b", msg_norm):
        dist = _parsear_distribucion_talles(
            re.sub(r"^.*?\b(?:dej[aá]|dejar|pon[eé]|poner)\b", "", msg_norm),
            cantidad_total=sum(it.get("cantidad", 1) for it in items_misma_prenda) or 1,
            talles_disponibles=[v.talle for v in prenda_match.variantes.filter(disponible=True, stock__gt=0)] if prenda_match else None,
        )
        if dist and len(dist) >= 2:
            mods_dist = [
                {"prenda_id": target_prenda_id, "talle": it_c.get("talle"), "cantidad": 0, "accion": "quitar"}
                for it_c in items_misma_prenda
            ]
            for d_it in dist:
                mods_dist.append({"prenda_id": target_prenda_id, "talle": d_it["talle"], "nuevo_talle": d_it["talle"], "cantidad": d_it["cantidad"]})
            items_modificacion_multiples = mods_dist

    # Caso 0c: Cambio de color ("cambiá el color a azul")
    if not items_modificacion_multiples:
        m_color = re.search(r"\b(?:cambi[aá](?:r|me)?|pasar|pasame)\s+(?:el\s+)?color\s+(?:a\s+)?([a-zA-ZáéíóúñÁÉÍÓÚÑ]+)\b", msg_norm)
        if m_color:
            nuevo_color = m_color.group(1).strip()
            if item_match and not (prenda_nueva_catalogo and prenda_nueva_catalogo.id != item_match.get("prenda_id")):
                nueva_cantidad = item_match.get("cantidad", 1)

    # Caso 0d: Cambio parcial de talle (requiere cantidad explícita 'una'/'1' o sintaxis 'M por L')
    if not items_modificacion_multiples and nuevo_color is None:
        m_por = re.search(
            r"cambi[aá](?:r|me)?\s+(?:(\d+|un|una|uno|dos|tres)\s+)?(?:[a-záéíóúñ]+\s+)?(?:en\s+|talle\s+)?(xxxl|xxl|xl|xs|[sml]|[0-9]{2})\s+por\s+(?:una|otra|1|\d+)?\s*(?:en\s+|talle\s+)?(xxxl|xxl|xl|xs|[sml]|[0-9]{2})\b",
            msg_norm,
        )
        m_uno_de = re.search(
            r"cambi[aá](?:r|me)?\s+(\d+|un|una|uno|dos|tres)\s+(?:de\s+las\s+\w+\s+|de\s+los\s+\w+\s+)?(?:[a-záéíóúñ]+\s+)?(?:a|al)\s+talle\s+([a-zA-Z0-9]+)\b",
            msg_norm,
        )
        if m_por and item_match:
            cant_str, t_orig_raw, t_dest_raw = m_por.groups()
            cant_cambiar = int(cant_str) if (cant_str and cant_str.isdigit()) else mapa_numeros.get(cant_str, 1) if cant_str else 1
            t_orig = t_orig_raw.upper()
            t_dest = t_dest_raw.upper()
            # Buscar el item que coincide con t_orig
            it_orig = next((it_c for it_c in items_misma_prenda if (it_c.get("talle") or "").upper() == t_orig), item_match)
            if it_orig.get("cantidad", 1) > cant_cambiar:
                items_modificacion_multiples = [
                    {"prenda_id": target_prenda_id, "talle": it_orig.get("talle"), "cantidad": it_orig["cantidad"] - cant_cambiar},
                    {"prenda_id": target_prenda_id, "talle": t_dest, "nuevo_talle": t_dest, "cantidad": cant_cambiar},
                ]
            else:
                item_match = it_orig
                nuevo_talle = t_dest
                nueva_cantidad = it_orig.get("cantidad", 1)
        elif m_uno_de and item_match:
            cant_str, t_dest_raw = m_uno_de.groups()
            cant_cambiar = int(cant_str) if cant_str.isdigit() else mapa_numeros.get(cant_str, 1)
            t_dest = t_dest_raw.upper()
            if item_match.get("cantidad", 1) > cant_cambiar:
                items_modificacion_multiples = [
                    {"prenda_id": target_prenda_id, "talle": item_match.get("talle"), "cantidad": item_match["cantidad"] - cant_cambiar},
                    {"prenda_id": target_prenda_id, "talle": t_dest, "nuevo_talle": t_dest, "cantidad": cant_cambiar},
                ]
            else:
                nuevo_talle = t_dest
                nueva_cantidad = item_match.get("cantidad", 1)

    # Caso 0e: Cambio de talle completo de toda la prenda ("cambiá las camperas a talle L", "cambiá el talle a L")
    if not items_modificacion_multiples and nuevo_talle is None and nuevo_color is None:
        m_cambiar_talle = (
            re.search(r"\b(?:cambiar|cambiame|cambiá|cambia|pasar|pasame|pasá|pasa)\s+(?:el\s+)?talle\s+(?:a\s+)?([a-zA-Z0-9]+)\b", msg_norm)
            or re.search(r"\b(?:cambiar|cambiame|cambiá|cambia|pasar|pasame|pasá|pasa)\s+.*?a\s+talle\s+([a-zA-Z0-9]+)\b", msg_norm)
            or re.search(r"\b(?:en|a)\s+talle\s+([a-zA-Z0-9]+)\b", msg_norm)
        )
        # No confundir "agregá dos remeras en talle S" o "aumentá a tres las remeras talle L" con cambio de talle
        if m_cambiar_talle and not re.search(r"\b(?:agregar|agregame|agregá|agrega|sumar|sumame|sumá|suma|aumentar|aumentame|aumentá|aumenta|subir|subime|subí|sacar|sacame|sacá|quitar|quitame|quitá)\b", msg_norm):
            t_dest = m_cambiar_talle.group(1).upper()
            if len(items_misma_prenda) > 1 and target_prenda_id:
                total_cant_prenda = sum(it_c.get("cantidad", 1) for it_c in items_misma_prenda)
                mods_all = [
                    {"prenda_id": target_prenda_id, "talle": it_c.get("talle"), "cantidad": 0, "accion": "quitar"}
                    for it_c in items_misma_prenda
                ]
                mods_all.append({"prenda_id": target_prenda_id, "talle": t_dest, "nuevo_talle": t_dest, "cantidad": total_cant_prenda})
                items_modificacion_multiples = mods_all
            else:
                nuevo_talle = t_dest
                if item_match and not (prenda_nueva_catalogo and prenda_nueva_catalogo.id != item_match.get("prenda_id")):
                    nueva_cantidad = item_match.get("cantidad", 1)

    # Caso 1: Sacar / Quitar / Eliminar / Restar
    if not items_modificacion_multiples and nuevo_talle is None and nuevo_color is None:
        m_sacar = re.search(
            r"\b(?:sacar|sacame|sacá|saca|quitar|quitame|quitá|quita|restar|restame|restá|resta|eliminar|eliminame|elimina|borrar)\s+(?:(\d+|un|una|uno)\s+)?",
            msg_norm,
        )
        if m_sacar and item_match:
            num_str = m_sacar.group(1)
            cant_delta = int(num_str) if (num_str and num_str.isdigit()) else mapa_numeros.get(num_str, 1) if num_str else None
            if cant_delta is None or "todo" in msg_norm or "toda" in msg_norm:
                nueva_cantidad = 0
            else:
                nueva_cantidad = max(0, item_match.get("cantidad", 1) - cant_delta)

    # Caso 2: Dejar / Poner / Aumentar / Subir / Reducir a X (ej: "dejá solamente 1 unidad", "aumentá a tres las remeras talle L")
    if not items_modificacion_multiples and nueva_cantidad is None and nuevo_talle is None and nuevo_color is None and item_match:
        m_fijar = re.search(
            r"\b(?:dejar|dejame|dejá|deja|poner|poné|pone|solo|solamente|aumentar|aumentame|aumentá|aumenta|subir|subime|subí|subi|reducir|reducime|reducí|reduce|cambiar\s+(?:la\s+cantidad\s+)?a|cambiá\s+(?:la\s+cantidad\s+)?a|pasar\s+a)\s+(?:a\s+)?(\d+|un|una|uno|dos|tres|cuatro|cinco|seis|siete|ocho|nueve|diez)\b",
            msg_norm,
        )
        if m_fijar:
            num_str = m_fijar.group(1)
            nueva_cantidad = int(num_str) if num_str.isdigit() else mapa_numeros.get(num_str, 1)

    # Caso 3: Agregar / Sumar (ej: "agregá 1 remera aeris", "agregá dos remeras talle S", "agregá una")
    if not items_modificacion_multiples and nueva_cantidad is None and nuevo_talle is None and nuevo_color is None:
        m_sumar = re.search(
            r"\b(?:agregar|agregame|agregá|agrega|añadir|añadime|añadí|añade|sumar|sumame|sumá|suma)\s+(\d+|un|una|uno|dos|tres|cuatro|cinco|seis|siete|ocho|nueve|diez)?\b",
            msg_norm,
        )
        if m_sumar:
            num_str = m_sumar.group(1)
            cant_delta = int(num_str) if (num_str and num_str.isdigit()) else mapa_numeros.get(num_str, 1)
            # Si no se nombró explícitamente ninguna prenda de la propuesta, revisar si viene de una consulta reciente de catálogo
            ult_cat_sumar = obtener_ultimo_catalogo_consultado(conversacion_id) if not prendas_coincidentes and not prenda_nueva_catalogo else None
            ids_en_propuesta = {it.get("prenda_id") for it in items_base}
            if ult_cat_sumar and ult_cat_sumar.get("productos") and any(p["prenda_id"] not in ids_en_propuesta for p in ult_cat_sumar["productos"]):
                item_match = None
                target_prenda_id = None

            if item_match and not (prenda_nueva_catalogo and prenda_nueva_catalogo.id != item_match.get("prenda_id")):
                if talle_en_msg and (item_match.get("talle") or "").upper() != talle_en_msg:
                    # El cliente pide agregar un talle distinto del mismo producto -> crear línea nueva sin tocar el existente
                    items_modificacion_multiples = [
                        {"prenda_id": target_prenda_id, "talle": talle_en_msg, "nuevo_talle": talle_en_msg, "cantidad": cant_delta}
                    ]
                else:
                    nueva_cantidad = item_match.get("cantidad", 1) + cant_delta
            elif prenda_nueva_catalogo:
                target_prenda_id = prenda_nueva_catalogo.id
                talles_cand = [v.talle for v in prenda_nueva_catalogo.variantes.filter(disponible=True, stock__gt=0)]
                if talle_en_msg:
                    items_modificacion_multiples = [
                        {"prenda_id": target_prenda_id, "talle": talle_en_msg, "nuevo_talle": talle_en_msg, "cantidad": cant_delta}
                    ]
                elif len(talles_cand) == 1 and talles_cand[0] == "Único":
                    nueva_cantidad = cant_delta
                elif talles_cand and not (sel_inf and not (conversacion.datos_presupuesto_pendiente or {}).get("items")):
                    guardar_solicitud_pendiente_talle(
                        conversacion_id,
                        prenda_id=target_prenda_id,
                        cantidad=cant_delta,
                        accion="agregar",
                        talles_disponibles=talles_cand,
                    )
                    return {
                        "exito": True,
                        "mensaje": (
                            f"Con gusto agrego '{prenda_nueva_catalogo.nombre}' a tu propuesta. "
                            f"¿Qué talle necesitás? Talles disponibles: {', '.join(talles_cand)}."
                        ),
                    }
                else:
                    nueva_cantidad = cant_delta
            else:
                # Si no se nombró producto en el mensaje, buscar en el último catálogo consultado
                ult_cat = obtener_ultimo_catalogo_consultado(conversacion_id)
                if ult_cat and ult_cat.get("productos"):
                    prods_cat = ult_cat["productos"]
                    if len(prods_cat) == 1:
                        p_id_cand = prods_cat[0]["prenda_id"]
                        p_obj_cand = Prenda.objects.filter(id=p_id_cand, disponible=True).first()
                        if p_obj_cand:
                            talles_cand = [v.talle for v in p_obj_cand.variantes.filter(disponible=True, stock__gt=0)]
                            if talle_en_msg:
                                items_modificacion_multiples = [
                                    {"prenda_id": p_obj_cand.id, "talle": talle_en_msg, "nuevo_talle": talle_en_msg, "cantidad": cant_delta or 1}
                                ]
                            elif len(talles_cand) == 1 and talles_cand[0] == "Único":
                                target_prenda_id = p_obj_cand.id
                                nueva_cantidad = cant_delta or 1
                            elif talles_cand and not (sel_inf and not (conversacion.datos_presupuesto_pendiente or {}).get("items")):
                                guardar_solicitud_pendiente_talle(
                                    conversacion_id,
                                    prenda_id=p_obj_cand.id,
                                    cantidad=cant_delta or 1,
                                    accion="agregar",
                                    talles_disponibles=talles_cand,
                                )
                                return {
                                    "exito": True,
                                    "mensaje": (
                                        f"Con gusto agrego la prenda '{p_obj_cand.nombre}' a tu propuesta. "
                                        f"¿Qué talle necesitás? Talles disponibles: {', '.join(talles_cand)}."
                                    ),
                                }
                    elif len(prods_cat) > 1:
                        nombres_disponibles = [p["nombre"] for p in prods_cat[:3]]
                        return {
                            "exito": False,
                            "mensaje": (
                                f"¿Cuál de las prendas consultadas te gustaría agregar a tu propuesta ({', '.join(nombres_disponibles)})?"
                            ),
                        }

    # Si no se pudo determinar qué producto modificar (evitar ambigüedad)
    if target_prenda_id is None and not items_modificacion_multiples:
        nombres_base = []
        for it in items_base:
            p_obj = Prenda.objects.filter(id=it.get("prenda_id")).first()
            if p_obj and p_obj.nombre not in nombres_base:
                nombres_base.append(p_obj.nombre)
        if nombres_base:
            return {
                "exito": False,
                "error": "No se pudo identificar el producto a modificar.",
                "mensaje": (
                    f"No pude identificar qué producto querés modificar entre los que tenés seleccionados ({', '.join(nombres_base)}). "
                    "Por favor, indicame el nombre o modelo de la prenda y el talle o cantidad que querés cambiar."
                ),
            }

    if (target_prenda_id is not None and (nueva_cantidad is not None or nuevo_talle is not None or nuevo_color is not None)) or items_modificacion_multiples:
        if tiene_propuesta:
            # Modificación de propuesta formal guardada
            try:
                if items_modificacion_multiples:
                    lista_mods = items_modificacion_multiples
                else:
                    mod_item = {"prenda_id": target_prenda_id, "cantidad": nueva_cantidad if nueva_cantidad is not None else 1}
                    if item_match and item_match.get("talle"):
                        mod_item["talle"] = item_match.get("talle")
                    if nuevo_talle:
                        mod_item["nuevo_talle"] = nuevo_talle
                    if nuevo_color:
                        mod_item["nuevo_color"] = nuevo_color
                    lista_mods = [mod_item]

                res_mod = modificar_presupuesto_pendiente(
                    conversacion_id=conversacion_id,
                    items=lista_mods,
                )
                detalles_lineas = []
                for p in res_mod["productos"]:
                    talle_txt = f" (Talle {p['talle']})" if p.get("talle") and p.get("talle") != "Único" else ""
                    detalles_lineas.append(
                        f"- {p['cantidad']} x {p['nombre']}{talle_txt}: {_formatear_precio_ar(p['subtotal'])} (Precio unitario: {_formatear_precio_ar(p['precio'])})"
                    )
                detalles_str = "\n".join(detalles_lineas)
                total_fmt = _formatear_precio_ar(res_mod["total"])

                conversacion.refresh_from_db(fields=["datos_presupuesto_pendiente"])
                estado_act = conversacion.datos_presupuesto_pendiente.get("estado")
                if estado_act == "esperando_confirmacion":
                    aviso_confirmar = "Tu propuesta está lista para ser confirmada escribiendo exactamente: CONFIRMAR PRESUPUESTO."
                else:
                    aviso_confirmar = "Para avanzar, por favor indicame tu nombre completo y correo electrónico."

                mensaje_respuesta = (
                    f"Actualicé tu propuesta de presupuesto con la modificación solicitada:\n\n"
                    f"{detalles_str}\n\n"
                    f"**Total actualizado: {total_fmt}**\n\n"
                    f"{aviso_confirmar}"
                )
                return {
                    "exito": True,
                    "resultado": res_mod,
                    "total": res_mod["total"],
                    "mensaje": mensaje_respuesta,
                }
            except ValidationError as err:
                return {
                    "exito": False,
                    "error": str(err),
                    "mensaje": f"No se pudo guardar la modificación de la propuesta: {err}. La propuesta anterior se mantiene sin cambios.",
                }
        else:
            # Modificación de selección informativa conversacional (sin propuesta formal aún)
            try:
                mod_item_sel = {"prenda_id": target_prenda_id, "cantidad": nueva_cantidad if nueva_cantidad is not None else 1}
                if item_match and item_match.get("talle"):
                    mod_item_sel["talle"] = item_match.get("talle")
                if nuevo_talle:
                    mod_item_sel["nuevo_talle"] = nuevo_talle

                res_sel = modificar_seleccion_informativa(
                    conversacion_id=conversacion_id,
                    items_modificacion=[mod_item_sel],
                )
                sel_actualizada = obtener_seleccion_informativa(conversacion_id)
                detalles_lineas = []
                for p in sel_actualizada["productos"]:
                    talle_txt = f" (Talle {p['talle']})" if p.get("talle") and p.get("talle") != "Único" else ""
                    detalles_lineas.append(
                        f"- {p['cantidad']} x {p['nombre']}{talle_txt}: {_formatear_precio_ar(p['subtotal'])} (Precio unitario: {_formatear_precio_ar(p['precio_unitario'])})"
                    )
                detalles_str = "\n".join(detalles_lineas)
                total_fmt = _formatear_precio_ar(sel_actualizada["total"])

                mensaje_respuesta = (
                    f"Actualicé tu selección de productos con la modificación solicitada:\n\n"
                    f"{detalles_str}\n\n"
                    f"**Total: {total_fmt}**\n\n"
                    "Tené en cuenta que esta selección es informativa. Si querés que te arme un presupuesto formal con estas prendas para confirmarlo, solo decime «armame el presupuesto»."
                )
                return {
                    "exito": True,
                    "es_seleccion_informativa": True,
                    "resultado": res_sel,
                    "total": sel_actualizada["total"],
                    "mensaje": mensaje_respuesta,
                }
            except ValidationError as err:
                return {
                    "exito": False,
                    "error": str(err),
                    "mensaje": f"No se pudo modificar la selección informativa: {err}. La selección anterior se mantiene sin cambios.",
                }

    return None

    return None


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

    nombres_placeholder = {"cliente", "usuario", "nombre", "nombre y apellido", "tu nombre"}
    emails_placeholder = {
        "cliente@example.com",
        "ejemplo@example.com",
        "usuario@example.com",
        "correo@example.com",
        "email@example.com",
        "tu@email.com",
        "test@example.com",
    }
    if nombre.lower() in nombres_placeholder:
        raise ValidationError("Indicá tu nombre y apellido reales para guardar el presupuesto.")
    if email.lower() in emails_placeholder:
        raise ValidationError("Indicá tu correo electrónico real para guardar el presupuesto.")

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
    y gestiona las consultas comerciales mediante el AgenteOrquestador,
    incorporando políticas y Agent Skills especializados con Groq.
    """
    from .orchestrator import AgenteOrquestador

    orquestador = AgenteOrquestador(conversacion_id=conversacion_id)
    return orquestador.conversar(mensaje=mensaje)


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

    # Caso 1: No existe una propuesta pendiente
    if not pendiente or not pendiente.get("items"):
        raise ValidationError(
            "No hay un presupuesto pendiente de confirmación."
        )

    # Caso 2: Existe una propuesta, pero faltan los datos del cliente
    if (
        pendiente.get("estado") == "esperando_datos_cliente"
        or not conversacion.nombre_cliente.strip()
        or not conversacion.email_cliente.strip()
    ):
        raise ValidationError(
            "Para confirmar el presupuesto primero necesitamos tu nombre y correo electrónico."
        )

    # Caso 3: La propuesta no está en estado esperando_confirmacion (ej: ya confirmado o cancelado)
    if pendiente.get("estado") != "esperando_confirmacion":
        raise ValidationError(
            "No hay un presupuesto pendiente de confirmación."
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