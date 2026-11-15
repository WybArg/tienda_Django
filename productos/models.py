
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
    nombre_prenda = models.CharField(max_length=100)
    precio_unitario = models.DecimalField(max_digits=10, decimal_places=2)
    cantidad = models.PositiveIntegerField()
    subtotal = models.DecimalField(max_digits=10, decimal_places=2)

    def __str__(self):
        return f"{self.nombre_prenda} x {self.cantidad}"
