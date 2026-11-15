
from django.urls import path
from . import views

urlpatterns = [
    path("", views.lista_prendas, name="lista_prendas"),

    path(
        "producto/<int:id>/",
        views.detalle_prenda,
        name="detalle_prenda",
    ),

    path("carrito/",
        views.ver_carrito,
        name="ver_carrito"
    ),

    path(
        "carrito/agregar/<int:id>/",
        views.agregar_carrito,
        name="agregar_carrito",
    ),
    path(
        "carrito/eliminar/<int:id>/",
        views.eliminar_del_carrito,
        name="eliminar_del_carrito",
    ),
    path(
        "carrito/actualizar/<int:id>/",
        views.actualizar_cantidad,
        name="actualizar_cantidad",
    ),

    path(
        "compra/reintentar-pago/",
        views.reintentar_pago,
        name="reintentar_pago",
    ),

    path(
        "compra/confirmar/",
        views.confirmar_compra,
        name="confirmar_compra",
    ),
    path(
        "compra/exitosa/",
        views.compra_exitosa,
        name="compra_exitosa",
    ),

    path(
    "mercadopago/webhook/",
    views.webhook_mercadopago,
    name="webhook_mercadopago",
    ),

    
]
