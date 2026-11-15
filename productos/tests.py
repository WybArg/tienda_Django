
import secrets
from decimal import Decimal
from unittest.mock import Mock, patch

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.middleware import SessionMiddleware
from django.test import RequestFactory, TestCase
from django.urls import reverse

from .admin import PedidoAdmin
from .models import Prenda, Pedido, DetallePedido
from mercadopago.webhook import InvalidWebhookSignatureError
from mercadopago.webhook.validator import SignatureFailureReason
from mercadopago.webhook import WebhookSignatureValidator
import requests



class TiendaTests(TestCase):
    def setUp(self):
        self.prenda = Prenda.objects.create(
            nombre="Remera de prueba",
            descripcion="Remera creada para las pruebas automáticas.",
            categoria=Prenda.Categoria.REMERAS,
            precio=Decimal("15000.00"),
            stock=5,
            disponible=True,
        )

    def test_catalogo_se_muestra_correctamente(self):
        respuesta = self.client.get(reverse("lista_prendas"))

        self.assertEqual(respuesta.status_code, 200)
        self.assertContains(respuesta, "Remera de prueba")

    def test_detalle_de_prenda_se_muestra(self):
        respuesta = self.client.get(
            reverse("detalle_prenda", args=[self.prenda.id])
        )

        self.assertEqual(respuesta.status_code, 200)
        self.assertContains(respuesta, "Remera de prueba")
        self.assertContains(respuesta, "15000")

    def test_carrito_se_muestra(self):
        respuesta = self.client.get(reverse("ver_carrito"))

        self.assertEqual(respuesta.status_code, 200)

    def test_agregar_dos_unidades_al_carrito(self):
        respuesta = self.client.post(
            reverse("agregar_carrito", args=[self.prenda.id]),
            {"cantidad": 2},
        )

        self.assertEqual(respuesta.status_code, 302)

        carrito = self.client.session.get("carrito", {})

        self.assertEqual(carrito.get(str(self.prenda.id)), 2)

    def test_actualizar_cantidad_del_carrito(self):
        session = self.client.session
        session["carrito"] = {str(self.prenda.id): 1}
        session.save()

        respuesta = self.client.post(
            reverse("actualizar_cantidad", args=[self.prenda.id]),
            {"cantidad": 3},
        )

        self.assertEqual(respuesta.status_code, 302)

        carrito = self.client.session.get("carrito", {})

        self.assertEqual(carrito.get(str(self.prenda.id)), 3)

    def test_no_permite_superar_el_stock(self):
        session = self.client.session
        session["carrito"] = {str(self.prenda.id): 1}
        session.save()

        respuesta = self.client.post(
            reverse("actualizar_cantidad", args=[self.prenda.id]),
            {"cantidad": 6},
        )

        self.assertEqual(respuesta.status_code, 302)

        carrito = self.client.session.get("carrito", {})

        self.assertEqual(carrito.get(str(self.prenda.id)), 1)

    def test_no_permite_cantidad_cero(self):
        session = self.client.session
        session["carrito"] = {str(self.prenda.id): 1}
        session.save()

        respuesta = self.client.post(
            reverse("actualizar_cantidad", args=[self.prenda.id]),
            {"cantidad": 0},
        )

        self.assertEqual(respuesta.status_code, 302)

        carrito = self.client.session.get("carrito", {})

        self.assertEqual(carrito.get(str(self.prenda.id)), 1)



class CheckoutTests(TestCase):
    def setUp(self):
        self.prenda = Prenda.objects.create(
            nombre="Campera de prueba",
            descripcion="Campera para pruebas de checkout.",
            categoria=Prenda.Categoria.CAMPERAS,
            precio=Decimal("20000.00"),
            stock=5,
            disponible=True,
        )

        session = self.client.session
        session["carrito"] = {str(self.prenda.id): 2}
        session.save()

        # Obtener un token válido mediante la pantalla de confirmación.
        respuesta = self.client.get(reverse("confirmar_compra"))
        self.assertEqual(respuesta.status_code, 200)

        self.token = self.client.session["checkout_token"]

    def datos_compra(self):
        return {
            "nombre_cliente": "Cliente de prueba",
            "email_cliente": "cliente@example.com",
            "direccion": "Calle de prueba 123",
            "checkout_token": self.token,
        }

    
    def test_compra_crea_pedido_y_detalle(self):
        checkout_url = "https://www.mercadopago.com/checkout/test"

        with patch(
            "productos.views.crear_orden_mercadopago",
            return_value={
                "id": "orden_prueba_123",
                "checkout_url": checkout_url,
            },
        ):
            respuesta = self.client.post(
                reverse("confirmar_compra"),
                self.datos_compra(),
            )

        self.assertEqual(respuesta.status_code, 302)
        self.assertEqual(respuesta["Location"], checkout_url)

        pedido = Pedido.objects.get()

        self.assertEqual(pedido.nombre_cliente, "Cliente de prueba")
        self.assertEqual(pedido.email_cliente, "cliente@example.com")
        self.assertEqual(pedido.total, Decimal("40000.00"))
        self.assertEqual(
            pedido.mercadopago_order_id,
            "orden_prueba_123",
        )
        self.assertEqual(pedido.estado, "pendiente")
        self.assertEqual(pedido.estado_pago, "pendiente")

        detalle = DetallePedido.objects.get(pedido=pedido)

        self.assertEqual(detalle.prenda, self.prenda)
        self.assertEqual(detalle.cantidad, 2)
        self.assertEqual(detalle.precio_unitario, Decimal("20000.00"))
        self.assertEqual(detalle.subtotal, Decimal("40000.00"))

        self.prenda.refresh_from_db()
        self.assertEqual(self.prenda.stock, 3)

        self.assertEqual(self.client.session.get("carrito"), {})
        self.assertNotIn("checkout_token", self.client.session)


    def test_compra_con_error_mercadopago_conserva_pedido(self):
        with patch(
            "productos.views.crear_orden_mercadopago",
            side_effect=RuntimeError("Error simulado"),
        ):
            respuesta = self.client.post(
                reverse("confirmar_compra"),
                self.datos_compra(),
            )

        self.assertEqual(respuesta.status_code, 302)
        self.assertEqual(
            respuesta["Location"],
            reverse("compra_exitosa"),
        )

        pedido = Pedido.objects.get()

        self.assertEqual(pedido.nombre_cliente, "Cliente de prueba")
        self.assertEqual(pedido.email_cliente, "cliente@example.com")
        self.assertEqual(pedido.total, Decimal("40000.00"))
        self.assertEqual(pedido.estado, "pendiente")
        self.assertEqual(pedido.estado_pago, "pendiente")
        self.assertFalse(pedido.mercadopago_order_id)

        detalle = DetallePedido.objects.get(pedido=pedido)
        self.assertEqual(detalle.cantidad, 2)
        self.assertEqual(detalle.subtotal, Decimal("40000.00"))

        self.prenda.refresh_from_db()
        self.assertEqual(self.prenda.stock, 3)

        self.assertEqual(self.client.session.get("carrito"), {})
        self.assertNotIn("checkout_token", self.client.session)
        self.assertEqual(
            self.client.session.get("pedido_pago_id"),
            pedido.id,
        )
        self.assertEqual(
            self.client.session.get("pedido_pago_reintento_id"),
            pedido.id,
        )


    
    def test_token_usado_no_permite_repetir_compra(self):
        with patch(
            "productos.views.crear_orden_mercadopago",
            return_value={
                "id": "orden_prueba_456",
                "checkout_url": (
                    "https://www.mercadopago.com/checkout/test"
                ),
            },
        ):
            respuesta = self.client.post(
                reverse("confirmar_compra"),
                self.datos_compra(),
            )

        self.assertEqual(respuesta.status_code, 302)

        # Reutilizar el token anterior no debe crear otro pedido.
        respuesta_repetida = self.client.post(
            reverse("confirmar_compra"),
            self.datos_compra(),
        )
        self.assertEqual(respuesta_repetida.status_code, 302)

        self.assertEqual(Pedido.objects.count(), 1)

        self.prenda.refresh_from_db()
        self.assertEqual(self.prenda.stock, 3)


    def test_no_compra_si_el_stock_es_insuficiente(self):
        session = self.client.session
        session["carrito"] = {str(self.prenda.id): 6}
        session.save()

        respuesta = self.client.post(
            reverse("confirmar_compra"),
            self.datos_compra(),
        )

        self.assertEqual(respuesta.status_code, 302)
        self.assertEqual(Pedido.objects.count(), 0)
        self.assertEqual(DetallePedido.objects.count(), 0)

        self.prenda.refresh_from_db()
        self.assertEqual(self.prenda.stock, 5)

    def test_no_compra_con_email_invalido(self):
        datos = self.datos_compra()
        datos["email_cliente"] = "correo-invalido"

        respuesta = self.client.post(
            reverse("confirmar_compra"),
            datos,
        )

        self.assertEqual(respuesta.status_code, 302)
        self.assertEqual(Pedido.objects.count(), 0)

        self.prenda.refresh_from_db()
        self.assertEqual(self.prenda.stock, 5)

    def test_no_compra_con_token_invalido(self):
        datos = self.datos_compra()
        datos["checkout_token"] = secrets.token_urlsafe(32)

        respuesta = self.client.post(
            reverse("confirmar_compra"),
            datos,
        )

        self.assertEqual(respuesta.status_code, 302)
        self.assertEqual(Pedido.objects.count(), 0)

        self.prenda.refresh_from_db()
        self.assertEqual(self.prenda.stock, 5)

    
    def test_pagina_retorno_muestra_pedido_pendiente(self):
        pedido = Pedido.objects.create(
            nombre_cliente="Cliente de prueba",
            email_cliente="cliente@example.com",
            direccion="Calle de prueba 123",
            total=Decimal("40000.00"),
            estado="pendiente",
            estado_pago="pendiente",
            mercadopago_order_id="orden_retorno_prueba",
        )

        session = self.client.session
        session["pedido_pago_id"] = pedido.id
        session.save()

        respuesta = self.client.get(reverse("compra_exitosa"))

        self.assertEqual(respuesta.status_code, 200)
        self.assertContains(respuesta, "Tu pedido está pendiente")
        self.assertContains(respuesta, f"#{pedido.id}")
        self.assertNotContains(respuesta, "PAGO APROBADO")


    def test_reintentar_pago_reutiliza_pedido_y_no_descuenta_stock(self):
        pedido = Pedido.objects.create(
            nombre_cliente="Cliente de prueba",
            email_cliente="cliente@example.com",
            direccion="Calle de prueba 123",
            total=Decimal("40000.00"),
            estado="pendiente",
            estado_pago="pendiente",
            mercadopago_idempotency_key=(
                "12345678-1234-5678-1234-567812345678"
            ),
            mercadopago_return_url=(
                "http://testserver/compra/exitosa/"
            ),
        )

        DetallePedido.objects.create(
            pedido=pedido,
            prenda=self.prenda,
            nombre_prenda=self.prenda.nombre,
            precio_unitario=Decimal("20000.00"),
            cantidad=2,
            subtotal=Decimal("40000.00"),
        )

        stock_original = self.prenda.stock
        clave_original = pedido.mercadopago_idempotency_key

        session = self.client.session
        session["pedido_pago_reintento_id"] = pedido.id
        session.save()

        checkout_url = "https://www.mercadopago.com/checkout/test"

        with patch(
            "productos.views.crear_orden_mercadopago",
            return_value={
                "id": "orden_reintento_prueba",
                "checkout_url": checkout_url,
            },
        ) as crear_orden:
            respuesta = self.client.post(
                reverse("reintentar_pago")
            )

        self.assertEqual(respuesta.status_code, 302)
        self.assertEqual(respuesta["Location"], checkout_url)

        crear_orden.assert_called_once_with(
            pedido,
            pedido.mercadopago_return_url,
        )

        pedido.refresh_from_db()
        self.prenda.refresh_from_db()

        self.assertEqual(Pedido.objects.count(), 1)
        self.assertEqual(pedido.mercadopago_order_id, "orden_reintento_prueba")
        self.assertEqual(
            pedido.mercadopago_idempotency_key,
            clave_original,
        )
        self.assertEqual(pedido.estado_pago, "pendiente")
        self.assertEqual(self.prenda.stock, stock_original)
        self.assertEqual(DetallePedido.objects.filter(pedido=pedido).count(), 1)

        self.assertNotIn(
            "pedido_pago_reintento_id",
            self.client.session,
        )
        self.assertEqual(
            self.client.session["pedido_pago_id"],
            pedido.id,
        )

    def test_reintento_fallido_conserva_pedido_y_stock(self):
        pedido = Pedido.objects.create(
            nombre_cliente="Cliente de prueba",
            email_cliente="cliente@example.com",
            direccion="Calle de prueba 123",
            total=Decimal("40000.00"),
            estado="pendiente",
            estado_pago="pendiente",
            mercadopago_idempotency_key=(
                "22345678-1234-5678-1234-567812345678"
            ),
            mercadopago_return_url=(
                "http://testserver/compra/exitosa/"
            ),
        )

        DetallePedido.objects.create(
            pedido=pedido,
            prenda=self.prenda,
            nombre_prenda=self.prenda.nombre,
            precio_unitario=Decimal("20000.00"),
            cantidad=2,
            subtotal=Decimal("40000.00"),
        )

        stock_original = self.prenda.stock

        session = self.client.session
        session["pedido_pago_reintento_id"] = pedido.id
        session.save()

        with patch(
            "productos.views.crear_orden_mercadopago",
            side_effect=RuntimeError("Error simulado"),
        ) as crear_orden:
            respuesta = self.client.post(
                reverse("reintentar_pago")
            )

        self.assertEqual(respuesta.status_code, 302)
        self.assertEqual(
            respuesta["Location"],
            reverse("compra_exitosa"),
        )
        crear_orden.assert_called_once()

        pedido.refresh_from_db()
        self.prenda.refresh_from_db()

        self.assertEqual(Pedido.objects.count(), 1)
        self.assertEqual(pedido.estado_pago, "pendiente")
        self.assertEqual(pedido.mercadopago_order_id, "")
        self.assertEqual(self.prenda.stock, stock_original)
        self.assertEqual(
            self.client.session["pedido_pago_reintento_id"],
            pedido.id,
        )


    
    def test_crear_orden_reutiliza_clave_si_se_pierde_respuesta(self):
        pedido = Pedido.objects.create(
            nombre_cliente="Cliente de prueba",
            email_cliente="cliente@example.com",
            direccion="Calle de prueba 123",
            total=Decimal("40000.00"),
            estado="pendiente",
            estado_pago="pendiente",
            mercadopago_idempotency_key=(
                "22345678-1234-5678-1234-567812345678"
            ),
            mercadopago_return_url=(
                "http://testserver/compra/exitosa/"
            ),
        )

        DetallePedido.objects.create(
            pedido=pedido,
            prenda=self.prenda,
            nombre_prenda=self.prenda.nombre,
            precio_unitario=Decimal("20000.00"),
            cantidad=2,
            subtotal=Decimal("40000.00"),
        )

        from productos.views import crear_orden_mercadopago

        respuesta_api = Mock()
        respuesta_api.json.return_value = {
            "id": "orden-prueba-123",
            "checkout_url": "https://example.com/checkout",
        }

        with patch.dict(
            "os.environ",
            {"MERCADOPAGO_ACCESS_TOKEN": "TEST-token"},
        ):
            with patch(
                "productos.views.requests.post",
                side_effect=[
                    requests.exceptions.Timeout(
                        "Respuesta perdida"
                    ),
                    respuesta_api,
                ],
            ) as solicitud:
                with self.assertRaises(RuntimeError):
                    crear_orden_mercadopago(
                        pedido,
                        pedido.mercadopago_return_url,
                    )

                resultado = crear_orden_mercadopago(
                    pedido,
                    pedido.mercadopago_return_url,
                )

        self.assertEqual(
            resultado["id"],
            "orden-prueba-123",
        )
        self.assertEqual(solicitud.call_count, 2)

        clave_primera = solicitud.call_args_list[0].kwargs[
            "headers"
        ]["X-Idempotency-Key"]

        clave_segunda = solicitud.call_args_list[1].kwargs[
            "headers"
        ]["X-Idempotency-Key"]

        self.assertEqual(
            clave_primera,
            pedido.mercadopago_idempotency_key,
        )
        self.assertEqual(clave_segunda, clave_primera)



    def test_crear_orden_maneja_json_invalido(self):
        pedido = Pedido.objects.create(
            nombre_cliente="Cliente de prueba",
            email_cliente="cliente@example.com",
            direccion="Calle de prueba 123",
            total=Decimal("40000.00"),
            estado="pendiente",
            estado_pago="pendiente",
            mercadopago_idempotency_key=(
                "32345678-1234-5678-1234-567812345678"
            ),
            mercadopago_return_url=(
                "http://testserver/compra/exitosa/"
            ),
        )

        DetallePedido.objects.create(
            pedido=pedido,
            prenda=self.prenda,
            nombre_prenda=self.prenda.nombre,
            precio_unitario=Decimal("20000.00"),
            cantidad=2,
            subtotal=Decimal("40000.00"),
        )

        respuesta_api = Mock()
        respuesta_api.json.side_effect = ValueError(
            "JSON inválido"
        )

        from productos.views import crear_orden_mercadopago

        with patch.dict(
            "os.environ",
            {"MERCADOPAGO_ACCESS_TOKEN": "TEST-token"},
        ):
            with patch(
                "productos.views.requests.post",
                return_value=respuesta_api,
            ):
                with self.assertRaisesRegex(
                    RuntimeError,
                    "No se pudo confirmar la respuesta",
                ):
                    crear_orden_mercadopago(
                        pedido,
                        pedido.mercadopago_return_url,
                    )


    def test_crear_orden_maneja_json_no_diccionario(self):
        pedido = Pedido.objects.create(
            nombre_cliente="Cliente de prueba",
            email_cliente="cliente@example.com",
            direccion="Calle de prueba 123",
            total=Decimal("40000.00"),
            estado="pendiente",
            estado_pago="pendiente",
            mercadopago_idempotency_key=(
                "42345678-1234-5678-1234-567812345678"
            ),
            mercadopago_return_url=(
                "http://testserver/compra/exitosa/"
            ),
        )

        DetallePedido.objects.create(
            pedido=pedido,
            prenda=self.prenda,
            nombre_prenda=self.prenda.nombre,
            precio_unitario=Decimal("20000.00"),
            cantidad=2,
            subtotal=Decimal("40000.00"),
        )

        respuesta_api = Mock()
        respuesta_api.json.return_value = ["respuesta inesperada"]

        from productos.views import crear_orden_mercadopago

        with patch.dict(
            "os.environ",
            {"MERCADOPAGO_ACCESS_TOKEN": "TEST-token"},
        ):
            with patch(
                "productos.views.requests.post",
                return_value=respuesta_api,
            ):
                with self.assertRaisesRegex(
                    RuntimeError,
                    "formato inválido",
                ):
                    crear_orden_mercadopago(
                        pedido,
                        pedido.mercadopago_return_url,
                    )



    def test_reintento_sin_sesion_no_inicia_pago(self):
        with patch(
            "productos.views.crear_orden_mercadopago",
        ) as crear_orden:
            respuesta = self.client.post(
                reverse("reintentar_pago")
            )

        self.assertEqual(respuesta.status_code, 302)
        self.assertEqual(
            respuesta["Location"],
            reverse("lista_prendas"),
        )
        crear_orden.assert_not_called()
        self.assertEqual(Pedido.objects.count(), 0)

    
    @patch("productos.views.crear_orden_mercadopago")
    def test_reintentar_pago_no_reemplaza_orden_existente(
        self, crear_orden
    ):
        pedido = Pedido.objects.create(
            nombre_cliente="Cliente de prueba",
            email_cliente="cliente@example.com",
            direccion="Calle de prueba 123",
            total=Decimal("40000.00"),
            estado="pendiente",
            estado_pago="pendiente",
            mercadopago_idempotency_key=(
                "12345678-1234-5678-1234-567812345678"
            ),
            mercadopago_return_url=(
                "http://testserver/compra/exitosa/"
            ),
            mercadopago_order_id="orden_original",
        )

        DetallePedido.objects.create(
            pedido=pedido,
            prenda=self.prenda,
            nombre_prenda=self.prenda.nombre,
            precio_unitario=Decimal("20000.00"),
            cantidad=2,
            subtotal=Decimal("40000.00"),
        )

        session = self.client.session
        session["pedido_pago_reintento_id"] = pedido.id
        session.save()

        crear_orden.return_value = {
            "id": "orden_distinta",
            "checkout_url": "https://www.mercadopago.com/checkout/test",
        }

        respuesta = self.client.post(reverse("reintentar_pago"))

        self.assertEqual(respuesta.status_code, 302)
        self.assertEqual(
            respuesta["Location"],
            reverse("compra_exitosa"),
        )

        pedido.refresh_from_db()
        self.assertEqual(
            pedido.mercadopago_order_id,
            "orden_original",
        )
        self.assertEqual(pedido.estado_pago, "pendiente")






class CancelacionPedidoTests(TestCase):
    def setUp(self):
        self.prenda = Prenda.objects.create(
            nombre="Remera para cancelar",
            descripcion="Prenda de prueba para cancelaciones.",
            categoria=Prenda.Categoria.REMERAS,
            precio=Decimal("10000.00"),
            stock=3,
            disponible=True,
        )

        self.segunda_prenda = Prenda.objects.create(
            nombre="Campera para cancelar",
            descripcion="Segunda prenda de prueba.",
            categoria=Prenda.Categoria.CAMPERAS,
            precio=Decimal("20000.00"),
            stock=4,
            disponible=True,
        )

        # El stock ya está descontado por una compra anterior.
        self.pedido = Pedido.objects.create(
            nombre_cliente="Cliente de cancelación",
            email_cliente="cancelacion@example.com",
            direccion="Calle de prueba 123",
            estado="pendiente",
            total=Decimal("50000.00"),
        )

        DetallePedido.objects.create(
            pedido=self.pedido,
            prenda=self.prenda,
            nombre_prenda=self.prenda.nombre,
            precio_unitario=Decimal("10000.00"),
            cantidad=2,
            subtotal=Decimal("20000.00"),
        )

        DetallePedido.objects.create(
            pedido=self.pedido,
            prenda=self.segunda_prenda,
            nombre_prenda=self.segunda_prenda.nombre,
            precio_unitario=Decimal("20000.00"),
            cantidad=1,
            subtotal=Decimal("20000.00"),
        )

        self.usuario_admin = get_user_model().objects.create_superuser(
            username="admin_pruebas",
            email="admin@example.com",
            password="clave-de-prueba-segura",
        )

        self.admin_pedidos = PedidoAdmin(Pedido, admin.site)

    def ejecutar_cancelacion(self):
        request = RequestFactory().post("/admin/")
        middleware = SessionMiddleware(lambda req: None)
        middleware.process_request(request)
        request.session.save()

        request._messages = FallbackStorage(request)
        request.user = self.usuario_admin

        self.admin_pedidos.marcar_cancelados(
            request,
            Pedido.objects.filter(pk=self.pedido.pk),
        )

    def test_cancelar_pedido_repone_stock_de_todas_las_prendas(self):
        self.ejecutar_cancelacion()

        self.prenda.refresh_from_db()
        self.segunda_prenda.refresh_from_db()
        self.pedido.refresh_from_db()

        self.assertEqual(self.prenda.stock, 5)
        self.assertEqual(self.segunda_prenda.stock, 5)
        self.assertEqual(self.pedido.estado, "cancelado")

    def test_cancelar_pedido_dos_veces_no_duplica_stock(self):
        self.ejecutar_cancelacion()
        self.ejecutar_cancelacion()

        self.prenda.refresh_from_db()
        self.segunda_prenda.refresh_from_db()

        self.assertEqual(self.prenda.stock, 5)
        self.assertEqual(self.segunda_prenda.stock, 5)

    def test_pedido_cancelado_no_se_cuenta_dos_veces(self):
        self.ejecutar_cancelacion()

        stock_primera_prenda = Prenda.objects.get(
            pk=self.prenda.pk
        ).stock

        stock_segunda_prenda = Prenda.objects.get(
            pk=self.segunda_prenda.pk
        ).stock

        self.assertEqual(stock_primera_prenda, 5)
        self.assertEqual(stock_segunda_prenda, 5)


class WebhookMercadoPagoTests(TestCase):
    def setUp(self):
        self.prenda = Prenda.objects.create(
            nombre="Remera para webhook",
            descripcion="Prenda de prueba.",
            categoria=Prenda.Categoria.REMERAS,
            precio=Decimal("10000.00"),
            stock=3,
            disponible=True,
        )

        self.pedido = Pedido.objects.create(
            nombre_cliente="Cliente webhook",
            email_cliente="webhook@example.com",
            direccion="Calle de prueba 123",
            total=Decimal("20000.00"),
            estado="pendiente",
            estado_pago="pendiente",
            mercadopago_order_id="ORDER-TEST-123",
        )

        DetallePedido.objects.create(
            pedido=self.pedido,
            prenda=self.prenda,
            nombre_prenda=self.prenda.nombre,
            precio_unitario=Decimal("10000.00"),
            cantidad=2,
            subtotal=Decimal("20000.00"),
        )

        self.url = reverse("webhook_mercadopago")
        self.patcher_env = patch.dict(
            "os.environ",
            {
                "MERCADOPAGO_WEBHOOK_SECRET": "secreto-de-prueba",
                "MERCADOPAGO_ACCESS_TOKEN": "token-de-prueba",
            },
        )
        self.patcher_env.start()
        self.addCleanup(self.patcher_env.stop)

    @patch("productos.views.WebhookSignatureValidator.validate")
    @patch("productos.views.requests.get")
    def test_moneda_distinta_de_ars_no_confirma_pedido(
        self, mock_get, mock_validate
    ):
        mock_get.return_value.status_code = 200
        mock_get.return_value.json.return_value = {
            "id": "ORDER-TEST-123",
            "external_reference": str(self.pedido.id),
            "total_amount": "20000.00",
            "currency": "USD",
            "status": "processed",
            "status_detail": "accredited",
        }

        respuesta = self.client.post(
            self.url,
            data={},
            QUERY_STRING="data.id=ORDER-TEST-123",
            content_type="application/json",
            HTTP_X_SIGNATURE="ts=123,v1=firma-de-prueba",
            HTTP_X_REQUEST_ID="request-test-123",
        )

        self.assertEqual(respuesta.status_code, 400)
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado_pago, "pendiente")

    @patch("productos.views.WebhookSignatureValidator.validate")
    @patch("productos.views.requests.get")
    def test_identificador_de_orden_distinto_no_confirma_pedido(
        self, mock_get, mock_validate
    ):
        mock_get.return_value.status_code = 200
        mock_get.return_value.json.return_value = {
            "id": "ORDER-DISTINTA",
            "external_reference": str(self.pedido.id),
            "total_amount": "20000.00",
            "currency": "ARS",
            "status": "processed",
            "status_detail": "accredited",
        }

        respuesta = self.client.post(
            f"{self.url}?data.id=ORDER-TEST-123",
            data="{}",
            content_type="application/json",
            HTTP_X_SIGNATURE="ts=123,v1=firma-de-prueba",
            HTTP_X_REQUEST_ID="request-test-123",
        )

        self.assertEqual(respuesta.status_code, 400)
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado_pago, "pendiente")



    @patch("productos.views.WebhookSignatureValidator.validate")
    @patch("productos.views.requests.get")
    def test_notificacion_repetida_no_modifica_pago_aprobado(
        self, mock_get, mock_validate
    ):
        self.pedido.estado = "confirmado"
        self.pedido.estado_pago = "aprobado"
        self.pedido.pago_id = "PAYMENT-TEST-123"
        self.pedido.save()

        mock_get.return_value.status_code = 200
        mock_get.return_value.json.return_value = {
            "id": "ORDER-TEST-123",
            "external_reference": str(self.pedido.id),
            "total_amount": "20000.00",
            "currency": "ARS",
            "status": "processed",
            "status_detail": "accredited",
            "transactions": {
                "payments": [
                    {
                        "id": "PAYMENT-TEST-123",
                        "amount": "20000.00",
                        "status": "processed",
                        "status_detail": "accredited",
                    }
                ]
            },
        }

        respuesta = self.client.post(
            f"{self.url}?data.id=ORDER-TEST-123",
            data="{}",
            content_type="application/json",
            HTTP_X_SIGNATURE="ts=123,v1=firma-de-prueba",
            HTTP_X_REQUEST_ID="request-test-123",
        )

        self.assertEqual(respuesta.status_code, 200)

        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado_pago, "aprobado")
        self.assertEqual(self.pedido.estado, "confirmado")
        self.assertEqual(self.pedido.pago_id, "PAYMENT-TEST-123")




    @patch("productos.views.WebhookSignatureValidator.validate")
    @patch("productos.views.requests.get")
    def test_pago_aprobado_con_otro_id_no_se_sobrescribe(
        self, mock_get, mock_validate
    ):
        self.pedido.estado = "confirmado"
        self.pedido.estado_pago = "aprobado"
        self.pedido.pago_id = "PAYMENT-ORIGINAL"
        self.pedido.save(
            update_fields=["estado", "estado_pago", "pago_id"]
        )

        mock_get.return_value.status_code = 200
        mock_get.return_value.json.return_value = {
            "id": "ORDER-TEST-123",
            "external_reference": str(self.pedido.id),
            "total_amount": "20000.00",
            "currency": "ARS",
            "status": "processed",
            "status_detail": "accredited",
            "transactions": {
                "payments": [
                    {
                        "id": "PAYMENT-DIFERENTE",
                        "amount": "20000.00",
                        "status": "processed",
                        "status_detail": "accredited",
                    }
                ]
            },
        }

        respuesta = self.client.post(
            f"{self.url}?data.id=ORDER-TEST-123",
            data="{}",
            content_type="application/json",
            HTTP_X_SIGNATURE="ts=123,v1=firma-de-prueba",
            HTTP_X_REQUEST_ID="request-test-pago-diferente",
        )

        self.assertEqual(respuesta.status_code, 409)

        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado, "confirmado")
        self.assertEqual(self.pedido.estado_pago, "aprobado")
        self.assertEqual(self.pedido.pago_id, "PAYMENT-ORIGINAL")


        
    @patch("productos.views.WebhookSignatureValidator.validate")
    @patch("productos.views.requests.get")
    def test_orden_acreditada_sin_id_pago_no_confirma_pedido(
        self, mock_get, mock_validate
    ):
        mock_get.return_value.status_code = 200
        mock_get.return_value.json.return_value = {
            "id": "ORDER-TEST-123",
            "external_reference": str(self.pedido.id),
            "total_amount": "20000.00",
            "currency": "ARS",
            "status": "processed",
            "status_detail": "accredited",
            "transactions": {
                "payments": []
            },
        }

        respuesta = self.client.post(
            f"{self.url}?data.id=ORDER-TEST-123",
            data="{}",
            content_type="application/json",
            HTTP_X_SIGNATURE="ts=123,v1=firma-de-prueba",
            HTTP_X_REQUEST_ID="request-test-123",
        )

        self.assertEqual(respuesta.status_code, 400)

        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado_pago, "pendiente")
        self.assertEqual(self.pedido.estado, "pendiente")

    
    @patch("productos.views.WebhookSignatureValidator.validate")
    @patch("productos.views.requests.get")
    def test_notificacion_rechazada_no_modifica_pago_aprobado(
        self, mock_get, mock_validate
    ):
        self.pedido.estado = "confirmado"
        self.pedido.estado_pago = "aprobado"
        self.pedido.pago_id = "PAYMENT-TEST-123"
        self.pedido.save(
            update_fields=["estado", "estado_pago", "pago_id"]
        )

        mock_get.return_value.status_code = 200
        mock_get.return_value.json.return_value = {
            "id": "ORDER-TEST-123",
            "external_reference": str(self.pedido.id),
            "total_amount": "20000.00",
            "currency": "ARS",
            "status": "failed",
            "status_detail": "rejected",
        }

        respuesta = self.client.post(
            f"{self.url}?data.id=ORDER-TEST-123",
            data="{}",
            content_type="application/json",
            HTTP_X_SIGNATURE="ts=123,v1=firma-de-prueba",
            HTTP_X_REQUEST_ID="request-test-123",
        )

        self.assertEqual(respuesta.status_code, 200)

        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado, "confirmado")
        self.assertEqual(self.pedido.estado_pago, "aprobado")
        self.assertEqual(self.pedido.pago_id, "PAYMENT-TEST-123")

        
    @patch("productos.views.WebhookSignatureValidator.validate")
    @patch("productos.views.requests.get")
    def test_respuesta_no_dict_no_confirma_pedido(
        self, mock_get, mock_validate
    ):
        mock_get.return_value.status_code = 200
        mock_get.return_value.json.return_value = ["respuesta", "invalida"]

        respuesta = self.client.post(
            f"{self.url}?data.id=ORDER-TEST-123",
            data="{}",
            content_type="application/json",
            HTTP_X_SIGNATURE="ts=123,v1=firma-de-prueba",
            HTTP_X_REQUEST_ID="request-test-123",
        )

        self.assertEqual(respuesta.status_code, 400)

        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado_pago, "pendiente")
        self.assertEqual(self.pedido.estado, "pendiente")


    
    @patch("productos.views.WebhookSignatureValidator.validate")
    @patch("productos.views.requests.get")
    def test_transacciones_mal_formadas_no_confirman_pedido(
        self, mock_get, mock_validate
    ):
        mock_get.return_value.status_code = 200
        mock_get.return_value.json.return_value = {
            "id": "ORDER-TEST-123",
            "external_reference": str(self.pedido.id),
            "total_amount": "20000.00",
            "currency": "ARS",
            "status": "processed",
            "status_detail": "accredited",
            "transactions": [],
        }

        respuesta = self.client.post(
            f"{self.url}?data.id=ORDER-TEST-123",
            data="{}",
            content_type="application/json",
            HTTP_X_SIGNATURE="ts=123,v1=firma-de-prueba",
            HTTP_X_REQUEST_ID="request-test-123",
        )

        self.assertEqual(respuesta.status_code, 400)

        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado_pago, "pendiente")
        self.assertEqual(self.pedido.estado, "pendiente")

    

    
    def test_orden_acreditada_confirma_pedido(self):
        orden = {
            "id": "ORDER-TEST-123",
            "external_reference": str(self.pedido.id),
            "total_amount": "20000.00",
            "currency": "ARS",
            "status": "processed",
            "status_detail": "accredited",
            "transactions": {
                "payments": [
                    {
                        "id": "PAYMENT-TEST-456",
                        "amount": "20000.00",
                        "status": "processed",
                        "status_detail": "accredited",
                    }
                ]
            },
        }

        with patch(
            "productos.views.WebhookSignatureValidator.validate"
        ) as validar_firma:
            with patch(
                "productos.views.requests.get"
            ) as consultar_orden:
                consultar_orden.return_value.status_code = 200
                consultar_orden.return_value.json.return_value = orden

                respuesta = self.client.post(
                    f"{self.url}?data.id=ORDER-TEST-123",
                    HTTP_X_SIGNATURE="ts=1234567890,v1=firma-de-prueba",
                    HTTP_X_REQUEST_ID="request-test-123",
                )

        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual(respuesta.json(), {"recibido": True})
        validar_firma.assert_called_once()

        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado_pago, "aprobado")
        self.assertEqual(self.pedido.estado, "confirmado")
        self.assertEqual(self.pedido.pago_id, "PAYMENT-TEST-456")




    def test_orden_con_varios_pagos_no_confirma_pedido(self):
        orden = {
            "id": "ORDER-TEST-123",
            "external_reference": str(self.pedido.id),
            "total_amount": "20000.00",
            "currency": "ARS",
            "status": "processed",
            "status_detail": "accredited",
            "transactions": {
                "payments": [
                    {"id": "PAYMENT-TEST-456"},
                    {"id": "PAYMENT-TEST-789"},
                ]
            },
        }

        with patch(
            "productos.views.WebhookSignatureValidator.validate"
        ):
            with patch(
                "productos.views.requests.get"
            ) as consultar_orden:
                consultar_orden.return_value.status_code = 200
                consultar_orden.return_value.json.return_value = orden

                respuesta = self.client.post(
                    f"{self.url}?data.id=ORDER-TEST-123",
                    HTTP_X_SIGNATURE="ts=1234567890,v1=firma-de-prueba",
                    HTTP_X_REQUEST_ID="request-test-varios-pagos",
                )

        self.assertEqual(respuesta.status_code, 400)
        self.assertEqual(
            respuesta.json(),
            {"error": "La orden no informa un pago válido"},
        )

        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado_pago, "pendiente")
        self.assertEqual(self.pedido.estado, "pendiente")
        self.assertEqual(self.pedido.pago_id, "")




    def test_firma_invalida_rechaza_notificacion(self):
        with patch(
            "productos.views.WebhookSignatureValidator.validate",
            side_effect=InvalidWebhookSignatureError(
                SignatureFailureReason.SIGNATURE_MISMATCH
            ),
        ) as validar_firma:
            with patch(
                "productos.views.requests.get"
            ) as consultar_orden:
                respuesta = self.client.post(
                    f"{self.url}?data.id=ORDER-TEST-123",
                    HTTP_X_SIGNATURE="ts=1234567890,v1=firma-falsa",
                    HTTP_X_REQUEST_ID="request-test-invalido",
                )

        self.assertEqual(respuesta.status_code, 401)
        self.assertEqual(
            respuesta.json(),
            {"error": "Firma inválida"},
        )
        validar_firma.assert_called_once()
        consultar_orden.assert_not_called()


    def test_validador_real_rechaza_firma_falsa(self):
        firma_falsa = "ts=1234567890,v1=firma-falsa"

        with self.assertRaises(InvalidWebhookSignatureError) as contexto:
            WebhookSignatureValidator.validate(
                firma_falsa,
                "request-test-invalido",
                "ORDER-TEST-123",
                "secreto-de-prueba",
                tolerance_seconds=10**12,
            )

        self.assertEqual(
            contexto.exception.reason,
            SignatureFailureReason.SIGNATURE_MISMATCH,
        )



    
    def test_pago_acreditado_con_importe_incorrecto_no_confirma_pedido(self):
        orden = {
            "id": "ORDER-TEST-123",
            "external_reference": str(self.pedido.id),
            "total_amount": "20000.00",
            "currency": "ARS",
            "status": "processed",
            "status_detail": "accredited",
            "transactions": {
                "payments": [
                    {
                        "id": "PAYMENT-TEST-456",
                        "amount": "10000.00",
                        "paid_amount": "10000.00",
                        "status": "processed",
                        "status_detail": "accredited",
                    }
                ]
            },
        }

        with patch(
            "productos.views.WebhookSignatureValidator.validate"
        ):
            with patch(
                "productos.views.requests.get"
            ) as consultar_orden:
                consultar_orden.return_value.status_code = 200
                consultar_orden.return_value.json.return_value = orden

                respuesta = self.client.post(
                    f"{self.url}?data.id=ORDER-TEST-123",
                    HTTP_X_SIGNATURE="ts=1234567890,v1=firma-de-prueba",
                    HTTP_X_REQUEST_ID="request-test-importe",
                )

        self.assertEqual(respuesta.status_code, 400)

        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado_pago, "pendiente")
        self.assertEqual(self.pedido.estado, "pendiente")
        self.assertEqual(self.pedido.pago_id, "")


    
    def test_pago_no_acreditado_no_confirma_pedido(self):
        orden = {
            "id": "ORDER-TEST-123",
            "external_reference": str(self.pedido.id),
            "total_amount": "20000.00",
            "currency": "ARS",
            "status": "processed",
            "status_detail": "accredited",
            "transactions": {
                "payments": [
                    {
                        "id": "PAYMENT-TEST-456",
                        "amount": "20000.00",
                        "paid_amount": "20000.00",
                        "status": "pending",
                        "status_detail": "pending_waiting_payment",
                    }
                ]
            },
        }

        with patch(
            "productos.views.WebhookSignatureValidator.validate"
        ):
            with patch(
                "productos.views.requests.get"
            ) as consultar_orden:
                consultar_orden.return_value.status_code = 200
                consultar_orden.return_value.json.return_value = orden

                respuesta = self.client.post(
                    f"{self.url}?data.id=ORDER-TEST-123",
                    HTTP_X_SIGNATURE="ts=1234567890,v1=firma-de-prueba",
                    HTTP_X_REQUEST_ID="request-test-estado-pago",
                )

        self.assertEqual(respuesta.status_code, 400)

        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado_pago, "pendiente")
        self.assertEqual(self.pedido.estado, "pendiente")
        self.assertEqual(self.pedido.pago_id, "")


class SincronizacionCompraExitosaTests(TestCase):
    def setUp(self):
        self.prenda = Prenda.objects.create(
            nombre="Remera Sync",
            descripcion="Descripción sync",
            precio=Decimal("15000.00"),
            stock=10,
            disponible=True,
        )
        self.pedido = Pedido.objects.create(
            nombre_cliente="Cliente Sync",
            email_cliente="sync@example.com",
            direccion="Calle Falsa 123",
            total=Decimal("15000.00"),
            estado="pendiente",
            estado_pago="pendiente",
            pago_id="",
            mercadopago_order_id="ORD-SYNC-123",
        )
        DetallePedido.objects.create(
            pedido=self.pedido,
            prenda=self.prenda,
            nombre_prenda=self.prenda.nombre,
            precio_unitario=Decimal("15000.00"),
            cantidad=1,
            subtotal=Decimal("15000.00"),
        )
        self.url = reverse("compra_exitosa")

    @patch("productos.views.requests.get")
    def test_compra_exitosa_sincroniza_pedido_pendiente_con_mercadopago(
        self, mock_get
    ):
        mock_get.return_value.status_code = 200
        mock_get.return_value.json.return_value = {
            "id": "ORD-SYNC-123",
            "external_reference": str(self.pedido.id),
            "total_amount": "15000.00",
            "currency": "ARS",
            "status": "processed",
            "status_detail": "accredited",
            "transactions": {
                "payments": [
                    {
                        "id": "PAY-SYNC-999",
                        "amount": "15000.00",
                        "status": "processed",
                        "status_detail": "accredited",
                    }
                ]
            },
        }

        session = self.client.session
        session["pedido_pago_id"] = self.pedido.id
        session.save()

        with patch.dict(
            "os.environ", {"MERCADOPAGO_ACCESS_TOKEN": "token-test"}
        ):
            respuesta = self.client.get(self.url)

        self.assertEqual(respuesta.status_code, 200)
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado, "confirmado")
        self.assertEqual(self.pedido.estado_pago, "aprobado")
        self.assertEqual(self.pedido.pago_id, "PAY-SYNC-999")
        self.assertContains(respuesta, "PAGO APROBADO")

    @patch("productos.views.requests.get")
    def test_compra_exitosa_no_consulta_mercadopago_si_ya_esta_aprobado(
        self, mock_get
    ):
        self.pedido.estado = "confirmado"
        self.pedido.estado_pago = "aprobado"
        self.pedido.pago_id = "PAY-YA-APROBADO"
        self.pedido.save()

        session = self.client.session
        session["pedido_pago_id"] = self.pedido.id
        session.save()

        with patch.dict(
            "os.environ", {"MERCADOPAGO_ACCESS_TOKEN": "token-test"}
        ):
            respuesta = self.client.get(self.url)

        self.assertEqual(respuesta.status_code, 200)
        mock_get.assert_not_called()
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.pago_id, "PAY-YA-APROBADO")

    @patch("productos.views.requests.get")
    def test_compra_exitosa_recupera_pedido_por_external_reference(
        self, mock_get
    ):
        mock_get.return_value.status_code = 200
        mock_get.return_value.json.return_value = {
            "id": "ORD-SYNC-123",
            "external_reference": str(self.pedido.id),
            "total_amount": "15000.00",
            "currency": "ARS",
            "status": "processed",
            "status_detail": "accredited",
            "transactions": {
                "payments": [
                    {
                        "id": "PAY-SYNC-REF-888",
                        "amount": "15000.00",
                        "status": "processed",
                        "status_detail": "accredited",
                    }
                ]
            },
        }

        with patch.dict(
            "os.environ", {"MERCADOPAGO_ACCESS_TOKEN": "token-test"}
        ):
            respuesta = self.client.get(
                f"{self.url}?external_reference={self.pedido.id}"
            )

        self.assertEqual(respuesta.status_code, 200)
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado_pago, "aprobado")
        self.assertEqual(self.pedido.pago_id, "PAY-SYNC-REF-888")

    @patch("productos.views.requests.get")
    def test_compra_exitosa_maneja_error_de_red_gracefully(
        self, mock_get
    ):
        mock_get.side_effect = requests.RequestException("Error simulado de red")

        session = self.client.session
        session["pedido_pago_id"] = self.pedido.id
        session.save()

        with patch.dict(
            "os.environ", {"MERCADOPAGO_ACCESS_TOKEN": "token-test"}
        ):
            respuesta = self.client.get(self.url)

        self.assertEqual(respuesta.status_code, 200)
        self.pedido.refresh_from_db()
        self.assertEqual(self.pedido.estado_pago, "pendiente")
        self.assertEqual(self.pedido.pago_id, "")

