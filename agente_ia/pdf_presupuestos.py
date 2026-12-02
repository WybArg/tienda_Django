
from io import BytesIO
from decimal import Decimal
from xml.sax.saxutils import escape

from django.utils import timezone

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    SimpleDocTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)


def formatear_importe(valor):
    """
    Formatea importes con notación argentina.
    Ejemplo: 70000.00 -> $70.000,00
    """
    valor = Decimal(valor)
    importe = f"{valor:,.2f}"
    importe = importe.replace(",", "X").replace(".", ",").replace("X", ".")
    return f"${importe}"


def generar_pdf_presupuesto(presupuesto):
    """
    Genera un PDF a partir de un presupuesto existente.
    Utiliza los precios históricos guardados en sus detalles.
    No modifica el presupuesto ni el stock.
    """

    buffer = BytesIO()

    documento = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        rightMargin=20 * mm,
        leftMargin=20 * mm,
        topMargin=20 * mm,
        bottomMargin=20 * mm,
        title=f"Presupuesto #{presupuesto.id}",
        author="Tienda",
    )

    estilos = getSampleStyleSheet()

    titulo = ParagraphStyle(
        "TituloPresupuesto",
        parent=estilos["Title"],
        fontSize=20,
        alignment=TA_CENTER,
        textColor=colors.HexColor("#222222"),
        spaceAfter=15,
    )

    subtitulo = ParagraphStyle(
        "SubtituloPresupuesto",
        parent=estilos["Heading2"],
        fontSize=12,
        textColor=colors.HexColor("#333333"),
        spaceBefore=12,
        spaceAfter=8,
    )

    texto = ParagraphStyle(
        "TextoPresupuesto",
        parent=estilos["Normal"],
        fontSize=9,
        leading=14,
    )

    texto_centro = ParagraphStyle(
        "TextoCentroPresupuesto",
        parent=texto,
        alignment=TA_CENTER,
    )

    texto_derecha = ParagraphStyle(
        "TextoDerechaPresupuesto",
        parent=texto,
        alignment=TA_RIGHT,
    )

    contenido = []

    contenido.append(
        Paragraph("PRESUPUESTO", titulo)
    )

    contenido.append(
        Paragraph(
            f"<b>Número:</b> #{presupuesto.id}",
            texto,
        )
    )

    fecha = timezone.localtime(
        presupuesto.fecha_creacion
    ).strftime("%d/%m/%Y %H:%M")

    contenido.append(
        Paragraph(
            f"<b>Fecha de emisión:</b> {fecha}",
            texto,
        )
    )

    contenido.append(Spacer(1, 8 * mm))

    contenido.append(
        Paragraph("DATOS DEL CLIENTE", subtitulo)
    )

    contenido.append(
        Paragraph(
            f"<b>Nombre:</b> {escape(presupuesto.nombre_cliente)}",
            texto,
        )
    )

    if presupuesto.email_cliente:
        contenido.append(
            Paragraph(
                f"<b>Correo:</b> {escape(presupuesto.email_cliente)}",
                texto,
            )
        )

    contenido.append(Spacer(1, 5 * mm))

    contenido.append(
        Paragraph("DETALLE DEL PRESUPUESTO", subtitulo)
    )

    filas = [
        [
            "Producto",
            "Talle",
            "Cantidad",
            "Precio unitario",
            "Subtotal",
        ]
    ]

    detalles = presupuesto.detalles.all()

    for detalle in detalles:
        talle_str = (detalle.talle or "").strip()
        color_str = ""
        if detalle.variante and detalle.variante.color:
            color_str = detalle.variante.color.strip()

        if not talle_str or talle_str.lower() in ("único", "unico"):
            talle_display = "-"
        else:
            if color_str:
                talle_display = f"{talle_str} ({color_str})"
            else:
                talle_display = talle_str

        filas.append(
            [
                Paragraph(escape(detalle.nombre_prenda), texto),
                Paragraph(escape(talle_display), texto_centro),
                str(detalle.cantidad),
                formatear_importe(detalle.precio_unitario),
                formatear_importe(detalle.subtotal),
            ]
        )

    tabla = Table(
        filas,
        colWidths=[
            60 * mm,
            25 * mm,
            18 * mm,
            32 * mm,
            35 * mm,
        ],
        repeatRows=1,
    )

    tabla.setStyle(
        TableStyle(
            [
                (
                    "BACKGROUND",
                    (0, 0),
                    (-1, 0),
                    colors.HexColor("#333333"),
                ),
                (
                    "TEXTCOLOR",
                    (0, 0),
                    (-1, 0),
                    colors.white,
                ),
                (
                    "FONTNAME",
                    (0, 0),
                    (-1, 0),
                    "Helvetica-Bold",
                ),
                (
                    "FONTSIZE",
                    (0, 0),
                    (-1, -1),
                    8,
                ),
                (
                    "ALIGN",
                    (1, 1),
                    (1, -1),
                    "CENTER",
                ),
                (
                    "ALIGN",
                    (2, 1),
                    (-1, -1),
                    "RIGHT",
                ),
                (
                    "VALIGN",
                    (0, 0),
                    (-1, -1),
                    "MIDDLE",
                ),
                (
                    "GRID",
                    (0, 0),
                    (-1, -1),
                    0.5,
                    colors.HexColor("#CCCCCC"),
                ),
                (
                    "TOPPADDING",
                    (0, 0),
                    (-1, -1),
                    8,
                ),
                (
                    "BOTTOMPADDING",
                    (0, 0),
                    (-1, -1),
                    8,
                ),
            ]
        )
    )

    contenido.append(tabla)
    contenido.append(Spacer(1, 8 * mm))

    contenido.append(
        Paragraph(
            f"<b>TOTAL: {formatear_importe(presupuesto.total)}</b>",
            texto_derecha,
        )
    )

    contenido.append(Spacer(1, 5 * mm))

    contenido.append(
        Paragraph(
            f"<b>Estado:</b> {escape(presupuesto.get_estado_display())}",
            texto,
        )
    )

    if presupuesto.fecha_vencimiento:
        vencimiento = presupuesto.fecha_vencimiento.strftime(
            "%d/%m/%Y"
        )

        contenido.append(
            Paragraph(
                f"<b>Válido hasta:</b> {vencimiento}",
                texto,
            )
        )

    if presupuesto.observaciones:
        contenido.append(Spacer(1, 5 * mm))
        contenido.append(
            Paragraph("OBSERVACIONES", subtitulo)
        )
        contenido.append(
            Paragraph(
                escape(presupuesto.observaciones),
                texto,
            )
        )

    documento.build(contenido)

    buffer.seek(0)

    return buffer.getvalue()
