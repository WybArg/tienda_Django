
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
        lineas.append(f"- Stock: {stock} {unidad_txt}")
        lineas.append("")
    lineas.append("Si querés consultar por otro producto o armar un presupuesto, avisame.")
    return "\n".join(lineas).strip()


def _normalizar_nombre_prenda_para_busqueda(txt):
    """Normaliza el texto de búsqueda removiendo símbolos de marca y palabras comunes."""
    t = str(txt or "").lower()
    t = re.sub(r"[®™]", "", t)
    t = re.sub(
        r"\b(remeras?|camisetas?|camperas?|pantalones?|pantal[oó]n|buzos?|prendas?|m/l|manga\s+larga|hombre|mujer|para|con|de|del|en|unisex)\b",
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

    # 2. Búsqueda por palabras normalizadas y puntuación de relevancia
    nc_norm = _normalizar_nombre_prenda_para_busqueda(nombre_limpio)
    palabras = [w for w in nc_norm.split() if len(w) >= 3]

    mejor_prenda = None
    mejor_puntaje = 0
    for p in prendas_activas:
        p_norm = _normalizar_nombre_prenda_para_busqueda(p.nombre)
        puntos = 0
        if nc_norm and nc_norm in p_norm:
            puntos = len(nc_norm) * 10
        else:
            for w in palabras:
                if w in p_norm:
                    puntos += len(w)
        if puntos > mejor_puntaje and puntos >= 3:
            mejor_puntaje = puntos
            mejor_prenda = p

    return mejor_prenda


def guardar_seleccion_informativa(conversacion_id, items):
    """
    Guarda o actualiza la selección informativa de productos consultados en la conversación.
    No crea una propuesta formal ni modifica stock ni crea presupuestos en BD.
    """
    try:
        conversacion = Conversacion.objects.get(id=conversacion_id, estado="abierta")
    except Conversacion.DoesNotExist:
        return None

    if not items or not isinstance(items, list):
        return None

    cantidades_por_prenda = {}
    for it in items:
        p_id = it.get("prenda_id")
        cant = it.get("cantidad", 1)
        if isinstance(p_id, int) and p_id > 0 and isinstance(cant, int) and cant > 0:
            cantidades_por_prenda[p_id] = cantidades_por_prenda.get(p_id, 0) + cant

    if not cantidades_por_prenda:
        return None

    prendas = Prenda.objects.filter(id__in=cantidades_por_prenda.keys(), disponible=True)
    prendas_map = {p.id: p for p in prendas}

    resumen = []
    total = Decimal("0.00")
    items_validos = []

    for p_id, cant in cantidades_por_prenda.items():
        if p_id in prendas_map:
            p = prendas_map[p_id]
            subt = p.precio * cant
            total += subt
            resumen.append({
                "prenda_id": p.id,
                "nombre": p.nombre,
                "cantidad": cant,
                "precio_unitario": str(p.precio),
                "subtotal": str(subt),
            })
            items_validos.append({"prenda_id": p.id, "cantidad": cant})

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
    actualizada con precios y disponibilidad reales del catálogo.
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
        if p_id in prendas_db:
            p = prendas_db[p_id]
            subt = p.precio * cant
            total += subt
            resumen.append({
                "prenda_id": p.id,
                "nombre": p.nombre,
                "cantidad": cant,
                "precio_unitario": p.precio,
                "subtotal": subt,
                "stock": p.stock,
            })
            items_actualizados.append({"prenda_id": p.id, "cantidad": cant})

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
    Permite reducir cantidades, eliminar (cantidad=0 o accion='quitar') o agregar prendas.
    """
    sel_actual = obtener_seleccion_informativa(conversacion_id)
    if not sel_actual:
        raise ValidationError("No hay una selección informativa previa para modificar.")

    items_map = {it["prenda_id"]: it["cantidad"] for it in sel_actual["items"]}

    for mod in items_modificacion:
        p_id = mod.get("prenda_id")
        cant = mod.get("cantidad")
        accion = mod.get("accion")

        if not p_id and mod.get("nombre"):
            p_obj = _buscar_prenda_en_catalogo_por_mencion(mod["nombre"])
            if p_obj:
                p_id = p_obj.id

        if not p_id:
            raise ValidationError("No se pudo identificar el producto a modificar.")

        if cant == 0 or accion == "quitar":
            if p_id in items_map:
                del items_map[p_id]
        elif cant is not None and cant > 0:
            items_map[p_id] = cant

    if not items_map:
        raise ValidationError("La selección no puede quedar vacía.")

    prendas = {p.id: p for p in Prenda.objects.filter(id__in=items_map.keys(), disponible=True)}
    for pid, c in items_map.items():
        if pid not in prendas:
            raise ValidationError("Una de las prendas no está disponible.")
        if c > prendas[pid].stock:
            raise ValidationError(f"Stock insuficiente para '{prendas[pid].nombre}'. Stock actual: {prendas[pid].stock}.")

    items_resultantes = [{"prenda_id": pid, "cantidad": c} for pid, c in items_map.items()]
    return guardar_seleccion_informativa(conversacion_id, items_resultantes)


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
            "eliminar", "eliminame", "eliminá", "elimina",
            "borrar", "borrame", "borrá", "borra",
            "armar presupuesto", "armame un presupuesto", "armame el presupuesto",
            "hacer un presupuesto", "haceme un presupuesto", "preparar presupuesto",
            "preparame un presupuesto", "guardar presupuesto", "crear presupuesto",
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

    cantidades_por_prenda = {}
    prendas_encontradas = {}
    productos_no_encontrados = []

    for cant, prod_str in items_raw:
        if cant is None:
            productos_no_encontrados.append(prod_str)
            continue
        prenda = _buscar_prenda_en_catalogo_por_mencion(prod_str)
        if prenda:
            cantidades_por_prenda[prenda.id] = cantidades_por_prenda.get(prenda.id, 0) + cant
            prendas_encontradas[prenda.id] = prenda
        else:
            productos_no_encontrados.append(prod_str)

    if productos_no_encontrados:
        if cantidades_por_prenda:
            # Hay productos identificados pero otros no: NO devolver total parcial engañoso
            lineas = ["Pudimos identificar los siguientes productos en nuestro catálogo:\n"]
            for p_id, cant in cantidades_por_prenda.items():
                p = prendas_encontradas[p_id]
                sub = p.precio * cant
                lineas.append(f"- {cant} x {p.nombre}: {_formatear_precio_ar(sub)}")
            lineas.append(f"\nSin embargo, no encontramos en el catálogo: {', '.join(productos_no_encontrados)}.")
            lineas.append("Por favor, indicame el nombre o modelo exacto de esas prendas para poder calcular el total completo.")
            return "\n".join(lineas).strip()
        else:
            return None

    if not cantidades_por_prenda:
        return None

    # Guardar selección informativa si se proporciona la conversación
    if conversacion_id:
        items_guardar = [{"prenda_id": pid, "cantidad": c} for pid, c in cantidades_por_prenda.items()]
        guardar_seleccion_informativa(conversacion_id, items_guardar)

    items_calculados = []
    total = Decimal("0.00")
    for p_id, cant in cantidades_por_prenda.items():
        prenda = prendas_encontradas[p_id]
        subtotal = prenda.precio * cant
        total += subtotal
        items_calculados.append({
            "nombre": prenda.nombre,
            "cantidad": cant,
            "precio_unitario": prenda.precio,
            "subtotal": subtotal,
        })

    lineas = ["El cálculo del total para los productos consultados es:\n"]
    for it in items_calculados:
        subtotal_fmt = _formatear_precio_ar(it["subtotal"])
        unitario_fmt = _formatear_precio_ar(it["precio_unitario"])
        lineas.append(
            f"- {it['cantidad']} x {it['nombre']}: {subtotal_fmt} "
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
        "accesorio": ("accesorios", "accesorios"),
        "accesorios": ("accesorios", "accesorios"),
    }

    intencion_ver_listado = bool(
        re.search(
            r"\b(?:ver|mostrar|mostrame|mostranos|tienen|ten[eé]s|hay|disponibles?|stock|cat[aá]logo|venden|ofrecen)\b",
            msg_norm,
        )
    )

    if intencion_ver_listado:
        for palabra, (cat_valor, cat_label) in mapa_categorias.items():
            if re.search(rf"\b{re.escape(palabra)}\b", msg_norm):
                res = consultar_catalogo_para_agente(termino=cat_valor)
                if not res["encontrado"] and cat_valor.endswith("s"):
                    # Fallback al singular por si el nombre contiene la palabra aunque la categoría sea 'otros'
                    res = consultar_catalogo_para_agente(termino=cat_valor[:-1])
                if not res["encontrado"]:
                    return (
                        f"En este momento no tenemos {cat_label} disponibles con stock en la tienda. "
                        "Si querés, podés consultarme por otras categorías como remeras, camperas o pantalones."
                    )
                return _formatear_respuesta_catalogo(
                    res["productos"],
                    f"Con gusto te muestro las opciones de {cat_label} disponibles en la tienda:",
                )

        # Catálogo general (ej: "¿Qué productos tienen disponibles?", "Ver catálogo")
        if re.search(
            r"\b(?:productos?|prendas?|ropa|cat[aá]logo|art[ií]culos?|todo)\b",
            msg_norm,
        ):
            prendas = buscar_prendas(termino="", limite=20)
            if not prendas:
                return "En este momento no hay prendas disponibles con stock en la tienda."
            return _formatear_respuesta_catalogo(
                prendas,
                "Estas son las prendas disponibles actualmente en la tienda:",
            )

    return None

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

    total = sum(
        (Decimal(p["subtotal"]) for p in resumen),
        Decimal("0.00"),
    )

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
        "productos": resumen,
        "total": float(total),
    }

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
    pendiente en la conversación activa.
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
        prenda = Prenda.objects.filter(id=prenda_id).first()
        if prenda:
            subtotal = prenda.precio * cantidad
            total += subtotal
            resumen.append({
                "prenda_id": prenda.id,
                "nombre": prenda.nombre,
                "cantidad": cantidad,
                "precio": str(prenda.precio),
                "precio_unitario": str(prenda.precio),
                "subtotal": str(subtotal),
            })
        else:
            resumen.append({
                "prenda_id": prenda_id,
                "nombre": "Prenda no encontrada",
                "cantidad": cantidad,
                "precio": "0.00",
                "precio_unitario": "0.00",
                "subtotal": "0.00",
            })

    detalles_texto = "\n".join([
        f"- {p['nombre']} x {p['cantidad']} (Precio unitario: ${p['precio']} | Subtotal: ${p['subtotal']})"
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

    # Mapa base de items anteriores: {prenda_id: cantidad}
    items_map = {}
    for it in items_anteriores:
        pid = it.get("prenda_id")
        cant = it.get("cantidad", 0)
        if pid and cant > 0:
            items_map[pid] = cant

    for item in items:
        if not isinstance(item, dict):
            raise ValidationError("Los productos indicados no son válidos.")

        p_id = item.get("prenda_id") if item.get("prenda_id") is not None else item.get("id")
        cant = item.get("cantidad")
        accion = item.get("accion", "").strip().lower()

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

        if p_id is None or p_id <= 0:
            raise ValidationError("La prenda especificada no existe en el catálogo.")

        # Verificar que la prenda exista en la base de datos
        prenda_obj = Prenda.objects.filter(id=p_id, disponible=True).first()
        if not prenda_obj:
            raise ValidationError("La prenda especificada no existe en el catálogo o no está disponible.")

        # Aplicar modificación sobre items_map
        if cant == 0 or accion == "quitar":
            if p_id in items_map:
                del items_map[p_id]
        elif cant is not None and cant > 0:
            items_map[p_id] = cant
        else:
            raise ValidationError("La cantidad debe ser mayor que cero o indicar cero para quitar la prenda.")

    if not items_map:
        raise ValidationError("El presupuesto debe incluir al menos una prenda.")

    # Validar stock para todas las prendas resultantes
    prendas_resultantes = Prenda.objects.filter(id__in=items_map.keys(), disponible=True)
    prendas_por_id = {p.id: p for p in prendas_resultantes}
    if len(prendas_por_id) != len(items_map):
        raise ValidationError("Una o más prendas no están disponibles.")

    for pid, c_val in items_map.items():
        p_obj = prendas_por_id[pid]
        if c_val > p_obj.stock:
            raise ValidationError(
                f"Stock insuficiente para '{p_obj.nombre}'. Stock actual: {p_obj.stock}."
            )

    items_normalizados = [
        {"prenda_id": pid, "cantidad": c_val}
        for pid, c_val in items_map.items()
    ]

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

    # 1. Identificar qué prenda de items_base se menciona en el mensaje
    prenda_match = None
    item_match = None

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
            prenda_match = p
            item_match = it
            break

    # Si no se encontró por coincidencia y hay exactamente 1 item en la selección
    if not item_match and len(items_base) == 1:
        item_match = items_base[0]
        prenda_match = Prenda.objects.filter(id=item_match.get("prenda_id")).first()

    nueva_cantidad = None
    target_prenda_id = prenda_match.id if prenda_match else None

    # Caso 1: Sacar / Quitar / Eliminar / Restar
    m_sacar = re.search(
        r"\b(?:sacar|sacame|sacá|saca|quitar|quitame|quitá|quita|restar|restame|restá|resta|eliminar|eliminame|eliminá|elimina|borrar)\s+(?:(\d+|un|una|uno)\s+)?",
        msg_norm,
    )
    if m_sacar and item_match:
        num_str = m_sacar.group(1)
        cant_delta = int(num_str) if (num_str and num_str.isdigit()) else mapa_numeros.get(num_str, 1) if num_str else None
        if cant_delta is None or "todo" in msg_norm or "toda" in msg_norm:
            nueva_cantidad = 0
        else:
            nueva_cantidad = max(0, item_match.get("cantidad", 1) - cant_delta)

    # Caso 2: Dejar / Poner / Fijar a X (ej: "dejá solamente 1 unidad", "dejar 2")
    if nueva_cantidad is None and item_match:
        m_fijar = re.search(
            r"\b(?:dejar|dejame|dejá|deja|poner|poné|pone|solo|solamente|cambiar\s+(?:la\s+cantidad\s+)?a|cambiá\s+(?:la\s+cantidad\s+)?a|pasar\s+a)\s+(\d+|un|una|uno)\b",
            msg_norm,
        )
        if m_fijar:
            num_str = m_fijar.group(1)
            nueva_cantidad = int(num_str) if num_str.isdigit() else mapa_numeros.get(num_str, 1)

    # Caso 3: Agregar / Sumar (ej: "agregá 1 remera aeris", "sumar 2")
    if nueva_cantidad is None:
        m_sumar = re.search(
            r"\b(?:agregar|agregame|agregá|agrega|sumar|sumame|sumá|suma)\s+(\d+|un|una|uno)?\b",
            msg_norm,
        )
        if m_sumar:
            num_str = m_sumar.group(1)
            cant_delta = int(num_str) if (num_str and num_str.isdigit()) else mapa_numeros.get(num_str, 1)
            if item_match:
                nueva_cantidad = item_match.get("cantidad", 1) + cant_delta
            else:
                for p_cand in Prenda.objects.filter(disponible=True):
                    if p_cand.nombre.lower() in msg_norm:
                        target_prenda_id = p_cand.id
                        nueva_cantidad = cant_delta
                        break

    # Si no se pudo determinar qué producto modificar (evitar ambigüedad según req 4.E)
    if target_prenda_id is None:
        nombres_base = []
        for it in items_base:
            p_obj = Prenda.objects.filter(id=it.get("prenda_id")).first()
            if p_obj:
                nombres_base.append(p_obj.nombre)
        if nombres_base:
            return {
                "exito": False,
                "error": "No se pudo identificar el producto a modificar.",
                "mensaje": (
                    f"No pude identificar qué producto querés modificar entre los que tenés seleccionados ({', '.join(nombres_base)}). "
                    "Por favor, indicame el nombre o modelo de la prenda y la cantidad que querés cambiar."
                ),
            }

    if target_prenda_id is not None and nueva_cantidad is not None:
        if tiene_propuesta:
            # Modificación de propuesta formal guardada
            try:
                res_mod = modificar_presupuesto_pendiente(
                    conversacion_id=conversacion_id,
                    items=[{"prenda_id": target_prenda_id, "cantidad": nueva_cantidad}],
                )
                detalles_lineas = [
                    f"- {p['cantidad']} x {p['nombre']}: {_formatear_precio_ar(p['subtotal'])} (Precio unitario: {_formatear_precio_ar(p['precio'])})"
                    for p in res_mod["productos"]
                ]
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
                res_sel = modificar_seleccion_informativa(
                    conversacion_id=conversacion_id,
                    items_modificacion=[{"prenda_id": target_prenda_id, "cantidad": nueva_cantidad}],
                )
                sel_actualizada = obtener_seleccion_informativa(conversacion_id)
                detalles_lineas = [
                    f"- {p['cantidad']} x {p['nombre']}: {_formatear_precio_ar(p['subtotal'])} (Precio unitario: {_formatear_precio_ar(p['precio_unitario'])})"
                    for p in sel_actualizada["productos"]
                ]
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