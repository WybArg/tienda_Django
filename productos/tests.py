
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


class VariantePrendaFase1Test(TestCase):
    """
    Pruebas automatizadas de la Fase 1:
    - Creación y relación de variantes de prendas.
    - Restricción de unicidad (prenda, talle, color).
    - Sincronización automática de stock total de la prenda.
    - Compatibilidad hacia atrás con DetallePedido y DetallePresupuesto históricos.
    - Métodos e inlines de Django Admin.
    """

    def setUp(self):
        self.prenda = Prenda.objects.create(
            nombre="Remera Ansilta Aeris",
            descripcion="Remera técnica de secado rápido.",
            categoria=Prenda.Categoria.REMERAS,
            precio=Decimal("15000.00"),
            stock=0,
            disponible=True,
        )

    def test_01_creacion_variantes_y_relacion(self):
        """Verifica la creación de variantes y la relación inversa con Prenda."""
        from .models import VariantePrenda

        var_s = VariantePrenda.objects.create(
            prenda=self.prenda,
            talle="S",
            stock=4,
            disponible=True,
            sku="AERIS-S",
        )
        var_m = VariantePrenda.objects.create(
            prenda=self.prenda,
            talle="M",
            stock=6,
            disponible=True,
            sku="AERIS-M",
        )

        self.assertEqual(self.prenda.variantes.count(), 2)
        self.assertIn("Talle S", str(var_s))
        self.assertIn("Talle M", str(var_m))

    def test_02_unicidad_prenda_talle_color(self):
        """Verifica que no se permitan variantes duplicadas con el mismo talle y color para la misma prenda."""
        from django.db import IntegrityError
        from .models import VariantePrenda

        VariantePrenda.objects.create(
            prenda=self.prenda,
            talle="L",
            color="",
            stock=5,
        )

        with self.assertRaises(IntegrityError):
            VariantePrenda.objects.create(
                prenda=self.prenda,
                talle="L",
                color="",
                stock=2,
            )

    def test_03_sincronizacion_stock_al_crear_y_modificar_variantes(self):
        """Verifica que Prenda.stock se sincronice automáticamente al crear o actualizar variantes."""
        from .models import VariantePrenda

        var_s = VariantePrenda.objects.create(
            prenda=self.prenda,
            talle="S",
            stock=3,
            disponible=True,
        )
        self.prenda.refresh_from_db()
        self.assertEqual(self.prenda.stock, 3)

        var_m = VariantePrenda.objects.create(
            prenda=self.prenda,
            talle="M",
            stock=7,
            disponible=True,
        )
        self.prenda.refresh_from_db()
        self.assertEqual(self.prenda.stock, 10)

        # Modificar stock de una variante
        var_s.stock = 5
        var_s.save()
        self.prenda.refresh_from_db()
        self.assertEqual(self.prenda.stock, 12)

        # Variante no disponible no suma al stock activo de la prenda
        VariantePrenda.objects.create(
            prenda=self.prenda,
            talle="XL",
            stock=8,
            disponible=False,
        )
        self.prenda.refresh_from_db()
        self.assertEqual(self.prenda.stock, 12)

    def test_04_sincronizacion_stock_al_eliminar_variante(self):
        """Verifica que Prenda.stock se actualice automáticamente al eliminar una variante."""
        from .models import VariantePrenda

        var_s = VariantePrenda.objects.create(
            prenda=self.prenda,
            talle="S",
            stock=4,
            disponible=True,
        )
        var_m = VariantePrenda.objects.create(
            prenda=self.prenda,
            talle="M",
            stock=6,
            disponible=True,
        )
        self.prenda.refresh_from_db()
        self.assertEqual(self.prenda.stock, 10)

        var_s.delete()
        self.prenda.refresh_from_db()
        self.assertEqual(self.prenda.stock, 6)

    def test_05_compatibilidad_historica_detalle_pedido(self):
        """Verifica que DetallePedido admita registros sin talle ni variante (pedidos históricos)."""
        pedido = Pedido.objects.create(
            nombre_cliente="Cliente Histórico",
            email_cliente="historico@example.com",
            direccion="Calle Falsa 123",
            total=Decimal("15000.00"),
            estado="pendiente",
        )

        detalle_antiguo = DetallePedido.objects.create(
            pedido=pedido,
            prenda=self.prenda,
            nombre_prenda=self.prenda.nombre,
            precio_unitario=self.prenda.precio,
            cantidad=1,
            subtotal=self.prenda.precio,
        )

        self.assertIsNone(detalle_antiguo.variante)
        self.assertEqual(detalle_antiguo.talle, "")
        self.assertEqual(str(detalle_antiguo), f"{self.prenda.nombre} x 1")

        # Registro nuevo con variante
        from .models import VariantePrenda
        var_l = VariantePrenda.objects.create(
            prenda=self.prenda,
            talle="L",
            stock=5,
            disponible=True,
        )
        detalle_nuevo = DetallePedido.objects.create(
            pedido=pedido,
            prenda=self.prenda,
            variante=var_l,
            talle=var_l.talle,
            nombre_prenda=self.prenda.nombre,
            precio_unitario=self.prenda.precio,
            cantidad=2,
            subtotal=self.prenda.precio * 2,
        )
        self.assertEqual(detalle_nuevo.variante, var_l)
        self.assertEqual(detalle_nuevo.talle, "L")
        self.assertIn("Talle L", str(detalle_nuevo))

    def test_06_compatibilidad_historica_detalle_presupuesto(self):
        """Verifica que DetallePresupuesto funcione para presupuestos anteriores sin talle y nuevos con talle."""
        from agente_ia.models import Presupuesto, DetallePresupuesto

        presupuesto = Presupuesto.objects.create(
            nombre_cliente="Cliente Presupuesto",
            email_cliente="presupuesto@example.com",
            observaciones="Prueba de compatibilidad",
        )

        # Detalle sin talle (histórico)
        det_hist = DetallePresupuesto.objects.create(
            presupuesto=presupuesto,
            prenda=self.prenda,
            cantidad=1,
        )
        self.assertIsNone(det_hist.variante)
        self.assertEqual(det_hist.talle, "")
        self.assertEqual(str(det_hist), f"{self.prenda.nombre} x 1")

        # Detalle con variante (nuevo)
        from .models import VariantePrenda
        var_m = VariantePrenda.objects.create(
            prenda=self.prenda,
            talle="M",
            stock=3,
            disponible=True,
        )
        det_nuevo = DetallePresupuesto.objects.create(
            presupuesto=presupuesto,
            prenda=self.prenda,
            variante=var_m,
            cantidad=2,
        )
        self.assertEqual(det_nuevo.variante, var_m)
        self.assertEqual(det_nuevo.talle, "M")
        self.assertIn("Talle M", str(det_nuevo))

    def test_07_admin_resumen_talles_y_configuracion(self):
        """Verifica el resumen de talles y la configuración de PrendaAdmin."""
        from .admin import PrendaAdmin, VariantePrendaInline
        from .models import VariantePrenda

        admin_instance = PrendaAdmin(Prenda, admin.site)
        self.assertIn(VariantePrendaInline, admin_instance.inlines)
        self.assertIn("stock", admin_instance.readonly_fields)

        # Sin variantes
        self.assertEqual(admin_instance.resumen_talles(self.prenda), "Sin variantes activas")

        # Con variantes
        VariantePrenda.objects.create(prenda=self.prenda, talle="S", stock=3, disponible=True)
        VariantePrenda.objects.create(prenda=self.prenda, talle="M", stock=5, disponible=True)

        resumen = admin_instance.resumen_talles(self.prenda)
        self.assertIn("S (3)", resumen)
        self.assertIn("M (5)", resumen)


class CarritoTallesFase2Test(TestCase):
    """
    Pruebas automatizadas de la Fase 2:
    - Selección y visualización de talles en el catálogo y detalle.
    - Validación de variantes: exigencia de selección, stock y disponibilidad.
    - Manejo de variantes independientes en el carrito de compras.
    - Acumulación de cantidades, actualización y eliminación por variante.
    - Cálculo de subtotales y total del carrito.
    - Compatibilidad hacia atrás con carritos legados.
    - Inmutabilidad del stock en base de datos durante operaciones de carrito.
    """

    def setUp(self):
        from .models import VariantePrenda

        self.prenda_aeris = Prenda.objects.create(
            nombre="Remera Aeris Polartec",
            descripcion="Remera técnica para trekking y trail running.",
            categoria=Prenda.Categoria.REMERAS,
            precio=Decimal("15000.00"),
            stock=0,
            disponible=True,
        )
        self.var_aeris_s = VariantePrenda.objects.create(
            prenda=self.prenda_aeris,
            talle="S",
            stock=3,
            disponible=True,
            sku="AERIS-S",
        )
        self.var_aeris_m = VariantePrenda.objects.create(
            prenda=self.prenda_aeris,
            talle="M",
            stock=5,
            disponible=True,
            sku="AERIS-M",
        )
        self.var_aeris_l = VariantePrenda.objects.create(
            prenda=self.prenda_aeris,
            talle="L",
            stock=0,
            disponible=True,
            sku="AERIS-L",
        )
        self.var_aeris_xl = VariantePrenda.objects.create(
            prenda=self.prenda_aeris,
            talle="XL",
            stock=4,
            disponible=False,  # Deshabilitada
            sku="AERIS-XL",
        )

        self.prenda_gorro = Prenda.objects.create(
            nombre="Gorro Polar",
            descripcion="Gorro térmico talle único.",
            categoria=Prenda.Categoria.ACCESORIOS,
            precio=Decimal("8000.00"),
            stock=0,
            disponible=True,
        )
        self.var_gorro_unico = VariantePrenda.objects.create(
            prenda=self.prenda_gorro,
            talle="Único",
            stock=10,
            disponible=True,
            sku="GORRO-UNI",
        )

    def test_01_detalle_prenda_muestra_talles_disponibles_y_stock(self):
        """Verifica que el detalle de prenda muestre las variantes activas con sus stocks."""
        url = reverse("detalle_prenda", args=[self.prenda_aeris.id])
        res = self.client.get(url)

        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Talle S")
        self.assertContains(res, "3 disponibles")
        self.assertContains(res, "Talle M")
        self.assertContains(res, "5 disponibles")
        self.assertContains(res, "Agotado")
        # La variante deshabilitada no debe estar en el select
        self.assertNotContains(res, "Talle XL")

    def test_02_agregar_variante_valida_al_carrito(self):
        """Verifica que agregar una variante válida almacene su ID en la sesión y redirija."""
        url = reverse("agregar_carrito", args=[self.prenda_aeris.id])
        res = self.client.post(url, {
            "variante_id": self.var_aeris_m.id,
            "cantidad": 2,
        })

        self.assertEqual(res.status_code, 302)
        self.assertRedirects(res, reverse("ver_carrito"))

        session = self.client.session
        carrito = session.get("carrito", {})
        self.assertIn(str(self.var_aeris_m.id), carrito)
        self.assertEqual(carrito[str(self.var_aeris_m.id)], 2)

    def test_03_coexistencia_distintos_talles_misma_prenda_en_carrito(self):
        """Verifica que talles distintos del mismo producto convivan como líneas independientes."""
        url = reverse("agregar_carrito", args=[self.prenda_aeris.id])

        # Agregar Talle S x 1
        self.client.post(url, {"variante_id": self.var_aeris_s.id, "cantidad": 1})
        # Agregar Talle M x 2
        self.client.post(url, {"variante_id": self.var_aeris_m.id, "cantidad": 2})

        session = self.client.session
        carrito = session.get("carrito", {})
        self.assertEqual(carrito.get(str(self.var_aeris_s.id)), 1)
        self.assertEqual(carrito.get(str(self.var_aeris_m.id)), 2)

        # Renderizar carrito y verificar ambas líneas
        res = self.client.get(reverse("ver_carrito"))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Talle: <strong>S</strong>")
        self.assertContains(res, "Talle: <strong>M</strong>")
        # 1x15000 + 2x15000 = 45000
        self.assertEqual(res.context["total"], Decimal("45000.00"))
        self.assertEqual(len(res.context["productos_carrito"]), 2)

    def test_04_reagregar_misma_variante_acumula_cantidad_hasta_limite_stock(self):
        """Verifica que re-agregar la misma variante acumule cantidad respetando el stock máximo."""
        url = reverse("agregar_carrito", args=[self.prenda_aeris.id])

        # Agregar 3 unidades de M (stock disponible es 5)
        self.client.post(url, {"variante_id": self.var_aeris_m.id, "cantidad": 3})
        carrito = self.client.session.get("carrito", {})
        self.assertEqual(carrito[str(self.var_aeris_m.id)], 3)

        # Re-agregar 1 unidad -> acumula a 4
        self.client.post(url, {"variante_id": self.var_aeris_m.id, "cantidad": 1})
        carrito = self.client.session.get("carrito", {})
        self.assertEqual(carrito[str(self.var_aeris_m.id)], 4)

        # Intentar re-agregar 3 más (superaría el stock de 5) -> limitado a 5
        self.client.post(url, {"variante_id": self.var_aeris_m.id, "cantidad": 3})
        carrito = self.client.session.get("carrito", {})
        self.assertEqual(carrito[str(self.var_aeris_m.id)], 5)

        # Intentar agregar cuando ya está al máximo -> no se incrementa
        self.client.post(url, {"variante_id": self.var_aeris_m.id, "cantidad": 1})
        carrito = self.client.session.get("carrito", {})
        self.assertEqual(carrito[str(self.var_aeris_m.id)], 5)

    def test_05_exigir_talle_en_producto_con_multiples_variantes(self):
        """Verifica que no se pueda agregar sin talle si la prenda tiene varias opciones."""
        url = reverse("agregar_carrito", args=[self.prenda_aeris.id])
        res = self.client.post(url, {"cantidad": 1})

        # Redirige de regreso a detalle_prenda con mensaje de error
        self.assertEqual(res.status_code, 302)
        self.assertRedirects(res, reverse("detalle_prenda", args=[self.prenda_aeris.id]))

        carrito = self.client.session.get("carrito", {})
        self.assertEqual(len(carrito), 0)

    def test_06_impedir_agregar_variante_sin_stock(self):
        """Verifica que no se pueda agregar una variante con stock 0."""
        url = reverse("agregar_carrito", args=[self.prenda_aeris.id])
        res = self.client.post(url, {
            "variante_id": self.var_aeris_l.id,
            "cantidad": 1,
        })

        self.assertEqual(res.status_code, 302)
        self.assertRedirects(res, reverse("detalle_prenda", args=[self.prenda_aeris.id]))

        carrito = self.client.session.get("carrito", {})
        self.assertNotIn(str(self.var_aeris_l.id), carrito)

    def test_07_impedir_agregar_variante_deshabilitada(self):
        """Verifica que no se pueda agregar una variante con disponible=False."""
        url = reverse("agregar_carrito", args=[self.prenda_aeris.id])
        res = self.client.post(url, {
            "variante_id": self.var_aeris_xl.id,
            "cantidad": 1,
        })

        self.assertEqual(res.status_code, 302)
        self.assertRedirects(res, reverse("detalle_prenda", args=[self.prenda_aeris.id]))

        carrito = self.client.session.get("carrito", {})
        self.assertNotIn(str(self.var_aeris_xl.id), carrito)

    def test_08_impedir_agregar_variante_inexistente(self):
        """Verifica que un variante_id que no pertenece a la prenda sea rechazado."""
        url = reverse("agregar_carrito", args=[self.prenda_aeris.id])
        res = self.client.post(url, {
            "variante_id": 999999,
            "cantidad": 1,
        })

        self.assertEqual(res.status_code, 302)
        self.assertRedirects(res, reverse("detalle_prenda", args=[self.prenda_aeris.id]))

        carrito = self.client.session.get("carrito", {})
        self.assertEqual(len(carrito), 0)

    def test_09_actualizar_cantidad_respeta_stock_variante(self):
        """Verifica que actualizar_cantidad valide contra el stock de la variante."""
        # Agregar 2 unidades de Talle M (stock 5) a través del flujo normal
        url_add = reverse("agregar_carrito", args=[self.prenda_aeris.id])
        self.client.post(url_add, {"variante_id": self.var_aeris_m.id, "cantidad": 2})

        # Actualizar a 4 unidades (válido)
        url = reverse("actualizar_cantidad", args=[self.var_aeris_m.id])
        res = self.client.post(url, {"cantidad": 4})
        self.assertEqual(res.status_code, 302)

        session = self.client.session
        self.assertEqual(session["carrito"][str(self.var_aeris_m.id)], 4)

        # Intentar actualizar a 10 unidades (excede stock de 5)
        res_exceso = self.client.post(url, {"cantidad": 10})
        self.assertEqual(res_exceso.status_code, 302)

        session = self.client.session
        self.assertEqual(session["carrito"][str(self.var_aeris_m.id)], 4)

    def test_10_actualizar_cantidad_invalida_rechazada(self):
        """Verifica que actualizar con cantidad <= 0 no modifique el carrito."""
        url_add = reverse("agregar_carrito", args=[self.prenda_aeris.id])
        self.client.post(url_add, {"variante_id": self.var_aeris_m.id, "cantidad": 2})

        url = reverse("actualizar_cantidad", args=[self.var_aeris_m.id])
        res = self.client.post(url, {"cantidad": 0})
        self.assertEqual(res.status_code, 302)

        session = self.client.session
        self.assertEqual(session["carrito"][str(self.var_aeris_m.id)], 2)

    def test_11_eliminar_variante_especifica_conserva_otro_talle(self):
        """Verifica que eliminar una variante elimine solo esa línea y mantenga las otras."""
        session = self.client.session
        session["carrito"] = {
            str(self.var_aeris_s.id): 1,
            str(self.var_aeris_m.id): 2,
        }
        session.save()

        url = reverse("eliminar_del_carrito", args=[self.var_aeris_s.id])
        res = self.client.post(url)
        self.assertEqual(res.status_code, 302)

        session = self.client.session
        carrito = session.get("carrito", {})
        self.assertNotIn(str(self.var_aeris_s.id), carrito)
        self.assertEqual(carrito.get(str(self.var_aeris_m.id)), 2)

    def test_12_calculo_subtotales_y_total_carrito_con_variantes(self):
        """Verifica el cálculo preciso de subtotales y total del carrito."""
        session = self.client.session
        session["carrito"] = {
            str(self.var_aeris_s.id): 2,   # 2 x 15000 = 30000
            str(self.var_gorro_unico.id): 3, # 3 x 8000 = 24000
        }
        session.save()

        res = self.client.get(reverse("ver_carrito"))
        self.assertEqual(res.status_code, 200)

        # Contexto
        productos = res.context["productos_carrito"]
        self.assertEqual(len(productos), 2)
        total = res.context["total"]
        self.assertEqual(total, Decimal("54000.00"))

    def test_13_compatibilidad_carrito_legado_sin_talle(self):
        """Verifica que un carrito con IDs de Prenda (sesión anterior) se visualice correctamente."""
        # Creamos una prenda sin variantes para simular un ítem legado puro
        prenda_legada = Prenda.objects.create(
            nombre="Bandana Antigua",
            descripcion="Accesorio antiguo",
            precio=Decimal("5000.00"),
            stock=4,
            disponible=True,
        )
        session = self.client.session
        session["carrito"] = {str(prenda_legada.id): 2}
        session.save()

        res = self.client.get(reverse("ver_carrito"))
        self.assertEqual(res.status_code, 200)

        productos = res.context["productos_carrito"]
        self.assertEqual(len(productos), 1)
        self.assertEqual(productos[0]["prenda"], prenda_legada)
        self.assertEqual(productos[0]["cantidad"], 2)
        self.assertEqual(productos[0]["subtotal"], Decimal("10000.00"))
        self.assertEqual(res.context["total"], Decimal("10000.00"))

    def test_14_carrito_no_descuenta_stock_en_base_de_datos(self):
        """Verifica que las operaciones de carrito no descuenten stock en base de datos."""
        stock_s_inicial = self.var_aeris_s.stock
        stock_m_inicial = self.var_aeris_m.stock

        # Agregar y actualizar
        url_add = reverse("agregar_carrito", args=[self.prenda_aeris.id])
        self.client.post(url_add, {"variante_id": self.var_aeris_s.id, "cantidad": 2})

        url_upd = reverse("actualizar_cantidad", args=[self.var_aeris_s.id])
        self.client.post(url_upd, {"cantidad": 3})

        url_del = reverse("eliminar_del_carrito", args=[self.var_aeris_s.id])
        self.client.post(url_del)

        self.var_aeris_s.refresh_from_db()
        self.var_aeris_m.refresh_from_db()
        self.assertEqual(self.var_aeris_s.stock, stock_s_inicial)
        self.assertEqual(self.var_aeris_m.stock, stock_m_inicial)

    def test_15_prenda_con_talle_unico_agrega_automaticamente(self):
        """Verifica que una prenda con única variante 'Único' se agregue sin exigir selección manual."""
        url = reverse("agregar_carrito", args=[self.prenda_gorro.id])
        res = self.client.post(url, {"cantidad": 2})

        self.assertEqual(res.status_code, 302)
        session = self.client.session
        carrito = session.get("carrito", {})
        self.assertEqual(carrito.get(str(self.var_gorro_unico.id)), 2)


class CheckoutPedidosTallesFase3Test(TestCase):
    """
    Pruebas automatizadas de la Fase 3:
    - Checkout con una o varias variantes (múltiples prendas y talles).
    - Dos talles distintos de la misma prenda en un mismo pedido.
    - Snapshot inmutable del talle en DetallePedido.
    - Descuento atómico de stock por variante y sincronización de Prenda.stock.
    - Prevención de overselling, stock negativo y variantes inválidas/deshabilitadas.
    - Cancelación y reposición de stock hacia la variante correcta sin duplicaciones.
    - Cancelación de pedidos históricos sin variante.
    - Compatibilidad con Mercado Pago (obtener_items_pedido, reintento y sincronización).
    - Compatibilidad con carritos legados.
    """

    def setUp(self):
        from .models import VariantePrenda

        self.prenda_aeris = Prenda.objects.create(
            nombre="Remera Aeris Polartec",
            descripcion="Remera técnica de montaña.",
            categoria=Prenda.Categoria.REMERAS,
            precio=Decimal("15000.00"),
            stock=0,
            disponible=True,
        )
        self.var_aeris_s = VariantePrenda.objects.create(
            prenda=self.prenda_aeris,
            talle="S",
            stock=3,
            disponible=True,
            sku="AERIS-S-3",
        )
        self.var_aeris_m = VariantePrenda.objects.create(
            prenda=self.prenda_aeris,
            talle="M",
            stock=5,
            disponible=True,
            sku="AERIS-M-3",
        )
        self.var_aeris_l = VariantePrenda.objects.create(
            prenda=self.prenda_aeris,
            talle="L",
            stock=0,
            disponible=True,
            sku="AERIS-L-3",
        )
        self.var_aeris_xl = VariantePrenda.objects.create(
            prenda=self.prenda_aeris,
            talle="XL",
            stock=4,
            disponible=False,
            sku="AERIS-XL-3",
        )

        self.prenda_gorro = Prenda.objects.create(
            nombre="Gorro Polar",
            descripcion="Gorro térmico.",
            categoria=Prenda.Categoria.ACCESORIOS,
            precio=Decimal("8000.00"),
            stock=0,
            disponible=True,
        )
        self.var_gorro_unico = VariantePrenda.objects.create(
            prenda=self.prenda_gorro,
            talle="Único",
            stock=10,
            disponible=True,
            sku="GORRO-UNI-3",
        )

    def _obtener_token_checkout(self):
        """Obtiene un checkout_token válido accediendo por GET a confirmar_compra."""
        res = self.client.get(reverse("confirmar_compra"))
        self.assertEqual(res.status_code, 200)
        return self.client.session.get("checkout_token")

    def _datos_cliente(self, token):
        return {
            "nombre_cliente": "Juan Perez",
            "email_cliente": "juan@example.com",
            "direccion": "Av. Libertador 1000",
            "checkout_token": token,
        }

    @patch("productos.views.crear_orden_mercadopago")
    def test_01_checkout_con_una_variante(self, mock_mp):
        """Verifica el flujo completo de checkout con una variante: pedido, detalle y descuento de stock."""
        mock_mp.return_value = {
            "id": "mp_order_101",
            "checkout_url": "https://mercadopago.com/checkout/101",
        }

        # 1. Agregar Variante M x 2 al carrito
        url_add = reverse("agregar_carrito", args=[self.prenda_aeris.id])
        self.client.post(url_add, {"variante_id": self.var_aeris_m.id, "cantidad": 2})

        # 2. GET a confirmar_compra
        token = self._obtener_token_checkout()

        # 3. POST confirmar_compra
        res = self.client.post(reverse("confirmar_compra"), self._datos_cliente(token))
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.url, "https://mercadopago.com/checkout/101")

        # 4. Verificar Pedido creado
        pedido = Pedido.objects.latest("id")
        self.assertEqual(pedido.total, Decimal("30000.00"))
        self.assertEqual(pedido.nombre_cliente, "Juan Perez")
        self.assertEqual(pedido.mercadopago_order_id, "mp_order_101")

        # 5. Verificar DetallePedido con talle y variante
        detalles = list(pedido.detalles.all())
        self.assertEqual(len(detalles), 1)
        det = detalles[0]
        self.assertEqual(det.prenda, self.prenda_aeris)
        self.assertEqual(det.variante, self.var_aeris_m)
        self.assertEqual(det.talle, "M")
        self.assertEqual(det.cantidad, 2)
        self.assertEqual(det.precio_unitario, Decimal("15000.00"))
        self.assertEqual(det.subtotal, Decimal("30000.00"))

        # 6. Verificar descuento de stock específico
        self.var_aeris_m.refresh_from_db()
        self.assertEqual(self.var_aeris_m.stock, 3)  # 5 - 2 = 3

        # Los demás talles no se modifican
        self.var_aeris_s.refresh_from_db()
        self.assertEqual(self.var_aeris_s.stock, 3)

        # Prenda.stock consolidado sincronizado
        self.prenda_aeris.refresh_from_db()
        self.assertEqual(self.prenda_aeris.stock, 6)  # S:3 + M:3 = 6

    @patch("productos.views.crear_orden_mercadopago")
    def test_02_dos_talles_misma_prenda_en_pedido(self, mock_mp):
        """Verifica que dos talles distintos del mismo producto convivan y descuenten sus stocks respectivos."""
        mock_mp.return_value = {
            "id": "mp_order_102",
            "checkout_url": "https://mercadopago.com/checkout/102",
        }

        url_add = reverse("agregar_carrito", args=[self.prenda_aeris.id])
        # Agregar Talle S x 1
        self.client.post(url_add, {"variante_id": self.var_aeris_s.id, "cantidad": 1})
        # Agregar Talle M x 2
        self.client.post(url_add, {"variante_id": self.var_aeris_m.id, "cantidad": 2})

        token = self._obtener_token_checkout()
        res = self.client.post(reverse("confirmar_compra"), self._datos_cliente(token))
        self.assertEqual(res.status_code, 302)

        pedido = Pedido.objects.latest("id")
        self.assertEqual(pedido.total, Decimal("45000.00"))

        detalles = list(pedido.detalles.all().order_by("id"))
        self.assertEqual(len(detalles), 2)

        det_s = detalles[0]
        self.assertEqual(det_s.variante, self.var_aeris_s)
        self.assertEqual(det_s.talle, "S")
        self.assertEqual(det_s.cantidad, 1)

        det_m = detalles[1]
        self.assertEqual(det_m.variante, self.var_aeris_m)
        self.assertEqual(det_m.talle, "M")
        self.assertEqual(det_m.cantidad, 2)

        # Descuentos individuales
        self.var_aeris_s.refresh_from_db()
        self.assertEqual(self.var_aeris_s.stock, 2)  # 3 - 1 = 2

        self.var_aeris_m.refresh_from_db()
        self.assertEqual(self.var_aeris_m.stock, 3)  # 5 - 2 = 3

        # Sincronización general de la prenda
        self.prenda_aeris.refresh_from_db()
        self.assertEqual(self.prenda_aeris.stock, 5)  # 2 + 3 = 5

    @patch("productos.views.crear_orden_mercadopago")
    def test_03_checkout_con_multiples_prendas_y_variantes(self, mock_mp):
        """Verifica checkout con prendas distintas y variantes variadas."""
        mock_mp.return_value = {
            "id": "mp_order_103",
            "checkout_url": "https://mercadopago.com/checkout/103",
        }

        # Aeris M x 1 ($15000)
        self.client.post(
            reverse("agregar_carrito", args=[self.prenda_aeris.id]),
            {"variante_id": self.var_aeris_m.id, "cantidad": 1},
        )
        # Gorro Único x 3 ($24000)
        self.client.post(
            reverse("agregar_carrito", args=[self.prenda_gorro.id]),
            {"variante_id": self.var_gorro_unico.id, "cantidad": 3},
        )

        token = self._obtener_token_checkout()
        res = self.client.post(reverse("confirmar_compra"), self._datos_cliente(token))
        self.assertEqual(res.status_code, 302)

        pedido = Pedido.objects.latest("id")
        self.assertEqual(pedido.total, Decimal("39000.00"))

        self.var_aeris_m.refresh_from_db()
        self.assertEqual(self.var_aeris_m.stock, 4)

        self.var_gorro_unico.refresh_from_db()
        self.assertEqual(self.var_gorro_unico.stock, 7)

    def test_04_rechazo_por_stock_insuficiente_no_descuenta_nada(self):
        """Verifica que si la cantidad pedida supera el stock disponible, se aborte sin descontar nada."""
        # Colocar en el carrito más de lo disponible (6 unidades cuando hay 5)
        session = self.client.session
        session["carrito"] = {str(self.var_aeris_m.id): 6}
        session["carrito_items_variante"] = {str(self.var_aeris_m.id): True}
        session["checkout_token"] = "token-test-insuficiente"
        session.save()

        pedidos_antes = Pedido.objects.count()

        res = self.client.post(
            reverse("confirmar_compra"),
            self._datos_cliente("token-test-insuficiente"),
        )

        self.assertEqual(res.status_code, 302)
        self.assertRedirects(res, reverse("ver_carrito"))

        # No se creó pedido
        self.assertEqual(Pedido.objects.count(), pedidos_antes)

        # El stock quedó exactamente igual
        self.var_aeris_m.refresh_from_db()
        self.assertEqual(self.var_aeris_m.stock, 5)

    def test_05_rechazo_variante_deshabilitada_o_agotada(self):
        """Verifica que no se procese compra si una variante en carrito está deshabilitada o agotada."""
        session = self.client.session
        session["carrito"] = {str(self.var_aeris_l.id): 1}  # Stock 0
        session["carrito_items_variante"] = {str(self.var_aeris_l.id): True}
        session["checkout_token"] = "token-test-agotado"
        session.save()

        res = self.client.post(
            reverse("confirmar_compra"),
            self._datos_cliente("token-test-agotado"),
        )
        self.assertEqual(res.status_code, 302)
        self.assertRedirects(res, reverse("ver_carrito"))

    @patch("productos.views.crear_orden_mercadopago")
    def test_06_prevencion_stock_negativo_y_compras_consecutivas(self, mock_mp):
        """Verifica que dos intentos de compra del último ítem no generen stock negativo."""
        mock_mp.return_value = {"id": "mp_1", "checkout_url": "https://mp.com/1"}

        # Dejar var_s con stock 1
        self.var_aeris_s.stock = 1
        self.var_aeris_s.save()

        # Primer comprador compra 1
        self.client.post(
            reverse("agregar_carrito", args=[self.prenda_aeris.id]),
            {"variante_id": self.var_aeris_s.id, "cantidad": 1},
        )
        token1 = self._obtener_token_checkout()
        res1 = self.client.post(reverse("confirmar_compra"), self._datos_cliente(token1))
        self.assertEqual(res1.status_code, 302)

        self.var_aeris_s.refresh_from_db()
        self.assertEqual(self.var_aeris_s.stock, 0)

        # Segundo intento (mismo carrito u otro cliente con 1 unidad)
        session = self.client.session
        session["carrito"] = {str(self.var_aeris_s.id): 1}
        session["carrito_items_variante"] = {str(self.var_aeris_s.id): True}
        session["checkout_token"] = "token-2"
        session.save()

        res2 = self.client.post(reverse("confirmar_compra"), self._datos_cliente("token-2"))
        self.assertEqual(res2.status_code, 302)
        self.assertRedirects(res2, reverse("ver_carrito"))

        # El stock nunca pasa a ser negativo
        self.var_aeris_s.refresh_from_db()
        self.assertEqual(self.var_aeris_s.stock, 0)

    @patch("productos.views.crear_orden_mercadopago")
    def test_07_cancelacion_repone_stock_en_variante_correcta(self, mock_mp):
        """Verifica que cancelar un pedido devuelva el stock a la variante correspondiente."""
        from .views import cancelar_pedido_y_restaurar_stock

        mock_mp.return_value = {"id": "mp_cancel", "checkout_url": "https://mp.com"}

        # Comprar Talle S x 1 y Talle M x 2
        self.client.post(
            reverse("agregar_carrito", args=[self.prenda_aeris.id]),
            {"variante_id": self.var_aeris_s.id, "cantidad": 1},
        )
        self.client.post(
            reverse("agregar_carrito", args=[self.prenda_aeris.id]),
            {"variante_id": self.var_aeris_m.id, "cantidad": 2},
        )
        token = self._obtener_token_checkout()
        self.client.post(reverse("confirmar_compra"), self._datos_cliente(token))

        pedido = Pedido.objects.latest("id")
        self.assertEqual(self.var_aeris_s.stock - 1, 2)

        # Cancelar pedido
        cancelar_pedido_y_restaurar_stock(pedido.id)

        pedido.refresh_from_db()
        self.assertEqual(pedido.estado, "cancelado")
        self.assertEqual(pedido.estado_pago, "rechazado")

        # Reposición verificada en cada variante
        self.var_aeris_s.refresh_from_db()
        self.assertEqual(self.var_aeris_s.stock, 3)

        self.var_aeris_m.refresh_from_db()
        self.assertEqual(self.var_aeris_m.stock, 5)

        # Prenda.stock restaurado
        self.prenda_aeris.refresh_from_db()
        self.assertEqual(self.prenda_aeris.stock, 8)

    @patch("productos.views.crear_orden_mercadopago")
    def test_08_cancelacion_no_repone_duplicado(self, mock_mp):
        """Verifica que ejecutar la cancelación más de una vez no duplique el stock."""
        from .views import cancelar_pedido_y_restaurar_stock

        mock_mp.return_value = {"id": "mp_canc_dup", "checkout_url": "https://mp.com"}

        self.client.post(
            reverse("agregar_carrito", args=[self.prenda_aeris.id]),
            {"variante_id": self.var_aeris_s.id, "cantidad": 1},
        )
        token = self._obtener_token_checkout()
        self.client.post(reverse("confirmar_compra"), self._datos_cliente(token))

        pedido = Pedido.objects.latest("id")

        # Primera cancelación
        cancelar_pedido_y_restaurar_stock(pedido.id)
        self.var_aeris_s.refresh_from_db()
        self.assertEqual(self.var_aeris_s.stock, 3)

        # Segunda llamada a cancelación no debe sumar stock nuevamente
        cancelar_pedido_y_restaurar_stock(pedido.id)
        self.var_aeris_s.refresh_from_db()
        self.assertEqual(self.var_aeris_s.stock, 3)

    def test_09_cancelacion_pedido_historico_sin_variante(self):
        """Verifica que pedidos antiguos sin variante se cancelen y repongan a la prenda sin error."""
        from .views import cancelar_pedido_y_restaurar_stock

        prenda_antigua = Prenda.objects.create(
            nombre="Remera Histórica",
            precio=Decimal("10000.00"),
            stock=5,
            disponible=True,
        )

        pedido = Pedido.objects.create(
            nombre_cliente="Cliente Antiguo",
            email_cliente="antiguo@example.com",
            direccion="Calle Vieja 123",
            total=Decimal("20000.00"),
            estado="pendiente",
            estado_pago="pendiente",
        )

        DetallePedido.objects.create(
            pedido=pedido,
            prenda=prenda_antigua,
            variante=None,
            talle="",
            nombre_prenda=prenda_antigua.nombre,
            precio_unitario=prenda_antigua.precio,
            cantidad=2,
            subtotal=Decimal("20000.00"),
        )

        cancelar_pedido_y_restaurar_stock(pedido.id)

        pedido.refresh_from_db()
        self.assertEqual(pedido.estado, "cancelado")
        prenda_antigua.refresh_from_db()
        self.assertEqual(prenda_antigua.stock, 7)  # 5 + 2 = 7

    @patch("productos.views.crear_orden_mercadopago")
    def test_10_cancelacion_desde_django_admin(self, mock_mp):
        """Verifica que al marcar cancelado desde Django Admin se reponga el stock a la variante."""
        from .admin import PedidoAdmin

        mock_mp.return_value = {"id": "mp_admin", "checkout_url": "https://mp.com"}

        self.client.post(
            reverse("agregar_carrito", args=[self.prenda_aeris.id]),
            {"variante_id": self.var_aeris_m.id, "cantidad": 2},
        )
        token = self._obtener_token_checkout()
        self.client.post(reverse("confirmar_compra"), self._datos_cliente(token))

        pedido = Pedido.objects.latest("id")
        self.var_aeris_m.refresh_from_db()
        self.assertEqual(self.var_aeris_m.stock, 3)

        # Simular edición en Django Admin pasando a cancelado
        admin_instance = PedidoAdmin(Pedido, admin.site)
        pedido.estado = "cancelado"
        admin_instance.save_model(None, pedido, None, True)

        self.var_aeris_m.refresh_from_db()
        self.assertEqual(self.var_aeris_m.stock, 5)

    @patch("productos.views.crear_orden_mercadopago")
    def test_11_persistencia_snapshot_talle_al_eliminar_variante(self, mock_mp):
        """Verifica que si una variante se elimina, el talle histórico quede intacto en DetallePedido."""
        mock_mp.return_value = {"id": "mp_snap", "checkout_url": "https://mp.com"}

        self.client.post(
            reverse("agregar_carrito", args=[self.prenda_aeris.id]),
            {"variante_id": self.var_aeris_s.id, "cantidad": 1},
        )
        token = self._obtener_token_checkout()
        self.client.post(reverse("confirmar_compra"), self._datos_cliente(token))

        pedido = Pedido.objects.latest("id")
        detalle = pedido.detalles.first()
        self.assertEqual(detalle.talle, "S")
        self.assertEqual(detalle.variante, self.var_aeris_s)

        # Eliminar la variante
        self.var_aeris_s.delete()

        detalle.refresh_from_db()
        self.assertIsNone(detalle.variante)  # on_delete=SET_NULL
        self.assertEqual(detalle.talle, "S")  # El snapshot del talle sigue intacto
        self.assertIn("Talle S", str(detalle))

    @patch("productos.views.crear_orden_mercadopago")
    def test_12_compatibilidad_checkout_carrito_legado(self, mock_mp):
        """Verifica que un carrito legado sin variante se procese en checkout sin error."""
        mock_mp.return_value = {"id": "mp_leg", "checkout_url": "https://mp.com"}

        prenda_legada = Prenda.objects.create(
            nombre="Pañuelo Vintage",
            precio=Decimal("4000.00"),
            stock=5,
            disponible=True,
        )

        session = self.client.session
        session["carrito"] = {str(prenda_legada.id): 2}
        session.save()

        token = self._obtener_token_checkout()
        res = self.client.post(reverse("confirmar_compra"), self._datos_cliente(token))
        self.assertEqual(res.status_code, 302)

        pedido = Pedido.objects.latest("id")
        self.assertEqual(pedido.total, Decimal("8000.00"))
        prenda_legada.refresh_from_db()
        self.assertEqual(prenda_legada.stock, 3)

    def test_13_integracion_mercado_pago_items_con_talle(self):
        """Verifica que obtener_items_pedido incluya el talle en el título del artículo para Mercado Pago."""
        from .views import obtener_items_pedido

        pedido = Pedido.objects.create(
            nombre_cliente="Ana Lopez",
            email_cliente="ana@example.com",
            direccion="Calle 456",
            total=Decimal("15000.00"),
        )
        DetallePedido.objects.create(
            pedido=pedido,
            prenda=self.prenda_aeris,
            variante=self.var_aeris_m,
            talle="M",
            nombre_prenda=self.prenda_aeris.nombre,
            precio_unitario=self.prenda_aeris.precio,
            cantidad=1,
            subtotal=Decimal("15000.00"),
        )

        items = obtener_items_pedido(pedido)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["title"], "Remera Aeris Polartec (Talle M)")
        self.assertEqual(items[0]["quantity"], 1)
        self.assertEqual(items[0]["unit_price"], "15000.00")






class GaleriaImagenesProductoTests(TestCase):
    """Tests para la galería de 1 a 3 fotografías por producto."""

    def _crear_imagen_prueba(self, nombre="test.png"):
        from django.core.files.uploadedfile import SimpleUploadedFile
        # PNG 1x1 válido mínimo
        png_bytes = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\x0f\x00"
            b"\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        return SimpleUploadedFile(nombre, png_bytes, content_type="image/png")

    def setUp(self):
        from productos.models import Prenda
        self.prenda = Prenda.objects.create(
            nombre="Zapatilla Galería",
            precio=150000,
            stock=5,
            categoria="calzado",
            disponible=True,
            imagen=self._crear_imagen_prueba("principal.png"),
        )

    def test_01_producto_una_sola_fotografia_sin_miniaturas(self):
        from django.urls import reverse
        resp = self.client.get(reverse("detalle_prenda", args=[self.prenda.id]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'id="galeria-imagen-principal"')
        self.assertNotContains(resp, 'class="galeria-miniaturas"')

    def test_02_y_03_producto_con_dos_y_tres_fotografias(self):
        from django.urls import reverse
        from productos.models import ImagenPrenda
        ImagenPrenda.objects.create(prenda=self.prenda, imagen=self._crear_imagen_prueba("extra1.png"), orden=1)
        resp2 = self.client.get(reverse("detalle_prenda", args=[self.prenda.id]))
        self.assertEqual(resp2.status_code, 200)
        self.assertEqual(len(resp2.context["imagenes_galeria"]), 2)
        self.assertContains(resp2, 'class="galeria-miniaturas"')

        ImagenPrenda.objects.create(prenda=self.prenda, imagen=self._crear_imagen_prueba("extra2.png"), orden=2)
        resp3 = self.client.get(reverse("detalle_prenda", args=[self.prenda.id]))
        self.assertEqual(resp3.status_code, 200)
        self.assertEqual(len(resp3.context["imagenes_galeria"]), 3)

    def test_04_rechazo_cuarta_fotografia(self):
        from django.core.exceptions import ValidationError
        from productos.models import ImagenPrenda
        ImagenPrenda.objects.create(prenda=self.prenda, imagen=self._crear_imagen_prueba("e1.png"), orden=1)
        ImagenPrenda.objects.create(prenda=self.prenda, imagen=self._crear_imagen_prueba("e2.png"), orden=2)
        with self.assertRaises(ValidationError):
            ImagenPrenda.objects.create(prenda=self.prenda, imagen=self._crear_imagen_prueba("e3.png"), orden=3)

    def test_05_producto_sin_imagenes_muestra_fallback(self):
        from django.urls import reverse
        from productos.models import Prenda
        p_sin = Prenda.objects.create(nombre="Sin Foto", precio=1000, stock=1, categoria="otros", disponible=True)
        resp = self.client.get(reverse("detalle_prenda", args=[p_sin.id]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Imagen no disponible")
