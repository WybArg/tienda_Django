from django.contrib import admin
from .models import Prenda, Pedido, DetallePedido
from django.db import transaction
from django.core.exceptions import ValidationError


@admin.register(Prenda)
class PrendaAdmin(admin.ModelAdmin):
    list_display = (
        "nombre",
        "categoria",
        "precio",
        "stock",
        "disponible",
    )

    list_filter = ("categoria", "disponible")
    search_fields = ("nombre", "descripcion")
    list_editable = ("precio", "stock", "disponible")
    list_display_links = ("nombre",)
    list_per_page = 25
    ordering = ("nombre",)


class DetallePedidoInline(admin.TabularInline):
    model = DetallePedido
    extra = 0
    can_delete = False
    show_change_link = False

    readonly_fields = (
        "prenda",
        "nombre_prenda",
        "precio_unitario",
        "cantidad",
        "subtotal",
    )



@admin.register(Pedido)
class PedidoAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "nombre_cliente",
        "email_cliente",
        "fecha",
        "estado",
        "total",
    )

    list_filter = ("estado", "fecha")
    search_fields = (
        "nombre_cliente",
        "email_cliente",
        "direccion",
    )

    readonly_fields = (
        "fecha",
        "nombre_cliente",
        "email_cliente",
        "direccion",
        "total",
    )

    inlines = [DetallePedidoInline]
    ordering = ("-fecha",)
    date_hierarchy = "fecha"
    list_per_page = 25

    actions = ("marcar_confirmados", "marcar_cancelados")

    def save_model(self, request, obj, form, change):
        with transaction.atomic():
            if change:
                pedido_actual = (
                    Pedido.objects.select_for_update()
                    .get(pk=obj.pk)
                )

                # Un pedido cancelado no se reactiva automáticamente.
                if pedido_actual.estado == "cancelado":
                    if obj.estado != "cancelado":
                        raise ValidationError(
                            "Un pedido cancelado no se puede reactivar "
                            "desde el administrador."
                        )

                # Reponer stock solamente al cancelar por primera vez.
                if (
                    pedido_actual.estado != "cancelado"
                    and obj.estado == "cancelado"
                ):
                    detalles = list(
                        DetallePedido.objects.filter(
                            pedido_id=obj.pk
                        ).order_by("prenda_id")
                    )

                    cantidades_por_prenda = {}

                    for detalle in detalles:
                        cantidades_por_prenda[detalle.prenda_id] = (
                            cantidades_por_prenda.get(
                                detalle.prenda_id, 0
                            )
                            + detalle.cantidad
                        )

                    prendas = (
                        Prenda.objects.select_for_update()
                        .filter(
                            id__in=cantidades_por_prenda.keys()
                        )
                        .order_by("id")
                    )

                    prendas_encontradas = {
                        prenda.id: prenda for prenda in prendas
                    }

                    if len(prendas_encontradas) != len(
                        cantidades_por_prenda
                    ):
                        raise ValidationError(
                            "No se encontraron todas las prendas "
                            "del pedido. No se modificó el stock."
                        )

                    for prenda_id, cantidad in (
                        cantidades_por_prenda.items()
                    ):
                        prenda = prendas_encontradas[prenda_id]
                        prenda.stock += cantidad
                        prenda.save(update_fields=["stock"])

            super().save_model(request, obj, form, change)

    @admin.action(
        description="Marcar pedidos seleccionados como confirmados"
    )
    def marcar_confirmados(self, request, queryset):
        cantidad = 0

        for pedido in queryset.exclude(
            estado__in=("confirmado", "cancelado")
        ).order_by("id"):
            pedido.estado = "confirmado"
            self.save_model(request, pedido, None, True)
            cantidad += 1

        self.message_user(
            request,
            f"{cantidad} pedido(s) marcado(s) como confirmados.",
        )

    @admin.action(
        description="Marcar pedidos seleccionados como cancelados"
    )
    def marcar_cancelados(self, request, queryset):
        cantidad = 0

        for pedido in queryset.exclude(
            estado="cancelado"
        ).order_by("id"):
            pedido.estado = "cancelado"
            self.save_model(request, pedido, None, True)
            cantidad += 1

        self.message_user(
            request,
            f"{cantidad} pedido(s) cancelado(s). "
            "El stock de sus prendas fue repuesto.",
        )



@admin.register(DetallePedido)
class DetallePedidoAdmin(admin.ModelAdmin):
    list_display = (
        "pedido",
        "nombre_prenda",
        "precio_unitario",
        "cantidad",
        "subtotal",
    )

    search_fields = (
        "nombre_prenda",
        "pedido__nombre_cliente",
        "pedido__email_cliente",
    )

    list_per_page = 25

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
