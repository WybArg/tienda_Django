import uuid
from django.db import models

from decimal import Decimal


class ConfiguracionAgente(models.Model):

    nombre = models.CharField(
        "Nombre del agente",
        max_length=100,
        default="Asistente de la tienda",
    )

    activo = models.BooleanField(
        "Agente activo",
        default=True,
    )

    personalidad = models.CharField(
        "Personalidad",
        max_length=150,
        default="Amable y profesional",
    )

    tono = models.CharField(
        "Tono de comunicación",
        max_length=150,
        default="Comercial y cordial",
    )

    idioma = models.CharField(
        "Idioma",
        max_length=50,
        default="Español",
    )

    instrucciones = models.TextField(
        "Instrucciones personalizadas",
        blank=True,
        default=(
            "Sos el asistente comercial de nuestra tienda de ropa. "
            "Ayudá a los clientes a encontrar productos y preparar "
            "presupuestos. Nunca inventes precios ni disponibilidad."
        ),
    )

    respuestas_breves = models.BooleanField(
        "Utilizar respuestas breves",
        default=True,
    )

    consultar_precios = models.BooleanField(
        "Permitir consultar precios",
        default=True,
    )

    consultar_stock = models.BooleanField(
        "Permitir consultar stock",
        default=True,
    )

    recomendar_productos = models.BooleanField(
        "Permitir recomendar productos",
        default=True,
    )

    generar_presupuestos = models.BooleanField(
        "Permitir generar presupuestos",
        default=True,
    )

    derivar_humano = models.BooleanField(
        "Permitir derivar a atención humana",
        default=True,
    )

    fecha_creacion = models.DateTimeField(
        "Fecha de creación",
        auto_now_add=True,
    )

    fecha_actualizacion = models.DateTimeField(
        "Última actualización",
        auto_now=True,
    )

    def __str__(self):
        return self.nombre

    class Meta:
        verbose_name = "Configuración del agente"
        verbose_name_plural = "Configuración del agente"



class Conversacion(models.Model):

    ESTADOS = [
        ("abierta", "Abierta"),
        ("cerrada", "Cerrada"),
    ]

    identificador = models.UUIDField(
        "Identificador",
        default=uuid.uuid4,
        unique=True,
        editable=False,
    )

    session_key = models.CharField(
        "Sesión del cliente",
        max_length=100,
        blank=True,
    )

    nombre_cliente = models.CharField(
        "Nombre del cliente",
        max_length=150,
        blank=True,
    )

    email_cliente = models.EmailField(
        "Correo electrónico",
        blank=True,
    )

    datos_presupuesto_pendiente = models.JSONField(
        "Datos del presupuesto pendiente",
        default=dict,
        blank=True,
    )

    estado = models.CharField(
        "Estado",
        max_length=20,
        choices=ESTADOS,
        default="abierta",
    )

    fecha_creacion = models.DateTimeField(
        "Fecha de creación",
        auto_now_add=True,
    )

    fecha_actualizacion = models.DateTimeField(
        "Última actividad",
        auto_now=True,
    )

    def __str__(self):
        return f"Conversación {self.identificador}"

    class Meta:
        verbose_name = "Conversación"
        verbose_name_plural = "Conversaciones"
        ordering = ["-fecha_actualizacion"]


class Mensaje(models.Model):

    TIPOS = [
        ("cliente", "Cliente"),
        ("agente", "Agente"),
    ]

    conversacion = models.ForeignKey(
        Conversacion,
        on_delete=models.CASCADE,
        related_name="mensajes",
        verbose_name="Conversación",
    )

    tipo = models.CharField(
        "Emisor",
        max_length=20,
        choices=TIPOS,
    )

    contenido = models.TextField(
        "Contenido del mensaje",
    )

    fecha_creacion = models.DateTimeField(
        "Fecha de creación",
        auto_now_add=True,
    )

    def __str__(self):
        return f"{self.get_tipo_display()} - {self.fecha_creacion}"

    class Meta:
        verbose_name = "Mensaje"
        verbose_name_plural = "Mensajes"
        ordering = ["fecha_creacion"]




class Presupuesto(models.Model):

    ESTADOS = [
        ("borrador", "Borrador"),
        ("enviado", "Enviado"),
        ("aceptado", "Aceptado"),
        ("rechazado", "Rechazado"),
        ("vencido", "Vencido"),
    ]

    conversacion = models.ForeignKey(
        Conversacion,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="presupuestos",
        verbose_name="Conversación",
    )

    nombre_cliente = models.CharField(
        "Nombre del cliente",
        max_length=150,
    )

    email_cliente = models.EmailField(
        "Correo electrónico",
        blank=True,
    )

    estado = models.CharField(
        "Estado",
        max_length=20,
        choices=ESTADOS,
        default="borrador",
    )

    fecha_creacion = models.DateTimeField(
        "Fecha de creación",
        auto_now_add=True,
    )

    fecha_vencimiento = models.DateField(
        "Fecha de vencimiento",
        null=True,
        blank=True,
    )

    observaciones = models.TextField(
        "Observaciones",
        blank=True,
    )

    def __str__(self):
        return f"Presupuesto #{self.id} - {self.nombre_cliente}"

    @property
    def total(self):
        return sum(
            (detalle.subtotal for detalle in self.detalles.all()),
            Decimal("0.00"),
        )

    class Meta:
        verbose_name = "Presupuesto"
        verbose_name_plural = "Presupuestos"
        ordering = ["-fecha_creacion"]


class DetallePresupuesto(models.Model):

    presupuesto = models.ForeignKey(
        Presupuesto,
        on_delete=models.CASCADE,
        related_name="detalles",
        verbose_name="Presupuesto",
    )

    prenda = models.ForeignKey(
        "productos.Prenda",
        on_delete=models.PROTECT,
        verbose_name="Producto",
    )

    variante = models.ForeignKey(
        "productos.VariantePrenda",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="detalles_presupuesto",
        verbose_name="Variante de talle",
    )

    talle = models.CharField(
        "Talle",
        max_length=20,
        blank=True,
        default="",
        help_text="Snapshot inmutable del talle al momento de la cotización.",
    )

    nombre_prenda = models.CharField(
        "Nombre del producto",
        max_length=150,
    )

    cantidad = models.PositiveIntegerField(
        "Cantidad",
    )

    precio_unitario = models.DecimalField(
        "Precio unitario",
        max_digits=10,
        decimal_places=2,
    )

    def save(self, *args, **kwargs):
        if not self.pk:
            self.nombre_prenda = self.prenda.nombre
            self.precio_unitario = self.prenda.precio
            if self.variante and not self.talle:
                self.talle = self.variante.talle

        super().save(*args, **kwargs)

    @property
    def subtotal(self):
        return self.precio_unitario * self.cantidad

    def __str__(self):
        talle_str = f" (Talle {self.talle})" if self.talle else ""
        return f"{self.nombre_prenda}{talle_str} x {self.cantidad}"

    class Meta:
        verbose_name = "Detalle del presupuesto"
        verbose_name_plural = "Detalles de presupuestos"


class VerificacionEmailPresupuesto(models.Model):

    email = models.EmailField(
        "Correo electrónico",
    )

    session_key = models.CharField(
        "Sesión del cliente",
        max_length=100,
    )

    codigo_hash = models.CharField(
        "Código de verificación protegido",
        max_length=128,
    )

    fecha_creacion = models.DateTimeField(
        "Fecha de creación",
        auto_now_add=True,
    )

    fecha_expiracion = models.DateTimeField(
        "Fecha de expiración",
    )

    intentos = models.PositiveSmallIntegerField(
        "Intentos realizados",
        default=0,
    )

    usado = models.BooleanField(
        "Código utilizado",
        default=False,
    )

    verificado = models.BooleanField(
        "Correo verificado",
        default=False,
    )

    class Meta:
        verbose_name = "Verificación de correo"
        verbose_name_plural = "Verificaciones de correo"
        ordering = ["-fecha_creacion"]

    def __str__(self):
        return f"Verificación de {self.email}"