from django.contrib import admin
from .models import Prenda, Pedido, DetallePedido, VariantePrenda, ImagenPrenda


class ImagenPrendaInline(admin.TabularInline):
    model = ImagenPrenda
    extra = 1
    max_num = 2
    fields = ("imagen", "orden")
from django.db import transaction
from django.core.exceptions import ValidationError


class VariantePrendaInline(admin.TabularInline):
    model = VariantePrenda
    extra = 1
    fields = ("talle", "color", "stock", "disponible", "sku")


@admin.register(Prenda)
class PrendaAdmin(admin.ModelAdmin):
    list_display = (
        "nombre",
        "categoria",
        "precio",
        "stock",
        "disponible",
        "resumen_talles",
    )

    list_filter = ("categoria", "disponible")
    search_fields = ("nombre", "descripcion")
    list_editable = ("precio", "disponible")
    list_display_links = ("nombre",)
    readonly_fields = ("stock",)
    list_per_page = 25
    ordering = ("nombre",)
    inlines = [VariantePrendaInline, ImagenPrendaInline]

    def resumen_talles(self, obj):
        variantes = obj.variantes.filter(disponible=True)
        if not variantes.exists():
            return "Sin variantes activas"
        return ", ".join([f"{v.talle} ({v.stock})" for v in variantes])

    resumen_talles.short_description = "Talles y Stock"

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        form.instance.actualizar_stock_total()


@admin.register(VariantePrenda)
class VariantePrendaAdmin(admin.ModelAdmin):
    list_display = ("prenda", "talle", "color", "stock", "disponible", "sku")
    list_filter = ("disponible", "talle", "prenda__categoria")
    search_fields = ("prenda__nombre", "talle", "sku")
    list_editable = ("stock", "disponible")
    ordering = ("prenda", "talle")
    list_per_page = 25


class DetallePedidoInline(admin.TabularInline):
    model = DetallePedido
    extra = 0
    can_delete = False
    show_change_link = False

    readonly_fields = (
        "prenda",
        "variante",
        "talle",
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
                    from .views import _restaurar_stock_pedido
                    _restaurar_stock_pedido(pedido_actual)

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
        "talle",
        "precio_unitario",
        "cantidad",
        "subtotal",
    )

    search_fields = (
        "nombre_prenda",
        "talle",
        "pedido__nombre_cliente",
        "pedido__email_cliente",
    )

    list_per_page = 25

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
