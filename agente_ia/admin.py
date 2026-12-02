
from django.contrib import admin
from .models import (
    ConfiguracionAgente,
    Conversacion,
    Mensaje,
    Presupuesto,
    DetallePresupuesto,
)


@admin.register(ConfiguracionAgente)
class ConfiguracionAgenteAdmin(admin.ModelAdmin):

    list_display = (
        "nombre",
        "activo",
        "personalidad",
        "tono",
        "fecha_actualizacion",
    )

    list_filter = (
        "activo",
        "consultar_precios",
        "consultar_stock",
        "generar_presupuestos",
    )

    search_fields = ("nombre", "personalidad", "tono")

    readonly_fields = ("fecha_creacion", "fecha_actualizacion")

    fieldsets = (
        ("Información general", {
            "fields": ("nombre", "activo", "idioma")
        }),
        ("Comportamiento del agente", {
            "fields": (
                "personalidad",
                "tono",
                "instrucciones",
                "respuestas_breves",
            )
        }),
        ("Funcionalidades", {
            "fields": (
                "consultar_precios",
                "consultar_stock",
                "recomendar_productos",
                "generar_presupuestos",
                "derivar_humano",
            )
        }),
        ("Fechas", {
            "fields": ("fecha_creacion", "fecha_actualizacion")
        }),
    )

    def has_add_permission(self, request):
        return (
            not ConfiguracionAgente.objects.exists()
            and super().has_add_permission(request)
        )

    def has_delete_permission(self, request, obj=None):
        return False


class MensajeInline(admin.TabularInline):
    model = Mensaje
    extra = 0
    can_delete = False
    readonly_fields = ("tipo", "contenido", "fecha_creacion")


@admin.register(Conversacion)
class ConversacionAdmin(admin.ModelAdmin):

    list_display = (
        "identificador",
        "nombre_cliente",
        "email_cliente",
        "estado",
        "fecha_creacion",
        "fecha_actualizacion",
    )

    list_filter = ("estado", "fecha_creacion")

    search_fields = (
        "nombre_cliente",
        "email_cliente",
        "identificador",
    )

    readonly_fields = (
        "identificador",
        "session_key",
        "fecha_creacion",
        "fecha_actualizacion",
    )

    inlines = (MensajeInline,)

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Mensaje)
class MensajeAdmin(admin.ModelAdmin):

    list_display = ("conversacion", "tipo", "fecha_creacion")

    list_filter = ("tipo", "fecha_creacion")

    search_fields = (
        "contenido",
        "conversacion__nombre_cliente",
        "conversacion__email_cliente",
    )

    readonly_fields = (
        "conversacion",
        "tipo",
        "contenido",
        "fecha_creacion",
    )

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class DetallePresupuestoInline(admin.TabularInline):
    model = DetallePresupuesto
    extra = 1
    fields = (
        "prenda",
        "variante",
        "talle",
        "cantidad",
        "nombre_prenda",
        "precio_unitario",
    )
    readonly_fields = (
        "nombre_prenda",
        "precio_unitario",
    )


@admin.register(Presupuesto)
class PresupuestoAdmin(admin.ModelAdmin):

    list_display = (
        "id",
        "nombre_cliente",
        "email_cliente",
        "estado",
        "fecha_creacion",
        "mostrar_total",
    )

    list_filter = ("estado", "fecha_creacion")

    search_fields = (
        "nombre_cliente",
        "email_cliente",
    )

    readonly_fields = (
        "fecha_creacion",
        "mostrar_total",
    )

    inlines = (DetallePresupuestoInline,)

    fieldsets = (
        ("Datos del cliente", {
            "fields": (
                "conversacion",
                "nombre_cliente",
                "email_cliente",
            )
        }),
        ("Estado y vigencia", {
            "fields": (
                "estado",
                "fecha_vencimiento",
                "fecha_creacion",
            )
        }),
        ("Información económica", {
            "fields": ("mostrar_total",)
        }),
        ("Observaciones", {
            "fields": ("observaciones",)
        }),
    )

    @admin.display(description="Total")
    def mostrar_total(self, obj):
        if obj.pk:
            return f"$ {obj.total:,.2f}"
        return "$ 0,00"


@admin.register(DetallePresupuesto)
class DetallePresupuestoAdmin(admin.ModelAdmin):

    list_display = (
        "presupuesto",
        "nombre_prenda",
        "talle",
        "cantidad",
        "precio_unitario",
    )

    search_fields = (
        "nombre_prenda",
        "talle",
        "presupuesto__nombre_cliente",
    )

    readonly_fields = (
        "presupuesto",
        "prenda",
        "variante",
        "talle",
        "nombre_prenda",
        "cantidad",
        "precio_unitario",
    )

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
