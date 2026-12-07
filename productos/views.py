from mercadopago.resources import order_integration_data
import requests_oauthlib
import secrets
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from .models import Prenda, Pedido, DetallePedido
from django.core.paginator import Paginator

import os
import mercadopago
import requests
import uuid
import json
from django.http import JsonResponse

from mercadopago.webhook import (
    WebhookSignatureValidator,
    InvalidWebhookSignatureError,
)

from django.views.decorators.csrf import csrf_exempt


def obtener_sdk_mercadopago():
    access_token = os.getenv("MERCADOPAGO_ACCESS_TOKEN")

    if not access_token:
        raise RuntimeError(
            "Falta configurar MERCADOPAGO_ACCESS_TOKEN en el archivo .env."
        )

    return mercadopago.SDK(access_token)




def obtener_items_pedido(pedido):
    items_pedido = []

    for detalle in pedido.detalles.all().order_by("id"):
        titulo = detalle.nombre_prenda
        if detalle.talle:
            titulo = f"{detalle.nombre_prenda} (Talle {detalle.talle})"
        items_pedido.append({
            "title": titulo,
            "quantity": detalle.cantidad,
            "unit_price": str(detalle.precio_unitario),
        })

    return items_pedido




def crear_orden_mercadopago(pedido, url_retorno):
    access_token = os.getenv("MERCADOPAGO_ACCESS_TOKEN")

    if not pedido.mercadopago_idempotency_key:
        raise RuntimeError(
            "El pedido no tiene una clave de idempotencia."
        )

    if not access_token:
        raise RuntimeError(
            "Falta configurar MERCADOPAGO_ACCESS_TOKEN."
        )

    items = obtener_items_pedido(pedido)

    if not items:
        raise RuntimeError(
            "El pedido no tiene artículos registrados."
        )


    datos_orden = {
        "type": "online",
        "processing_mode": "manual",
        "total_amount": str(pedido.total),
        "external_reference": str(pedido.id),
        "payer": {
            "email": pedido.email_cliente,
        },
        "items": items,
        "config": {
            "online": {
                "success_url": url_retorno,
                "failure_url": url_retorno,
                "pending_url": url_retorno,
                "auto_return": "approved",
            },
        },
    }

    
    try:
        respuesta = requests.post(
            "https://api.mercadopago.com/v1/orders",
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "application/json",
                "X-Idempotency-Key": pedido.mercadopago_idempotency_key,
            },
            json=datos_orden,
            timeout=20,
        )
        respuesta.raise_for_status()
        datos_respuesta = respuesta.json()

    except (requests.RequestException, ValueError) as error:
        print(
            "MERCADO PAGO: tipo de error =",
            type(error).__name__,
        )

        print(
            "MERCADO PAGO: detalle del error =",
            str(error),
        )

        respuesta_error = getattr(error, "response", None)

        if respuesta_error is not None:
            print(
                "MERCADO PAGO: código HTTP =",
                respuesta_error.status_code,
            )
            print(
                "MERCADO PAGO: respuesta =",
                respuesta_error.text[:1000],
            )

        raise RuntimeError(
            "No se pudo confirmar la respuesta de Mercado Pago."
        ) from error

    if not isinstance(datos_respuesta, dict):
        raise RuntimeError(
            "Mercado Pago devolvió una respuesta con formato inválido."
        )


    orden_id = datos_respuesta.get("id")
    checkout_url = datos_respuesta.get("checkout_url")

    if not orden_id or not checkout_url:
        raise RuntimeError(
            "Mercado Pago no devolvió el ID y la URL de pago esperados."
        )

    return datos_respuesta





def _restaurar_stock_pedido(pedido):
    """
    Restaura el stock de los artículos de un pedido cancelado.
    Si el detalle tiene variante, repone a la variante y sincroniza la prenda padre.
    Si es un pedido histórico sin variante, repone directamente a la prenda.
    Debe ejecutarse dentro de un bloque transaction.atomic() con pedido bloqueado.
    """
    from .models import VariantePrenda

    detalles = list(
        DetallePedido.objects.filter(pedido=pedido).order_by("id")
    )

    cantidades_variantes = {}
    cantidades_prendas_legacy = {}

    for detalle in detalles:
        if detalle.variante_id:
            cantidades_variantes[detalle.variante_id] = (
                cantidades_variantes.get(detalle.variante_id, 0)
                + detalle.cantidad
            )
        else:
            cantidades_prendas_legacy[detalle.prenda_id] = (
                cantidades_prendas_legacy.get(detalle.prenda_id, 0)
                + detalle.cantidad
            )

    # 1. Reponer stock a las variantes
    if cantidades_variantes:
        variantes = list(
            VariantePrenda.objects.select_for_update()
            .filter(id__in=cantidades_variantes.keys())
            .order_by("id")
        )
        prendas_padre_ids = {v.prenda_id for v in variantes}
        prendas_padre = {
            p.id: p
            for p in Prenda.objects.select_for_update()
            .filter(id__in=prendas_padre_ids)
            .order_by("id")
        }

        for var in variantes:
            var.stock += cantidades_variantes[var.id]
            var.save(update_fields=["stock"])

        for p in prendas_padre.values():
            p.actualizar_stock_total()

    # 2. Reponer stock a prendas de pedidos históricos (sin variante)
    if cantidades_prendas_legacy:
        prendas_legacy = list(
            Prenda.objects.select_for_update()
            .filter(id__in=cantidades_prendas_legacy.keys())
            .order_by("id")
        )
        for p in prendas_legacy:
            p.stock += cantidades_prendas_legacy[p.id]
            p.save(update_fields=["stock"])


def cancelar_pedido_y_restaurar_stock(pedido_id):
    with transaction.atomic():
        pedido = Pedido.objects.select_for_update().get(
            pk=pedido_id
        )

        # No restaurar stock si el pago ya fue aprobado.
        if pedido.estado_pago == "aprobado":
            raise RuntimeError(
                "No se puede cancelar un pedido con pago aprobado."
            )

        # Evitar restaurar el stock más de una vez.
        if pedido.estado == "cancelado":
            return

        _restaurar_stock_pedido(pedido)

        pedido.estado = "cancelado"
        pedido.estado_pago = "rechazado"
        pedido.save(update_fields=["estado", "estado_pago"])




def lista_prendas(request):
    prendas = Prenda.objects.filter(
        disponible=True,
        stock__gt=0,
    )

    categorias = Prenda.Categoria.choices

    categoria_seleccionada = request.GET.get("categoria", "").strip()
    busqueda = request.GET.get("buscar", "").strip()

    if categoria_seleccionada in dict(categorias):
        prendas = prendas.filter(categoria=categoria_seleccionada)
    else:
        categoria_seleccionada = ""

    if busqueda:
        prendas = prendas.filter(nombre__icontains=busqueda)

    # Mostrar 8 prendas por página
    paginador = Paginator(prendas.order_by("id"), 8)
    pagina_actual = request.GET.get("page")
    pagina = paginador.get_page(pagina_actual)

    return render(
        request,
        "productos/lista_prendas.html",
        {
            "prendas": pagina,
            "categorias": categorias,
            "categoria_seleccionada": categoria_seleccionada,
            "busqueda": busqueda,
            "pagina": pagina,
        },
    )



def _obtener_url_imagen_recortada(image_field):
    """
    Genera y devuelve la URL de una versión recortada (sin márgenes vacíos)
    para visualización en galería, preservando intacto el archivo original.
    """
    if not image_field:
        return ""
    try:
        orig_path = image_field.path
    except Exception:
        return image_field.url

    import os
    from django.conf import settings
    from PIL import Image, ImageChops

    if not os.path.exists(orig_path):
        return image_field.url

    rel_dir = os.path.join("prendas", "recortes")
    dest_dir = os.path.join(settings.MEDIA_ROOT, rel_dir)
    os.makedirs(dest_dir, exist_ok=True)

    base_name = os.path.basename(orig_path)
    stem, ext = os.path.splitext(base_name)
    dest_name = f"{stem}_crop{ext or '.png'}"
    dest_path = os.path.join(dest_dir, dest_name)
    dest_url = f"{settings.MEDIA_URL.rstrip('/')}/prendas/recortes/{dest_name}"

    if os.path.exists(dest_path) and os.path.getmtime(dest_path) >= os.path.getmtime(orig_path):
        return dest_url

    try:
        with Image.open(orig_path) as im:
            w, h = im.size
            if w < 20 or h < 20:
                return image_field.url

            bbox = None
            if im.mode in ("RGBA", "LA") or ("transparency" in im.info):
                rgba = im.convert("RGBA")
                alpha = rgba.getchannel("A")
                if alpha.getextrema()[0] < 245:
                    bbox = alpha.point(lambda a: 255 if a > 12 else 0).getbbox()

            if bbox is None:
                rgb = im.convert("RGB")
                bg = Image.new("RGB", (w, h), rgb.getpixel((0, 0)))
                diff = ImageChops.difference(rgb, bg).convert("L")
                bbox = diff.point(lambda p: 255 if p > 20 else 0).getbbox()

            if not bbox:
                return image_field.url

            cw = bbox[2] - bbox[0]
            ch = bbox[3] - bbox[1]
            # Si ya ocupa >= 88% en ambos ejes, conservar original
            if cw >= w * 0.88 and ch >= h * 0.88:
                return image_field.url

            pad_x = int(cw * 0.06)
            pad_y = int(ch * 0.06)
            x0 = max(0, bbox[0] - pad_x)
            y0 = max(0, bbox[1] - pad_y)
            x1 = min(w, bbox[2] + pad_x)
            y1 = min(h, bbox[3] + pad_y)

            recorte = im.crop((x0, y0, x1, y1))
            recorte.save(dest_path)
            return dest_url
    except Exception:
        return image_field.url


def detalle_prenda(request, id):
    prenda = get_object_or_404(
        Prenda.objects.prefetch_related("imagenes_adicionales"),
        id=id,
    )
    variantes = prenda.variantes.filter(disponible=True).order_by("id")

    imagenes_galeria = []
    if prenda.imagen:
        imagenes_galeria.append({
            "url": prenda.imagen.url,
            "alt": prenda.nombre,
        })
    for idx, img_extra in enumerate(prenda.imagenes_adicionales.all()[:2], start=2):
        if img_extra.imagen:
            imagenes_galeria.append({
                "url": img_extra.imagen.url,
                "alt": f"{prenda.nombre} - vista {idx}",
            })

    return render(request, "productos/detalle_prenda.html", {
        "prenda": prenda,
        "variantes": variantes,
        "imagenes_galeria": imagenes_galeria,
    })


@require_POST
def agregar_carrito(request, id):
    from .models import VariantePrenda
    prenda = get_object_or_404(Prenda, id=id)
    carrito = request.session.get("carrito", {})

    if not prenda.disponible or prenda.stock <= 0:
        messages.error(request, "Esta prenda no está disponible.")
        return redirect("detalle_prenda", id=id)

    try:
        cantidad_solicitada = int(request.POST.get("cantidad", 1))
    except (TypeError, ValueError):
        cantidad_solicitada = 1

    if cantidad_solicitada < 1:
        cantidad_solicitada = 1

    variantes_activas = prenda.variantes.filter(disponible=True)

    variante = None
    variante_id_post = request.POST.get("variante_id")
    talle_post = request.POST.get("talle", "").strip()

    if variante_id_post:
        try:
            var_id_int = int(variante_id_post)
            variante = prenda.variantes.filter(id=var_id_int).first()
        except (ValueError, TypeError):
            variante = None
        if variante is None:
            messages.error(request, "El talle seleccionado no es válido.")
            return redirect("detalle_prenda", id=id)
    elif talle_post:
        variante = prenda.variantes.filter(talle__iexact=talle_post).first()
        if variante is None:
            messages.error(request, f"El talle '{talle_post}' no existe para esta prenda.")
            return redirect("detalle_prenda", id=id)
    else:
        # Si la prenda tiene múltiples variantes disponibles, exigir selección de talle
        if variantes_activas.count() > 1:
            messages.error(request, "Por favor seleccioná un talle para continuar.")
            return redirect("detalle_prenda", id=id)
        elif variantes_activas.count() == 1:
            variante = variantes_activas.first()
        else:
            variante = None

    if variante is not None:
        if not variante.disponible:
            messages.error(request, f"El talle {variante.talle} de {prenda.nombre} no está disponible.")
            return redirect("detalle_prenda", id=id)
        if variante.stock <= 0:
            messages.error(request, f"No hay stock disponible en talle {variante.talle} de {prenda.nombre}.")
            return redirect("detalle_prenda", id=id)

        item_key = str(variante.id)
        stock_limite = variante.stock
        nombre_item = f"{prenda.nombre} (Talle {variante.talle})"
    else:
        item_key = str(prenda.id)
        stock_limite = prenda.stock
        nombre_item = prenda.nombre

    cantidad_actual = carrito.get(item_key, 0)
    if isinstance(cantidad_actual, dict):
        cantidad_actual = cantidad_actual.get("cantidad", 0)

    if cantidad_actual >= stock_limite:
        messages.error(request, f"Ya tenés el máximo disponible ({stock_limite} unidades) de {nombre_item} en el carrito.")
        return redirect("ver_carrito")

    nueva_cantidad = min(cantidad_actual + cantidad_solicitada, stock_limite)
    carrito[item_key] = nueva_cantidad
    request.session["carrito"] = carrito

    if variante is not None:
        carrito_items_variante = request.session.get("carrito_items_variante", {})
        carrito_items_variante[item_key] = True
        request.session["carrito_items_variante"] = carrito_items_variante

    messages.success(request, f"¡{nombre_item} agregada al carrito!")
    return redirect("ver_carrito")



def ver_carrito(request):
    from .models import VariantePrenda
    carrito = request.session.get("carrito", {})
    carrito_items_variante = request.session.get("carrito_items_variante", {})
    productos_carrito = []
    total = Decimal("0.00")

    for item_key, cantidad in list(carrito.items()):
        try:
            item_id = int(item_key)
            cant_num = int(cantidad)
        except (ValueError, TypeError):
            continue

        if cant_num <= 0:
            continue

        es_item_variante = carrito_items_variante.get(str(item_key), False)

        if es_item_variante:
            # 1. Resolver como VariantePrenda confirmada
            variante = VariantePrenda.objects.filter(id=item_id).select_related("prenda").first()
            if variante and variante.prenda:
                prenda = variante.prenda
                subtotal = prenda.precio * cant_num
                total += subtotal
                productos_carrito.append({
                    "id": variante.id,
                    "prenda": prenda,
                    "variante": variante,
                    "talle": variante.talle,
                    "cantidad": cant_num,
                    "stock": variante.stock,
                    "subtotal": subtotal,
                    "es_legado": False,
                })
                continue

        # 2. Si no es variante registrada, intentar resolver como Prenda (artículo de sesión anterior sin talle)
        prenda = Prenda.objects.filter(id=item_id).first()
        if prenda:
            subtotal = prenda.precio * cant_num
            total += subtotal
            # Verificar si la prenda tiene una única variante ("Único") sin ambigüedad
            unica_var = prenda.variantes.filter(disponible=True).first() if prenda.variantes.filter(disponible=True).count() == 1 else None
            talle_legado = unica_var.talle if (unica_var and unica_var.talle == "Único") else ""
            productos_carrito.append({
                "id": prenda.id,
                "prenda": prenda,
                "variante": unica_var,
                "talle": talle_legado,
                "cantidad": cant_num,
                "stock": prenda.stock,
                "subtotal": subtotal,
                "es_legado": True if not talle_legado else False,
            })
            continue

        # 3. Fallback en caso de que sea variante pero la sesión no tuviera el flag
        variante = VariantePrenda.objects.filter(id=item_id).select_related("prenda").first()
        if variante and variante.prenda:
            prenda = variante.prenda
            subtotal = prenda.precio * cant_num
            total += subtotal
            productos_carrito.append({
                "id": variante.id,
                "prenda": prenda,
                "variante": variante,
                "talle": variante.talle,
                "cantidad": cant_num,
                "stock": variante.stock,
                "subtotal": subtotal,
                "es_legado": False,
            })

    return render(request, "productos/carrito.html", {
        "productos_carrito": productos_carrito,
        "total": total,
    })



@require_POST
def eliminar_del_carrito(request, id):
    carrito = request.session.get("carrito", {})
    carrito_items_variante = request.session.get("carrito_items_variante", {})
    item_key = str(id)
    if item_key in carrito:
        carrito.pop(item_key, None)
        request.session["carrito"] = carrito
        if item_key in carrito_items_variante:
            carrito_items_variante.pop(item_key, None)
            request.session["carrito_items_variante"] = carrito_items_variante
        messages.success(request, "Prenda eliminada del carrito.")
    return redirect("ver_carrito")




@require_POST
def actualizar_cantidad(request, id):
    from .models import VariantePrenda
    prenda = Prenda.objects.filter(id=id).first()
    carrito = request.session.get("carrito", {})
    carrito_items_variante = request.session.get("carrito_items_variante", {})
    item_key = str(id)

    if item_key not in carrito:
        return redirect("ver_carrito")

    try:
        cantidad = int(request.POST.get("cantidad", "1"))
    except (ValueError, TypeError):
        messages.error(request, "Ingresá una cantidad válida.")
        return redirect("ver_carrito")

    if cantidad < 1:
        messages.error(request, "La cantidad debe ser al menos 1.")
        return redirect("ver_carrito")

    es_item_variante = carrito_items_variante.get(item_key, False)

    # 1. Verificar si id corresponde a una variante
    if es_item_variante:
        variante = VariantePrenda.objects.filter(id=id).select_related("prenda").first()
        if variante and variante.prenda:
            prenda = variante.prenda
            if not variante.disponible or variante.stock <= 0:
                messages.error(request, f"{prenda.nombre} (Talle {variante.talle}) ya no está disponible.")
                return redirect("ver_carrito")
            if cantidad > variante.stock:
                messages.error(request, f"Solo hay {variante.stock} unidades disponibles de {prenda.nombre} en talle {variante.talle}.")
                return redirect("ver_carrito")
    else:
        # 2. Si no está registrado como variante, verificar si es prenda (artículo de sesión anterior)
        if prenda:
            if not prenda.disponible or prenda.stock <= 0:
                messages.error(request, "La prenda ya no está disponible.")
                return redirect("ver_carrito")
            if cantidad > prenda.stock:
                messages.error(request, f"Solo hay {prenda.stock} unidades disponibles de {prenda.nombre}.")
                return redirect("ver_carrito")
        else:
            # Fallback a variante
            variante = VariantePrenda.objects.filter(id=id).select_related("prenda").first()
            if variante and variante.prenda:
                prenda = variante.prenda
                if not variante.disponible or variante.stock <= 0:
                    messages.error(request, f"{prenda.nombre} (Talle {variante.talle}) ya no está disponible.")
                    return redirect("ver_carrito")
                if cantidad > variante.stock:
                    messages.error(request, f"Solo hay {variante.stock} unidades disponibles de {prenda.nombre} en talle {variante.talle}.")
                    return redirect("ver_carrito")
            messages.error(request, f"Solo hay {prenda.stock} unidades disponibles de {prenda.nombre}.")
            return redirect("ver_carrito")

    carrito[item_key] = cantidad
    request.session["carrito"] = carrito
    messages.success(request, "Cantidad actualizada.")
    return redirect("ver_carrito")



def confirmar_compra(request):
    from .models import VariantePrenda
    carrito = request.session.get("carrito", {})
    carrito_items_variante = request.session.get("carrito_items_variante", {})

    if not carrito:
        messages.error(request, "El carrito está vacío.")
        return redirect("ver_carrito")

    # Mostrar el resumen de compra solamente con GET.
    if request.method == "GET":
        productos_carrito = []
        total = Decimal("0.00")

        for item_key, cantidad in carrito.items():
            try:
                id_numero = int(item_key)
                cantidad_numero = int(cantidad)
            except (ValueError, TypeError):
                messages.error(
                    request,
                    "El carrito contiene datos inválidos. Revisá los productos.",
                )
                return redirect("ver_carrito")

            es_variante = carrito_items_variante.get(str(item_key), False)

            if es_variante:
                variante = (
                    VariantePrenda.objects.filter(id=id_numero)
                    .select_related("prenda")
                    .first()
                )
                if variante is None or variante.prenda is None:
                    messages.error(
                        request,
                        "Una de las prendas ya no existe. Revisá el carrito.",
                    )
                    return redirect("ver_carrito")

                prenda = variante.prenda
                if not variante.disponible or not prenda.disponible or variante.stock <= 0:
                    messages.error(
                        request,
                        f"{prenda.nombre} (Talle {variante.talle}) ya no está disponible.",
                    )
                    return redirect("ver_carrito")

                if cantidad_numero <= 0 or cantidad_numero > variante.stock:
                    messages.error(
                        request,
                        f"Solo hay {variante.stock} unidades disponibles de "
                        f"{prenda.nombre} en talle {variante.talle}. Actualizá la cantidad del carrito.",
                    )
                    return redirect("ver_carrito")

                subtotal = prenda.precio * cantidad_numero
                productos_carrito.append({
                    "prenda": prenda,
                    "variante": variante,
                    "talle": variante.talle,
                    "cantidad": cantidad_numero,
                    "subtotal": subtotal,
                })
                total += subtotal
            else:
                # Ítem legado o sin variante
                prenda = Prenda.objects.filter(id=id_numero).first()
                variante = None
                talle = ""

                if prenda is None:
                    # Fallback si era variante sin flag en sesión
                    variante = (
                        VariantePrenda.objects.filter(id=id_numero)
                        .select_related("prenda")
                        .first()
                    )
                    if variante and variante.prenda:
                        prenda = variante.prenda
                        talle = variante.talle
                    else:
                        messages.error(
                            request,
                            "Una de las prendas ya no existe. Revisá el carrito.",
                        )
                        return redirect("ver_carrito")
                else:
                    # Si tiene una única variante "Único", asociarla informativamente
                    unica_var = (
                        prenda.variantes.filter(disponible=True).first()
                        if prenda.variantes.filter(disponible=True).count() == 1
                        else None
                    )
                    if unica_var and unica_var.talle == "Único":
                        variante = unica_var
                        talle = "Único"

                stock_disp = variante.stock if variante else prenda.stock
                disp = (variante.disponible if variante else True) and prenda.disponible

                if not disp or stock_disp <= 0:
                    messages.error(
                        request,
                        f"{prenda.nombre} ya no está disponible.",
                    )
                    return redirect("ver_carrito")

                if cantidad_numero <= 0 or cantidad_numero > stock_disp:
                    messages.error(
                        request,
                        f"Solo hay {stock_disp} unidades disponibles "
                        f"de {prenda.nombre}. Actualizá la cantidad del carrito.",
                    )
                    return redirect("ver_carrito")

                subtotal = prenda.precio * cantidad_numero
                productos_carrito.append({
                    "prenda": prenda,
                    "variante": variante,
                    "talle": talle,
                    "cantidad": cantidad_numero,
                    "subtotal": subtotal,
                })
                total += subtotal

        checkout_token = request.session.get("checkout_token")

        if not checkout_token:
            checkout_token = secrets.token_urlsafe(32)
            request.session["checkout_token"] = checkout_token

        return render(
            request,
            "productos/confirmar_compra.html",
            {
                "productos_carrito": productos_carrito,
                "total": total,
                "checkout_token": checkout_token,
            },
        )

    # Comprobar el token de protección contra envíos duplicados.
    token_recibido = request.POST.get("checkout_token", "")
    token_guardado = request.session.get("checkout_token", "")

    if (
        not token_recibido
        or not token_guardado
        or not secrets.compare_digest(token_recibido, token_guardado)
    ):
        messages.error(
            request,
            "El formulario venció o ya fue utilizado. "
            "Revisá el carrito e intentá nuevamente.",
        )
        return redirect("ver_carrito")

    # Validar los datos del cliente.
    nombre = request.POST.get("nombre_cliente", "").strip()
    email = request.POST.get("email_cliente", "").strip()
    direccion = request.POST.get("direccion", "").strip()

    if not nombre or not email or not direccion:
        messages.error(request, "Completá todos los campos.")
        return redirect("confirmar_compra")

    try:
        validate_email(email)
    except ValidationError:
        messages.error(request, "Ingresá un correo electrónico válido.")
        return redirect("confirmar_compra")

    # Separar y validar cantidades del carrito (variantes vs legados).
    cantidades_variantes = {}
    cantidades_legados = {}

    try:
        for item_key, cantidad in carrito.items():
            id_numero = int(item_key)
            cantidad_numero = int(cantidad)

            if id_numero <= 0 or cantidad_numero <= 0:
                raise ValueError

            es_variante = carrito_items_variante.get(str(item_key), False)
            if es_variante:
                cantidades_variantes[id_numero] = (
                    cantidades_variantes.get(id_numero, 0) + cantidad_numero
                )
            else:
                cantidades_legados[id_numero] = (
                    cantidades_legados.get(id_numero, 0) + cantidad_numero
                )

    except (ValueError, TypeError):
        messages.error(
            request,
            "El carrito contiene cantidades inválidas.",
        )
        return redirect("ver_carrito")

    try:
        # El pedido, los detalles, el stock y la orden de pago
        # se procesan dentro de una transacción atómica protegida contra concurrencia.
        with transaction.atomic():
            detalles_a_crear = []
            total = Decimal("0.00")
            prendas_padre_a_sincronizar = set()

            # 1. Procesar ítems legados si los hubiera
            if cantidades_legados:
                # Comprobar si algún id_legado no es Prenda sino VariantePrenda sin flag
                ids_legados_a_consultar = list(cantidades_legados.keys())
                prendas_legadas_db = {
                    p.id: p
                    for p in Prenda.objects.select_for_update()
                    .filter(id__in=ids_legados_a_consultar)
                    .order_by("id")
                }

                for id_leg, cant in list(cantidades_legados.items()):
                    if id_leg not in prendas_legadas_db:
                        # Reubicar como variante si existe
                        cantidades_variantes[id_leg] = cant
                        del cantidades_legados[id_leg]

                for prenda in prendas_legadas_db.values():
                    if prenda.id not in cantidades_legados:
                        continue
                    cantidad = cantidades_legados[prenda.id]

                    if not prenda.disponible or cantidad > prenda.stock or prenda.stock <= 0:
                        raise ValueError(
                            f"No hay stock suficiente de {prenda.nombre}. "
                            f"Disponibles: {prenda.stock}."
                        )

                    subtotal = prenda.precio * cantidad
                    total += subtotal

                    # Asociar variante transitoria si existe única
                    unica_var = (
                        prenda.variantes.filter(disponible=True).first()
                        if prenda.variantes.filter(disponible=True).count() == 1
                        else None
                    )
                    talle = unica_var.talle if (unica_var and unica_var.talle == "Único") else ""

                    detalles_a_crear.append({
                        "prenda": prenda,
                        "variante": unica_var,
                        "talle": talle,
                        "nombre_prenda": prenda.nombre,
                        "precio_unitario": prenda.precio,
                        "cantidad": cantidad,
                        "subtotal": subtotal,
                        "es_legado": True,
                    })

            # 2. Procesar variantes
            if cantidades_variantes:
                variantes_db = list(
                    VariantePrenda.objects.select_for_update()
                    .filter(id__in=cantidades_variantes.keys())
                    .select_related("prenda")
                    .order_by("id")
                )

                if len(variantes_db) != len(cantidades_variantes):
                    raise ValueError(
                        "Una de las prendas ya no existe. Revisá el carrito."
                    )

                # Bloquear prendas padre en orden determinista para evitar deadlocks y carreras
                prendas_padre_ids = sorted({v.prenda_id for v in variantes_db})
                prendas_padre_db = {
                    p.id: p
                    for p in Prenda.objects.select_for_update()
                    .filter(id__in=prendas_padre_ids)
                    .order_by("id")
                }

                for var in variantes_db:
                    cantidad = cantidades_variantes[var.id]
                    prenda = prendas_padre_db.get(var.prenda_id, var.prenda)

                    if not var.disponible or not prenda.disponible or var.stock <= 0 or cantidad > var.stock:
                        raise ValueError(
                            f"No hay stock suficiente de {prenda.nombre} en talle {var.talle}. "
                            f"Disponibles: {var.stock}."
                        )

                    subtotal = prenda.precio * cantidad
                    total += subtotal

                    detalles_a_crear.append({
                        "prenda": prenda,
                        "variante": var,
                        "talle": var.talle,
                        "nombre_prenda": prenda.nombre,
                        "precio_unitario": prenda.precio,
                        "cantidad": cantidad,
                        "subtotal": subtotal,
                        "es_legado": False,
                    })

            if not detalles_a_crear:
                raise ValueError("El carrito no contiene productos válidos.")

            # 3. Crear el pedido
            pedido = Pedido.objects.create(
                nombre_cliente=nombre,
                email_cliente=email,
                direccion=direccion,
                total=total,
                estado="pendiente",
                estado_pago="pendiente",
                mercadopago_idempotency_key=str(uuid.uuid4()),
            )

            # 4. Crear los detalles del pedido y descontar el stock atómicamente
            for item in detalles_a_crear:
                DetallePedido.objects.create(
                    pedido=pedido,
                    prenda=item["prenda"],
                    variante=item["variante"],
                    talle=item["talle"],
                    nombre_prenda=item["nombre_prenda"],
                    precio_unitario=item["precio_unitario"],
                    cantidad=item["cantidad"],
                    subtotal=item["subtotal"],
                )

                if item["es_legado"]:
                    item["prenda"].stock -= item["cantidad"]
                    item["prenda"].save(update_fields=["stock"])
                else:
                    var = item["variante"]
                    var.stock -= item["cantidad"]
                    var.save(update_fields=["stock"])
                    prendas_padre_a_sincronizar.add(item["prenda"])

            # 5. Sincronizar el stock total de las prendas cuyas variantes cambiaron
            for prenda in prendas_padre_a_sincronizar:
                prenda.actualizar_stock_total()

        # La transacción local ya terminó.
        # Ahora se solicita la orden a Mercado Pago.
        url_retorno = request.build_absolute_uri(
            "/compra/exitosa/"
        )

        pedido.mercadopago_return_url = url_retorno
        pedido.save(update_fields=["mercadopago_return_url"])

        datos_orden = crear_orden_mercadopago(
            pedido,
            url_retorno,
        )

        pedido.mercadopago_order_id = datos_orden["id"]
        pedido.save(update_fields=["mercadopago_order_id"])

        checkout_url = datos_orden["checkout_url"]

    except ValueError as error:
        messages.error(request, str(error))
        return redirect("ver_carrito")

    except RuntimeError as error:
        print("ERROR AL CREAR ORDEN EN MERCADO PAGO:", error)
        # Conservar el pedido: Mercado Pago podría haber
        # creado la orden aunque no hayamos recibido la respuesta.
        request.session["pedido_pago_id"] = pedido.id
        request.session["pedido_pago_reintento_id"] = pedido.id

        # Evitar que el cliente genere otro pedido con el mismo carrito.
        request.session["carrito"] = {}
        request.session.pop("carrito_items_variante", None)
        request.session.pop("checkout_token", None)

        messages.warning(
            request,
            "No pudimos confirmar la respuesta de Mercado Pago. "
            "Tu pedido quedó pendiente. No vuelvas a iniciar "
            "otra compra; podés volver a intentar el pago "
            "desde el resumen del pedido.",
        )
        return redirect("compra_exitosa")

    # El pedido sigue pendiente: todavía no es una compra aprobada.
    request.session["pedido_pago_id"] = pedido.id
    request.session["carrito"] = {}
    request.session.pop("carrito_items_variante", None)
    request.session.pop("checkout_token", None)

    return redirect(checkout_url)




@require_POST
def reintentar_pago(request):
    print(
        "DIAGNOSTICO: metodo recibido =",
        request.method,
        flush=True,
    )
    print(
        "DIAGNOSTICO: ruta recibida =",
        request.path,
        flush=True,
    )

    pedido_id = request.session.get("pedido_pago_reintento_id")
    print(
    "DIAGNOSTICO: pedido_id de reintento =",
    pedido_id,
    flush=True,
    )

    if not pedido_id:
        messages.error(
            request,
            "No hay un pedido disponible para reintentar el pago.",
        )
        return redirect("lista_prendas")

    pedido = get_object_or_404(Pedido, pk=pedido_id)

    if pedido.estado_pago != "pendiente" or pedido.estado == "cancelado":
        request.session.pop("pedido_pago_reintento_id", None)
        messages.error(
            request,
            "Este pedido ya no está disponible para reintentar el pago.",
        )
        return redirect("compra_exitosa")

    if (
        not pedido.mercadopago_idempotency_key
        or not pedido.mercadopago_return_url
        or not pedido.detalles.exists()
    ):
        messages.error(
            request,
            "Faltan datos necesarios para recuperar el pago. "
            "Contactanos para revisar tu pedido.",
        )
        return redirect("compra_exitosa")


    try:
        datos_orden = crear_orden_mercadopago(
            pedido,
            pedido.mercadopago_return_url,
        )
    except RuntimeError as error:
        print("ERROR AL REINTENTAR PAGO EN MERCADO PAGO:", error)
        messages.warning(
            request,
            "Todavía no pudimos confirmar la respuesta de Mercado Pago. "
            "Tu pedido continúa pendiente. No inicies otra compra.",
        )
        return redirect("compra_exitosa")


    
    orden_id_nuevo = str(datos_orden["id"])
    orden_id_anterior = pedido.mercadopago_order_id

    if orden_id_anterior and orden_id_anterior != orden_id_nuevo:
        messages.error(
            request,
            "La orden de pago no coincide con la registrada. "
            "No vuelvas a intentar el pago; contactanos para revisar el pedido.",
        )
        return redirect("compra_exitosa")

    pedido.mercadopago_order_id = orden_id_nuevo
    pedido.save(update_fields=["mercadopago_order_id"])

    print("PEDIDO GUARDADO:", pedido.id)
    print("ORDEN MERCADO PAGO GUARDADA:", pedido.mercadopago_order_id)

    request.session["pedido_pago_id"] = pedido.id
    request.session.pop("pedido_pago_reintento_id", None)

    return redirect(datos_orden["checkout_url"])




def sincronizar_pedido_con_mercadopago(pedido):
    """
    Sincronización de respaldo para consultar el estado del pedido
    directamente en la API de Mercado Pago cuando el webhook
    no llegó a tiempo o hubo problemas de conectividad (ej: ngrok).
    Si el pago ya fue aprobado y acreditado, actualiza estado, estado_pago y pago_id.
    """
    if pedido.estado_pago == "aprobado" or pedido.estado == "cancelado":
        return

    if not pedido.mercadopago_order_id:
        return

    access_token = os.getenv("MERCADOPAGO_ACCESS_TOKEN")
    if not access_token:
        print(
            "SINCRONIZACION RESPALDO: falta MERCADOPAGO_ACCESS_TOKEN",
            flush=True,
        )
        return

    try:
        respuesta = requests.get(
            f"https://api.mercadopago.com/v1/orders/{pedido.mercadopago_order_id}",
            headers={
                "Authorization": f"Bearer {access_token}",
            },
            timeout=10,
        )
    except requests.RequestException as error:
        print(
            "SINCRONIZACION RESPALDO: error de conexión al consultar orden =",
            error,
            flush=True,
        )
        return

    if respuesta.status_code != 200:
        print(
            "SINCRONIZACION RESPALDO: respuesta no exitosa =",
            respuesta.status_code,
            respuesta.text[:300],
            flush=True,
        )
        return

    try:
        orden = respuesta.json()
        if not isinstance(orden, dict):
            return

        if str(orden.get("id", "")) != str(pedido.mercadopago_order_id):
            return

        referencia = str(orden.get("external_reference", ""))
        if referencia != str(pedido.id):
            return

        importe = Decimal(str(orden.get("total_amount", "")))
        if importe != pedido.total:
            return

        if orden.get("currency") != "ARS":
            return

        if (
            orden.get("status") == "processed"
            and orden.get("status_detail") == "accredited"
        ):
            transacciones = orden.get("transactions")
            if not isinstance(transacciones, dict):
                return

            pagos = transacciones.get("payments")
            if (
                not isinstance(pagos, list)
                or len(pagos) != 1
                or not isinstance(pagos[0], dict)
                or not pagos[0].get("id")
            ):
                return

            pago_individual = pagos[0]
            if (
                pago_individual.get("status") != "processed"
                or pago_individual.get("status_detail") != "accredited"
            ):
                return

            try:
                importe_pago = Decimal(str(pago_individual.get("amount")))
            except (InvalidOperation, TypeError, ValueError):
                return

            if importe_pago != pedido.total:
                return

            pago_id = str(pago_individual["id"])

            with transaction.atomic():
                pedido_actual = (
                    Pedido.objects.select_for_update().get(pk=pedido.pk)
                )

                if pedido_actual.estado == "cancelado":
                    return

                if pedido_actual.estado_pago == "aprobado":
                    if not pedido_actual.pago_id and pago_id:
                        pedido_actual.pago_id = pago_id
                        pedido_actual.save(update_fields=["pago_id"])
                        pedido.pago_id = pago_id
                    return

                pedido_actual.estado_pago = "aprobado"
                pedido_actual.estado = "confirmado"
                pedido_actual.pago_id = pago_id
                pedido_actual.save(
                    update_fields=[
                        "estado",
                        "estado_pago",
                        "pago_id",
                    ]
                )

                pedido.estado_pago = "aprobado"
                pedido.estado = "confirmado"
                pedido.pago_id = pago_id

                print(
                    f"SINCRONIZACION RESPALDO: Pedido #{pedido.id} "
                    f"confirmado exitosamente con pago_id={pago_id}",
                    flush=True,
                )

    except (ValueError, TypeError, ArithmeticError) as error:
        print(
            "SINCRONIZACION RESPALDO: error al procesar datos =",
            error,
            flush=True,
        )
        return




def compra_exitosa(request):
    pedido_id = (
        request.session.get("pedido_pago_id")
        or request.session.get("ultimo_pedido_id")
    )

    pedido = None
    if pedido_id:
        pedido = Pedido.objects.filter(id=pedido_id).first()

    # Respaldo si la sesión se perdió en la redirección externa
    if not pedido:
        external_ref = request.GET.get("external_reference", "")
        if external_ref.isdigit():
            pedido = Pedido.objects.filter(id=int(external_ref)).first()

    if not pedido:
        order_id = request.GET.get("order_id")
        if order_id:
            pedido = Pedido.objects.filter(
                mercadopago_order_id=order_id
            ).first()

    if not pedido:
        return redirect("lista_prendas")

    # Sincronización de respaldo directa con Mercado Pago
    if pedido.estado_pago == "pendiente" and pedido.mercadopago_order_id:
        sincronizar_pedido_con_mercadopago(pedido)

    if pedido.estado_pago == "aprobado":
        request.session.pop("pedido_pago_reintento_id", None)

    elif pedido.estado_pago == "pendiente" and pedido_id:
        request.session["pedido_pago_reintento_id"] = pedido.id

    return render(
        request,
        "productos/compra_exitosa.html",
        {"pedido": pedido},
    )





@csrf_exempt
@require_POST
def webhook_mercadopago(request):
    secret = os.getenv("MERCADOPAGO_WEBHOOK_SECRET")
    access_token = os.getenv("MERCADOPAGO_ACCESS_TOKEN")

    if not secret or not access_token:
        return JsonResponse(
            {"error": "Configuración de Mercado Pago incompleta"},
            status=500,
        )

    # Obtener los datos utilizados para validar la firma.
    firma = request.headers.get("x-signature")
    request_id = request.headers.get("x-request-id")
    order_id = request.GET.get("data.id")

    print(
        "WEBHOOK: longitud del secreto =",
        len(secret),
        flush=True,
    )
    print(
        "WEBHOOK: formato de firma correcto =",
        bool(firma and "ts=" in firma and "v1=" in firma),
        flush=True,
    )

    print("WEBHOOK: firma presente =", bool(firma))
    print("WEBHOOK: request_id presente =", bool(request_id))
    print("WEBHOOK: order_id =", order_id)

    if not firma or not request_id or not order_id:
        return JsonResponse(
            {"error": "Faltan datos de la notificación"},
            status=400,
        )

    # Validar que la notificación provenga de Mercado Pago.
    try:
        WebhookSignatureValidator.validate(
            firma,
            request_id,
            order_id,
            secret,
            tolerance_seconds=300,
        )
        print("WEBHOOK: firma validada correctamente")


    except InvalidWebhookSignatureError as error:
        print(
            "WEBHOOK: motivo del rechazo =",
            error.reason.value,
            flush=True,
        )
        return JsonResponse(
            {"error": "Firma inválida"},
            status=401,
        )


    except Exception as error:
        print(
            "WEBHOOK: error al validar firma =",
            type(error).__name__,
        )
        return JsonResponse(
            {"error": "No se pudo validar la firma"},
            status=400,
        )

    # Consultar la orden directamente a Mercado Pago.
    try:
        respuesta = requests.get(
            f"https://api.mercadopago.com/v1/orders/{order_id}",
            headers={
                "Authorization": f"Bearer {access_token}",
            },
            timeout=20,
        )
    except requests.RequestException:
        return JsonResponse(
            {"error": "No se pudo consultar la orden"},
            status=503,
        )

    if respuesta.status_code != 200:
        print(
            "WEBHOOK: respuesta de consulta de orden =",
            respuesta.status_code,
        )
        print(
            "WEBHOOK: detalle de la API =",
            respuesta.text[:1000],
        )
        return JsonResponse(
            {"error": "No se pudo verificar la orden"},
            status=503 if respuesta.status_code >= 500 else 400,
        )


    try:
        orden = respuesta.json()
        if not isinstance(orden, dict):
            return JsonResponse(
                {"error": "Formato de orden inválido"},
                status=400,
            )

        # Verificar que la respuesta corresponde a la orden consultada.
        if str(orden.get("id", "")) != str(order_id):
            return JsonResponse(
                {"error": "El identificador de la orden no coincide"},
                status=400,
            )

        referencia = str(orden.get("external_reference", ""))
        importe = Decimal(str(orden.get("total_amount", "")))
        moneda = orden.get("currency")

    except (ValueError, TypeError, ArithmeticError):
        return JsonResponse(
            {"error": "Datos de orden inválidos"},
            status=400,
        )

    # La tienda solo acepta pagos en pesos argentinos.
    if moneda != "ARS":
        return JsonResponse(
            {"error": "La moneda de la orden no coincide"},
            status=400,
        )


    # Comprobar que la orden corresponde a un pedido de esta tienda.
    if not referencia.isdigit():
        return JsonResponse(
            {"error": "Referencia de pedido inválida"},
            status=400,
        )

    try:
        with transaction.atomic():
            pedido = Pedido.objects.select_for_update().get(
                pk=int(referencia)
            )

            if pedido.mercadopago_order_id != order_id:
                return JsonResponse(
                    {"error": "La orden no corresponde al pedido"},
                    status=400,
                )

            if importe != pedido.total:
                return JsonResponse(
                    {"error": "El importe no coincide"},
                    status=400,
                )

            # No confirmar pedidos cancelados ni cambiar su estado.
            if pedido.estado == "cancelado":
                return JsonResponse(
                    {"error": "El pedido está cancelado"},
                    status=409,
                )

            # Solo confirmar cuando Mercado Pago indique que
            # la orden fue procesada y el pago está acreditado.

            
            if (
                orden.get("status") == "processed"
                and orden.get("status_detail") == "accredited"
            ):
                
                transacciones = orden.get("transactions")
                if not isinstance(transacciones, dict):
                    return JsonResponse(
                        {"error": "Datos de transacciones inválidos"},
                        status=400,
                    )

                pagos = transacciones.get("payments")
               
                if (
                    not isinstance(pagos, list)
                    or len(pagos) != 1
                    or not isinstance(pagos[0], dict)
                    or not pagos[0].get("id")
                ):
                    return JsonResponse(
                        {"error": "La orden no informa un pago válido"},
                        status=400,
                    )


                if (
                    pagos[0].get("status") != "processed"
                    or pagos[0].get("status_detail") != "accredited"
                ):
                    return JsonResponse(
                        {"error": "El pago individual no está acreditado"},
                        status=400,
                    )



                try:
                    importe_pago = Decimal(str(pagos[0].get("amount")))
                except (InvalidOperation, TypeError, ValueError):
                    return JsonResponse(
                        {"error": "El importe del pago es inválido"},
                        status=400,
                    )

                if importe_pago != pedido.total:
                    return JsonResponse(
                        {"error": "El importe del pago no coincide"},
                        status=400,
                    )



                pago_id = str(pagos[0]["id"])

                # Una notificación repetida no debe cambiar
                # el identificador de un pago ya aprobado.
                if pedido.estado_pago == "aprobado":
                    if pedido.pago_id != pago_id:
                        return JsonResponse(
                            {"error": "El pago no coincide con el registrado"},
                            status=409,
                        )
                    return JsonResponse({"recibido": True}, status=200)

                pedido.estado_pago = "aprobado"
                pedido.estado = "confirmado"
                pedido.pago_id = pago_id

                pedido.save(
                    update_fields=[
                        "estado",
                        "estado_pago",
                        "pago_id",
                    ]
                )



    except Pedido.DoesNotExist:
        return JsonResponse(
            {"error": "Pedido inexistente"},
            status=404,
        )

    return JsonResponse({"recibido": True}, status=200)


