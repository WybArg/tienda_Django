# Data migration to safely migrate existing Prenda stock to VariantePrenda

from django.db import migrations


def migrar_stock_a_variante_unico(apps, schema_editor):
    Prenda = apps.get_model("productos", "Prenda")
    VariantePrenda = apps.get_model("productos", "VariantePrenda")

    for prenda in Prenda.objects.all().order_by("id"):
        # Idempotencia: evitar duplicar si ya tiene variantes
        if VariantePrenda.objects.filter(prenda=prenda).exists():
            continue

        stock_original = prenda.stock if prenda.stock and prenda.stock > 0 else 0
        disponible_variante = prenda.disponible if stock_original > 0 else False

        VariantePrenda.objects.create(
            prenda=prenda,
            talle="Único",
            color="",
            sku="",
            stock=stock_original,
            disponible=disponible_variante,
        )


def revertir_migracion_stock(apps, schema_editor):
    VariantePrenda = apps.get_model("productos", "VariantePrenda")
    # Al revertir, eliminar únicamente las variantes transitorias 'Único'
    VariantePrenda.objects.filter(talle="Único").delete()


class Migration(migrations.Migration):

    dependencies = [
        ("productos", "0009_detallepedido_talle_varianteprenda_and_more"),
    ]

    operations = [
        migrations.RunPython(
            migrar_stock_a_variante_unico,
            revertir_migracion_stock,
        ),
    ]
