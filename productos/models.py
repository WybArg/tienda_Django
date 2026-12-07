
from django.db import models



class Prenda(models.Model):
    class Categoria(models.TextChoices):
        REMERAS = "remeras", "Remeras"
        PANTALONES = "pantalones", "Pantalones"
        CAMPERAS = "camperas", "Camperas"
        BUZOS = "buzos", "Buzos"
        CALZADO = "calzado", "Calzado"
        ACCESORIOS = "accesorios", "Accesorios"
        OTROS = "otros", "Otros"

    nombre = models.CharField(max_length=100)
    descripcion = models.TextField()
    categoria = models.CharField(
        max_length=20,
        choices=Categoria.choices,
        default=Categoria.OTROS,
    )
    precio = models.DecimalField(max_digits=10, decimal_places=2)
    stock = models.IntegerField(default=0)
    disponible = models.BooleanField(default=True)
    imagen = models.ImageField(upload_to="prendas/", blank=True, null=True)

    def __str__(self):
        return self.nombre

    def actualizar_stock_total(self):
        """
        Sincroniza el stock total de la prenda como la suma
        del stock de todas sus variantes activas.
        """
        from django.db.models import Sum
        total_variantes = (
            self.variantes.filter(disponible=True).aggregate(total=Sum("stock"))["total"] or 0
        )
        if self.stock != total_variantes:
            self.stock = total_variantes
            self.save(update_fields=["stock"])
        return total_variantes


class ImagenPrenda(models.Model):
    """Fotografías adicionales (hasta 2) para la galería del producto."""

    prenda = models.ForeignKey(
        Prenda,
        on_delete=models.CASCADE,
        related_name="imagenes_adicionales",
    )
    imagen = models.ImageField(upload_to="prendas/galeria/")
    orden = models.PositiveSmallIntegerField(default=1)

    class Meta:
        ordering = ["orden", "id"]
        verbose_name = "Imagen adicional"
        verbose_name_plural = "Imágenes adicionales"

    def clean(self):
        from django.core.exceptions import ValidationError

        if self.prenda_id:
            existentes = self.prenda.imagenes_adicionales.exclude(pk=self.pk).count()
            if existentes >= 2:
                raise ValidationError(
                    "Cada producto puede tener como máximo 2 fotografías adicionales (3 en total)."
                )

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)

    def __str__(self):
        return f"Imagen {self.orden} de {self.prenda.nombre}"


class VariantePrenda(models.Model):
    prenda = models.ForeignKey(
        Prenda,
        on_delete=models.CASCADE,
        related_name="variantes",
        verbose_name="Prenda",
    )
    talle = models.CharField(
        "Talle / Medida",
        max_length=20,
        help_text="Ej: S, M, L, XL, 41, 42, Único",
    )
    color = models.CharField(
        "Color",
        max_length=50,
        blank=True,
        default="",
        help_text="Opcional. Preparado para futuras etapas.",
    )
    sku = models.CharField(
        "SKU / Código",
        max_length=50,
        blank=True,
        default="",
    )
    stock = models.PositiveIntegerField(
        "Stock disponible del talle",
        default=0,
    )
    disponible = models.BooleanField(
        "Disponible para la venta",
        default=True,
    )

    class Meta:
        verbose_name = "Variante de prenda"
        verbose_name_plural = "Variantes de prendas"
        unique_together = [("prenda", "talle", "color")]
        ordering = ["prenda", "talle"]

    def __str__(self):
        color_str = f" - Color {self.color}" if self.color else ""
        return f"{self.prenda.nombre} (Talle {self.talle}{color_str})"

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if self.prenda_id:
            self.prenda.actualizar_stock_total()

    def delete(self, *args, **kwargs):
        prenda = self.prenda
        super().delete(*args, **kwargs)
        if prenda:
            prenda.actualizar_stock_total()



class Pedido(models.Model):
    ESTADOS = [
        ("pendiente", "Pendiente"),
        ("confirmado", "Confirmado"),
        ("cancelado", "Cancelado"),
    ]

    nombre_cliente = models.CharField(max_length=100)
    email_cliente = models.EmailField()
    direccion = models.CharField(max_length=250)
    fecha = models.DateTimeField(auto_now_add=True)
    estado = models.CharField(
        max_length=20,
        choices=ESTADOS,
        default="pendiente",
    )
    total = models.DecimalField(max_digits=10, decimal_places=2)

    
    estado_pago = models.CharField(
        max_length=20,
        choices=[
            ("pendiente", "Pendiente"),
            ("aprobado", "Aprobado"),
            ("rechazado", "Rechazado"),
        ],
        default="pendiente",
    )
    pago_id = models.CharField(
        max_length=100,
        blank=True,
        default="",
    )

    mercadopago_order_id = models.CharField(
    max_length=100,
    blank=True,
    default="",
    )

    mercadopago_idempotency_key = models.CharField(
    max_length=36,
    blank=True,
    default="",
    )

    mercadopago_return_url = models.URLField(
    blank=True,
    default="",
    )


    def __str__(self):
        return f"Pedido #{self.id} - {self.nombre_cliente}"


class DetallePedido(models.Model):
    pedido = models.ForeignKey(
        Pedido,
        on_delete=models.CASCADE,
        related_name="detalles",
    )
    prenda = models.ForeignKey(
        Prenda,
        on_delete=models.PROTECT,
    )
    variante = models.ForeignKey(
        VariantePrenda,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="detalles_pedido",
        verbose_name="Variante de talle",
    )
    talle = models.CharField(
        "Talle",
        max_length=20,
        blank=True,
        default="",
        help_text="Snapshot inmutable del talle al momento de la compra.",
    )
    nombre_prenda = models.CharField(max_length=100)
    precio_unitario = models.DecimalField(max_digits=10, decimal_places=2)
    cantidad = models.PositiveIntegerField()
    subtotal = models.DecimalField(max_digits=10, decimal_places=2)

    def __str__(self):
        talle_str = f" (Talle {self.talle})" if self.talle else ""
        return f"{self.nombre_prenda}{talle_str} x {self.cantidad}"
