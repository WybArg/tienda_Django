from django.test import TestCase, Client
from django.utils import timezone
from datetime import timedelta
from decimal import Decimal
import json
from unittest.mock import patch, MagicMock

from productos.models import Prenda
from agente_ia.models import (
    Conversacion,
    Mensaje,
    Presupuesto,
    DetallePresupuesto,
    VerificacionEmailPresupuesto,
)
from agente_ia.services import (
    consultar_presupuestos_anteriores,
    preparar_modificacion_presupuesto_anterior,
    modificar_presupuesto_pendiente,
    confirmar_presupuesto_pendiente,
    cancelar_presupuesto_pendiente,
    conversar_con_agente,
    enviar_codigo_verificacion_presupuestos,
)
from django.core.exceptions import ValidationError


class PresupuestosAnterioresFlowTest(TestCase):
    def setUp(self):
        self.client = Client()

        # Crear prendas en el catálogo
        self.campera = Prenda.objects.create(
            nombre="Campera Nike Club Pro Hombre",
            descripcion="Campera de abrigo",
            categoria="hombre",
            precio=Decimal("35000.00"),
            stock=10,
            disponible=True,
        )

        self.remera = Prenda.objects.create(
            nombre="Remera Algodón Básica",
            descripcion="Remera básica",
            categoria="hombre",
            precio=Decimal("15000.00"),
            stock=20,
            disponible=True,
        )

        # Crear una conversación
        self.session = self.client.session
        self.session.save()
        self.session_key = self.session.session_key

        self.conversacion = Conversacion.objects.create(
            session_key=self.session_key,
            nombre_cliente="Cliente Test",
            email_cliente="test@example.com",
            estado="abierta",
        )

        # Crear un presupuesto histórico (#3 o con id específico)
        self.presupuesto_hist = Presupuesto.objects.create(
            conversacion=self.conversacion,
            nombre_cliente="Cliente Test",
            email_cliente="test@example.com",
            estado="aceptado",
            observaciones="Presupuesto histórico original",
        )
        self.detalle_hist = DetallePresupuesto.objects.create(
            presupuesto=self.presupuesto_hist,
            prenda=self.campera,
            cantidad=3,
            precio_unitario=Decimal("35000.00"),
        )

        # Presupuesto de otro cliente
        self.presupuesto_ajeno = Presupuesto.objects.create(
            nombre_cliente="Otro Cliente",
            email_cliente="otro@example.com",
            estado="aceptado",
        )
        DetallePresupuesto.objects.create(
            presupuesto=self.presupuesto_ajeno,
            prenda=self.campera,
            cantidad=1,
            precio_unitario=Decimal("35000.00"),
        )

    def _crear_verificacion(self, email="test@example.com", vigente=True):
        ahora = timezone.now()
        expiracion = ahora + timedelta(hours=24) if vigente else ahora - timedelta(minutes=1)
        return VerificacionEmailPresupuesto.objects.create(
            session_key=self.session_key,
            email=email,
            codigo_hash="hash_de_prueba",
            fecha_expiracion=expiracion,
            usado=True,
            verificado=vigente,
        )

    def test_verificacion_requerida_para_consultar(self):
        """Sin verificación vigente, consultar_presupuestos_anteriores debe fallar."""
        with self.assertRaises(ValidationError) as ctx:
            consultar_presupuestos_anteriores(self.conversacion.id)
        self.assertIn("verificar tu correo", str(ctx.exception))

    def test_verificacion_requerida_para_modificar(self):
        """Sin verificación vigente, preparar_modificacion_presupuesto_anterior debe fallar."""
        with self.assertRaises(ValidationError) as ctx:
            preparar_modificacion_presupuesto_anterior(
                self.conversacion.id,
                self.presupuesto_hist.id,
            )
        self.assertIn("verificar tu correo", str(ctx.exception))

    def test_verificacion_vencida_no_autoriza(self):
        """Si la verificación expiró, no debe permitir consultar ni modificar."""
        self._crear_verificacion(vigente=False)

        with self.assertRaises(ValidationError):
            consultar_presupuestos_anteriores(self.conversacion.id)

        with self.assertRaises(ValidationError):
            preparar_modificacion_presupuesto_anterior(
                self.conversacion.id,
                self.presupuesto_hist.id,
            )

    def test_comprobar_id_presupuesto_inexistente(self):
        """El presupuesto debe existir en la base de datos."""
        self._crear_verificacion(vigente=True)
        with self.assertRaises(ValidationError) as ctx:
            preparar_modificacion_presupuesto_anterior(
                self.conversacion.id,
                99999,
            )
        self.assertIn("no existe", str(ctx.exception).lower())

    def test_comprobar_id_presupuesto_de_otro_correo(self):
        """No se puede preparar modificación de un presupuesto ajeno."""
        self._crear_verificacion(vigente=True)
        with self.assertRaises(ValidationError) as ctx:
            preparar_modificacion_presupuesto_anterior(
                self.conversacion.id,
                self.presupuesto_ajeno.id,
            )
        self.assertIn("no corresponde", str(ctx.exception).lower())

    def test_preparar_modificacion_con_id_formato_string(self):
        """Debe aceptar identificadores con formatos como '#3' o '3'."""
        self._crear_verificacion(vigente=True)
        resultado = preparar_modificacion_presupuesto_anterior(
            self.conversacion.id,
            f"#{self.presupuesto_hist.id}",
        )
        self.assertTrue(resultado["preparado"])
        self.assertEqual(resultado["presupuesto_original"], self.presupuesto_hist.id)
        self.assertEqual(len(resultado["productos"]), 1)
        self.assertEqual(resultado["total"], "105000.00")

    def test_preparar_modificacion_usa_precios_y_stock_actuales(self):
        """La nueva propuesta debe tomar precios vigentes del catálogo."""
        self._crear_verificacion(vigente=True)

        # Modificamos el precio actual de la prenda en catálogo
        self.campera.precio = Decimal("40000.00")
        self.campera.save()

        resultado = preparar_modificacion_presupuesto_anterior(
            self.conversacion.id,
            self.presupuesto_hist.id,
        )

        self.assertTrue(resultado["preparado"])
        prod = resultado["productos"][0]
        self.assertEqual(prod["precio"], "40000.00")
        self.assertEqual(prod["subtotal"], "120000.00")
        self.assertEqual(resultado["total"], "120000.00")

        # El presupuesto original NO cambió su precio ni total
        self.presupuesto_hist.refresh_from_db()
        self.assertEqual(self.presupuesto_hist.total, Decimal("105000.00"))

        # El stock no se descontó
        self.campera.refresh_from_db()
        self.assertEqual(self.campera.stock, 10)

    def test_propuesta_preparada_no_modifica_original_ni_descuenta_stock(self):
        """El presupuesto original permanece intacto hasta confirmación."""
        self._crear_verificacion(vigente=True)

        stock_inicial = self.campera.stock
        total_original = self.presupuesto_hist.total

        resultado = preparar_modificacion_presupuesto_anterior(
            self.conversacion.id,
            self.presupuesto_hist.id,
        )

        self.assertTrue(resultado["preparado"])

        # Presupuesto original intacto
        self.presupuesto_hist.refresh_from_db()
        self.assertEqual(self.presupuesto_hist.total, total_original)
        self.assertEqual(self.presupuesto_hist.detalles.count(), 1)

        # Stock intacto
        self.campera.refresh_from_db()
        self.assertEqual(self.campera.stock, stock_inicial)

        # Verificamos que la conversación tenga la propuesta en espera de confirmación
        self.conversacion.refresh_from_db()
        pendiente = self.conversacion.datos_presupuesto_pendiente
        self.assertEqual(pendiente["estado"], "esperando_confirmacion")
        self.assertEqual(pendiente["presupuesto_original_id"], self.presupuesto_hist.id)

    def test_consulta_directa_vs_modificacion_en_views(self):
        """
        En views.py:
        - Consultas de historial deben responder con el historial directamente.
        - Solicitudes de modificación NO deben ser interceptadas por el bloque de consulta directa.
        """
        self._crear_verificacion(vigente=True)

        # 1. Consulta explícita del historial: debe devolver historial directamente
        response = self.client.post(
            "/chat/enviar/",
            data={
                "conversacion_id": self.conversacion.id,
                "mensaje": "Quiero consultar mis presupuestos anteriores",
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        datos = response.json()
        self.assertIn("Encontré 1 presupuesto(s)", datos["respuesta"])
        self.assertIn(f"Presupuesto #{self.presupuesto_hist.id}", datos["respuesta"])

        # 2. Solicitud de modificación: NO debe responder directamente con el historial, debe llegar a Groq
        with patch("agente_ia.views.conversar_con_agente") as mock_groq:
            mock_groq.return_value = "Respuesta simulada de Groq para modificación"

            response_mod = self.client.post(
                "/chat/enviar/",
                data={
                    "conversacion_id": self.conversacion.id,
                    "mensaje": f"Quiero modificar el presupuesto anterior #{self.presupuesto_hist.id}",
                },
                content_type="application/json",
            )
            self.assertEqual(response_mod.status_code, 200)
            mock_groq.assert_called_once()
            datos_mod = response_mod.json()
            self.assertEqual(datos_mod["respuesta"], "Respuesta simulada de Groq para modificación")

    def test_confirmacion_explicita_crea_nuevo_presupuesto(self):
        """
        Al enviar 'CONFIRMAR PRESUPUESTO', se genera un nuevo presupuesto y el original no cambia.
        """
        self._crear_verificacion(vigente=True)

        preparar_modificacion_presupuesto_anterior(
            self.conversacion.id,
            self.presupuesto_hist.id,
        )

        response = self.client.post(
            "/chat/enviar/",
            data={
                "conversacion_id": self.conversacion.id,
                "mensaje": "CONFIRMAR PRESUPUESTO",
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        datos = response.json()
        self.assertIn("se creó correctamente", datos["respuesta"])

        # Comprobar que existe un NUEVO presupuesto
        presupuestos = Presupuesto.objects.filter(email_cliente="test@example.com")
        self.assertEqual(presupuestos.count(), 2)

        # El original sigue existiendo intacto
        self.presupuesto_hist.refresh_from_db()
        self.assertEqual(self.presupuesto_hist.id, self.presupuesto_hist.id)
        self.assertEqual(self.presupuesto_hist.total, Decimal("105000.00"))

    def test_reproduccion_modificar_de_3_a_2_unidades_persistencia_total_y_stock(self):
        """
        Reproduce exactamente el caso solicitado:
        1. Presupuesto original #3: Campera Nike Club Pro Hombre x 3 ($35.000 c/u, total $105.000). Stock = 10.
        2. Preparar propuesta a partir del presupuesto anterior #3.
        3. Modificar la cantidad de 3 a 2.
        4. Verificar que datos_presupuesto_pendiente guarda cantidad: 2 (no 3), presupuesto_original_id: 3.
        5. Comprobar total: $70.000 con precios de catálogo.
        6. Confirmar que el presupuesto original #3 permanece intacto (3 unidades, $105.000).
        7. Confirmar que el stock no se modificó (permanece en 10).
        8. Confirmar que al escribir 'CONFIRMAR PRESUPUESTO' se crea el nuevo presupuesto definitivo con 2 unidades y $70.000.
        """
        self._crear_verificacion(vigente=True)

        # 1. Preparar propuesta a partir del presupuesto histórico
        res_prep = preparar_modificacion_presupuesto_anterior(
            self.conversacion.id,
            self.presupuesto_hist.id,
        )
        self.assertTrue(res_prep["preparado"])
        self.assertEqual(res_prep["total"], "105000.00")

        # 2. Modificar cantidad de 3 a 2 unidades
        resultado_mod = modificar_presupuesto_pendiente(
            conversacion_id=self.conversacion.id,
            items=[{"prenda_id": self.campera.id, "cantidad": 2}],
        )
        self.assertTrue(resultado_mod["guardado"])
        self.assertEqual(resultado_mod["total"], "70000.00")

        # 3. Verificar el JSON persistido en Conversacion.datos_presupuesto_pendiente
        self.conversacion.refresh_from_db()
        pendiente = self.conversacion.datos_presupuesto_pendiente
        self.assertIsNotNone(pendiente)
        self.assertEqual(pendiente["estado"], "esperando_confirmacion")
        self.assertEqual(pendiente["presupuesto_original_id"], self.presupuesto_hist.id)
        self.assertEqual(len(pendiente["items"]), 1)
        self.assertEqual(pendiente["items"][0]["prenda_id"], self.campera.id)
        # La cantidad debe ser 2, NO 3
        self.assertEqual(pendiente["items"][0]["cantidad"], 2)

        # 4. El presupuesto original #3 debe permanecer intacto con 3 unidades y $105.000
        self.presupuesto_hist.refresh_from_db()
        self.assertEqual(self.presupuesto_hist.total, Decimal("105000.00"))
        detalles_orig = list(self.presupuesto_hist.detalles.all())
        self.assertEqual(len(detalles_orig), 1)
        self.assertEqual(detalles_orig[0].cantidad, 3)

        # 5. El stock no debe modificarse
        self.campera.refresh_from_db()
        self.assertEqual(self.campera.stock, 10)

        # 6. Confirmación definitiva solo al escribir CONFIRMAR PRESUPUESTO
        res_conf = self.client.post(
            "/chat/enviar/",
            data={
                "conversacion_id": self.conversacion.id,
                "mensaje": "CONFIRMAR PRESUPUESTO",
            },
            content_type="application/json",
        )
        self.assertEqual(res_conf.status_code, 200)

        # Se debe haber creado un nuevo presupuesto con 2 unidades y total $70.000
        nuevo_presupuesto = Presupuesto.objects.filter(
            email_cliente="test@example.com"
        ).exclude(id=self.presupuesto_hist.id).first()
        self.assertIsNotNone(nuevo_presupuesto)
        self.assertEqual(nuevo_presupuesto.total, Decimal("70000.00"))
        detalle_nuevo = nuevo_presupuesto.detalles.first()
        self.assertEqual(detalle_nuevo.cantidad, 2)
        self.assertEqual(detalle_nuevo.subtotal, Decimal("70000.00"))

        # El original sigue intacto
        self.presupuesto_hist.refresh_from_db()
        self.assertEqual(self.presupuesto_hist.total, Decimal("105000.00"))
        self.assertEqual(self.presupuesto_hist.detalles.first().cantidad, 3)

        # El stock sigue sin descontarse por tratarse de un presupuesto
        self.campera.refresh_from_db()
        self.assertEqual(self.campera.stock, 10)

    @patch("agente_ia.services.obtener_cliente_groq")
    def test_conversar_con_agente_ejecuta_modificar_presupuesto_y_persiste(self, mock_obtener_cliente):
        """
        Verifica que al interactuar mediante conversar_con_agente, cuando el modelo
        llama a modificar_presupuesto, la modificación queda efectivamente guardada
        en la base de datos con cantidad 2 y total $70.000.
        """
        self._crear_verificacion(vigente=True)

        preparar_modificacion_presupuesto_anterior(
            self.conversacion.id,
            self.presupuesto_hist.id,
        )

        # Mock de Groq: Primera llamada devuelve tool_call para modificar_presupuesto
        mock_tool_call = MagicMock()
        mock_tool_call.id = "call_modificar_1"
        mock_tool_call.function.name = "modificar_presupuesto"
        mock_tool_call.function.arguments = json.dumps({
            "items": [{"prenda_id": self.campera.id, "cantidad": 2}],
        })

        mock_resp_1 = MagicMock()
        mock_resp_1.choices = [
            MagicMock(message=MagicMock(tool_calls=[mock_tool_call], content=None))
        ]

        # Segunda llamada devuelve el texto final
        mock_resp_2 = MagicMock()
        mock_resp_2.choices = [
            MagicMock(message=MagicMock(
                tool_calls=[],
                content="Modifiqué la propuesta a 2 unidades de Campera Nike Club Pro Hombre. Total: $70.000. Escribí CONFIRMAR PRESUPUESTO para confirmar.",
            ))
        ]

        mock_groq = MagicMock()
        mock_groq.chat.completions.create.side_effect = [mock_resp_1, mock_resp_2]
        mock_obtener_cliente.return_value = mock_groq

        respuesta = conversar_con_agente(
            mensaje="cambiar la cantidad de 3 a 2",
            conversacion_id=self.conversacion.id,
        )

        self.assertIn("70.000", respuesta)

        # Verificar que quedó efectivamente persistido en la base de datos
        self.conversacion.refresh_from_db()
        pendiente = self.conversacion.datos_presupuesto_pendiente
        self.assertEqual(pendiente["items"][0]["cantidad"], 2)
        self.assertEqual(pendiente["presupuesto_original_id"], self.presupuesto_hist.id)

        # Original y stock sin cambios
        self.presupuesto_hist.refresh_from_db()
        self.assertEqual(self.presupuesto_hist.total, Decimal("105000.00"))
        self.campera.refresh_from_db()
        self.assertEqual(self.campera.stock, 10)

    @patch("agente_ia.services.obtener_cliente_groq")
    def test_conversar_con_agente_persiste_modificacion_si_modelo_omite_tool_call(self, mock_obtener_cliente):
        """
        Si el cliente pide 'cambiar la cantidad de 3 a 2' pero el modelo no emite tool_call
        directamente, el sistema persiste la modificación en la base de datos antes de responder
        al cliente.
        """
        self._crear_verificacion(vigente=True)

        preparar_modificacion_presupuesto_anterior(
            self.conversacion.id,
            self.presupuesto_hist.id,
        )

        # Mock: intento 0 retorna texto sin tool_calls
        mock_resp_0 = MagicMock()
        mock_resp_0.choices = [
            MagicMock(message=MagicMock(
                tool_calls=[],
                content="Entendido, cambio la cantidad a 2.",
            ))
        ]

        # intento 1 (luego de que el sistema persiste y pasa los datos) confirma
        mock_resp_1 = MagicMock()
        mock_resp_1.choices = [
            MagicMock(message=MagicMock(
                tool_calls=[],
                content="Propuesta modificada: 2 camperas por $70.000. Escribí CONFIRMAR PRESUPUESTO para confirmar.",
            ))
        ]

        mock_groq = MagicMock()
        mock_groq.chat.completions.create.side_effect = [mock_resp_0, mock_resp_1]
        mock_obtener_cliente.return_value = mock_groq

        respuesta = conversar_con_agente(
            mensaje="cambiar la cantidad de 3 a 2",
            conversacion_id=self.conversacion.id,
        )

        self.assertIn("70.000", respuesta)

        # En la BD debe estar efectivamente guardado con cantidad 2
        self.conversacion.refresh_from_db()
        pendiente = self.conversacion.datos_presupuesto_pendiente
        self.assertEqual(pendiente["items"][0]["cantidad"], 2)
        self.assertEqual(pendiente["presupuesto_original_id"], self.presupuesto_hist.id)

    @patch("agente_ia.services.obtener_cliente_groq")
    def test_sistema_evita_afirmar_modificacion_si_falla_o_no_se_guarda(self, mock_obtener_cliente):
        """
        Requisito 5: Si el modelo intenta modificar con cantidad que supera stock
        o la herramienta falla, el sistema debe evitar afirmar que la modificación fue guardada.
        """
        self._crear_verificacion(vigente=True)

        preparar_modificacion_presupuesto_anterior(
            self.conversacion.id,
            self.presupuesto_hist.id,
        )

        # Mock de Groq llamando a modificar_presupuesto con cantidad 999 (supera stock de 10)
        mock_tool_call = MagicMock()
        mock_tool_call.id = "call_error_stock"
        mock_tool_call.function.name = "modificar_presupuesto"
        mock_tool_call.function.arguments = json.dumps({
            "items": [{"prenda_id": self.campera.id, "cantidad": 999}],
        })

        mock_resp_1 = MagicMock()
        mock_resp_1.choices = [
            MagicMock(message=MagicMock(tool_calls=[mock_tool_call], content=None))
        ]

        # En el siguiente turno el modelo intenta afirmar que se modificó
        mock_resp_2 = MagicMock()
        mock_resp_2.choices = [
            MagicMock(message=MagicMock(
                tool_calls=[],
                content="Listo, modifiqué la propuesta a 999 camperas. Total: $34.965.000.",
            ))
        ]

        mock_groq = MagicMock()
        mock_groq.chat.completions.create.side_effect = [mock_resp_1, mock_resp_2]
        mock_obtener_cliente.return_value = mock_groq

        respuesta = conversar_con_agente(
            mensaje="cambiar la cantidad a 999",
            conversacion_id=self.conversacion.id,
        )

        # El sistema debe haber evitado afirmar que se modificó y comunicar el error
        self.assertIn("No se pudo guardar la modificación", respuesta)
        self.assertIn("Stock insuficiente", respuesta)

        # En la base de datos, la propuesta debe conservar la cantidad anterior (3)
        self.conversacion.refresh_from_db()
        pendiente = self.conversacion.datos_presupuesto_pendiente
        self.assertEqual(pendiente["items"][0]["cantidad"], 3)

    def test_modificar_presupuesto_pendiente_normalizacion_de_argumentos(self):
        """
        Prueba que modificar_presupuesto_pendiente maneje identificadores y cantidades
        como strings numéricos y omisiones cuando hay un solo producto en la propuesta.
        """
        self._crear_verificacion(vigente=True)
        preparar_modificacion_presupuesto_anterior(
            self.conversacion.id,
            self.presupuesto_hist.id,
        )

        # 1. Cantidad y prenda_id como strings
        res = modificar_presupuesto_pendiente(
            conversacion_id=self.conversacion.id,
            items=[{"prenda_id": str(self.campera.id), "cantidad": "2"}],
        )
        self.assertEqual(res["total"], "70000.00")

        # 2. Sin prenda_id (propuesta de un solo producto)
        res2 = modificar_presupuesto_pendiente(
            conversacion_id=self.conversacion.id,
            items=[{"cantidad": 1}],
        )
        self.assertEqual(res2["total"], "35000.00")

        # 3. Con nombre en lugar de prenda_id
        res3 = modificar_presupuesto_pendiente(
            conversacion_id=self.conversacion.id,
            items=[{"nombre": "Campera Nike Club Pro Hombre", "cantidad": 2}],
        )
        self.assertEqual(res3["total"], "70000.00")


class DescargaPresupuestoPdfObligatoriasTest(TestCase):
    """
    Pruebas obligatorias solicitadas para verificar la solución definitiva
    del problema de descarga de presupuestos PDF:
    1. Solicitar descarga de presupuesto existente y comprobar que contiene su ID real.
    2. Solicitar descarga sin indicar número y comprobar que pide elegir uno del historial.
    3. Intentar descargar un presupuesto inexistente.
    4. Intentar descargar un presupuesto perteneciente a otro correo.
    5. Probar sin verificación de correo.
    6. Confirmar que el enlace corresponde a /chat/presupuestos/<ID>/pdf/.
    7. Comprobar que el PDF se descarga correctamente.
    8. Comprobar que Groq no puede generar una URL alternativa cuando se solicita una descarga.
    """

    def setUp(self):
        self.client = Client()

        self.session = self.client.session
        self.session.save()
        self.session_key = self.session.session_key

        self.campera = Prenda.objects.create(
            nombre="Campera Nike Club Pro Hombre",
            descripcion="Campera de abrigo",
            categoria="hombre",
            precio=Decimal("35000.00"),
            stock=10,
            disponible=True,
        )

        self.conversacion = Conversacion.objects.create(
            session_key=self.session_key,
            nombre_cliente="Cliente Test",
            email_cliente="test@example.com",
            estado="abierta",
        )

        self.presupuesto_propio = Presupuesto.objects.create(
            conversacion=self.conversacion,
            nombre_cliente="Cliente Test",
            email_cliente="test@example.com",
            estado="aceptado",
            observaciones="Presupuesto existente de prueba",
        )
        DetallePresupuesto.objects.create(
            presupuesto=self.presupuesto_propio,
            prenda=self.campera,
            cantidad=2,
            precio_unitario=Decimal("35000.00"),
        )

        self.presupuesto_ajeno = Presupuesto.objects.create(
            nombre_cliente="Otro Cliente",
            email_cliente="otro@example.com",
            estado="aceptado",
        )
        DetallePresupuesto.objects.create(
            presupuesto=self.presupuesto_ajeno,
            prenda=self.campera,
            cantidad=1,
            precio_unitario=Decimal("35000.00"),
        )

    def _verificar_correo(self, email="test@example.com", vigente=True):
        ahora = timezone.now()
        expiracion = ahora + timedelta(hours=24) if vigente else ahora - timedelta(minutes=1)
        return VerificacionEmailPresupuesto.objects.create(
            session_key=self.session_key,
            email=email,
            codigo_hash="hash_de_prueba",
            fecha_expiracion=expiracion,
            usado=True,
            verificado=vigente,
        )

    def test_1_solicitar_descarga_existente_con_id_real(self):
        """1. Solicitar la descarga de un presupuesto existente y comprobar que el enlace contiene su ID real."""
        self._verificar_correo()

        response = self.client.post(
            "/chat/enviar/",
            data={
                "conversacion_id": self.conversacion.id,
                "mensaje": f"Quiero descargar el presupuesto {self.presupuesto_propio.id} en PDF",
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        datos = response.json()
        enlace_esperado = f"/chat/presupuestos/{self.presupuesto_propio.id}/pdf/"
        self.assertIn(enlace_esperado, datos["respuesta"])
        self.assertIn(f"#{self.presupuesto_propio.id}", datos["respuesta"])

        # Verificar que el mensaje se guardó en la base de datos
        ultimo_mensaje = self.conversacion.mensajes.order_by("id").last()
        self.assertEqual(ultimo_mensaje.tipo, "agente")
        self.assertIn(enlace_esperado, ultimo_mensaje.contenido)

    def test_2_solicitar_descarga_sin_indicar_numero_pide_elegir_del_historial(self):
        """2. Solicitar la descarga sin indicar un número y comprobar que pide elegir un presupuesto del historial."""
        self._verificar_correo()

        # Primer mensaje sin número
        response = self.client.post(
            "/chat/enviar/",
            data={
                "conversacion_id": self.conversacion.id,
                "mensaje": "Quiero descargar mi presupuesto en PDF",
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        datos = response.json()
        self.assertIn("Encontré 1 presupuesto(s)", datos["respuesta"])
        self.assertIn(f"Presupuesto #{self.presupuesto_propio.id}", datos["respuesta"])
        self.assertIn("¿Cuál de estos presupuestos deseás descargar en PDF?", datos["respuesta"])

        # Respuesta posterior del cliente indicando el número
        response_elegir = self.client.post(
            "/chat/enviar/",
            data={
                "conversacion_id": self.conversacion.id,
                "mensaje": f"el {self.presupuesto_propio.id}",
            },
            content_type="application/json",
        )
        self.assertEqual(response_elegir.status_code, 200)
        datos_elegir = response_elegir.json()
        enlace_esperado = f"/chat/presupuestos/{self.presupuesto_propio.id}/pdf/"
        self.assertIn(enlace_esperado, datos_elegir["respuesta"])

    def test_3_intentar_descargar_presupuesto_inexistente(self):
        """3. Intentar descargar un presupuesto inexistente muestra el error correspondiente."""
        self._verificar_correo()

        response = self.client.post(
            "/chat/enviar/",
            data={
                "conversacion_id": self.conversacion.id,
                "mensaje": "Quiero descargar el presupuesto 999999 en PDF",
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        datos = response.json()
        self.assertIn("No se encontró ese presupuesto en tu historial", datos["respuesta"])
        self.assertNotIn("http://", datos["respuesta"])
        self.assertNotIn("https://", datos["respuesta"])

    def test_4_intentar_descargar_presupuesto_de_otro_correo(self):
        """4. Intentar descargar un presupuesto perteneciente a otro correo muestra el error correspondiente."""
        self._verificar_correo(email="test@example.com")

        response = self.client.post(
            "/chat/enviar/",
            data={
                "conversacion_id": self.conversacion.id,
                "mensaje": f"Descargar presupuesto #{self.presupuesto_ajeno.id}",
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        datos = response.json()
        self.assertIn("No se encontró ese presupuesto en tu historial", datos["respuesta"])
        self.assertNotIn(f"/chat/presupuestos/{self.presupuesto_ajeno.id}/pdf/", datos["respuesta"])

    def test_5_probar_sin_verificacion_de_correo(self):
        """5. Probar sin verificación de correo mantiene el mecanismo actual de verificación."""
        # Sin verificación
        response = self.client.post(
            "/chat/enviar/",
            data={
                "conversacion_id": self.conversacion.id,
                "mensaje": f"Descargar presupuesto {self.presupuesto_propio.id} en PDF",
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        datos = response.json()
        self.assertIn("debés verificar tu correo", datos["respuesta"].lower())
        self.assertNotIn("/chat/presupuestos/", datos["respuesta"])

    def test_6_confirmar_enlace_generado_corresponde_a_ruta_exacta(self):
        """6. Confirmar que el enlace generado corresponde exactamente a /chat/presupuestos/<ID>/pdf/."""
        from django.urls import reverse
        self._verificar_correo()

        ruta_esperada = reverse(
            "agente_ia:descargar_presupuesto_pdf",
            kwargs={"presupuesto_id": self.presupuesto_propio.id},
        )
        self.assertEqual(ruta_esperada, f"/chat/presupuestos/{self.presupuesto_propio.id}/pdf/")

        response = self.client.post(
            "/chat/enviar/",
            data={
                "conversacion_id": self.conversacion.id,
                "mensaje": f"Descargar presupuesto #{self.presupuesto_propio.id}",
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        datos = response.json()
        self.assertIn(f"({ruta_esperada})", datos["respuesta"])

    def test_7_comprobar_pdf_se_descarga_correctamente(self):
        """7. Comprobar que el PDF se descarga correctamente desde la vista descargar_presupuesto_pdf."""
        self._verificar_correo()

        response = self.client.get(
            f"/chat/presupuestos/{self.presupuesto_propio.id}/pdf/"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertIn(
            f"attachment; filename=\"presupuesto_{self.presupuesto_propio.id}.pdf\"",
            response["Content-Disposition"],
        )
        contenido = b"".join(response.streaming_content)
        self.assertGreater(len(contenido), 0)
        self.assertTrue(contenido.startswith(b"%PDF"))

    @patch("agente_ia.services.obtener_cliente_groq")
    def test_8_groq_no_puede_generar_url_alternativa_cuando_se_solicita_descarga(self, mock_obtener_cliente):
        """8. Comprobar que Groq no puede generar una URL alternativa cuando se solicita una descarga."""
        self._verificar_correo()

        # Simulamos que Groq alucina enlaces inventados en su respuesta directa
        mock_resp = MagicMock()
        mock_resp.choices = [
            MagicMock(message=MagicMock(
                tool_calls=[],
                content=(
                    "Aquí tienes tu presupuesto: "
                    "https://presupuestos.tuDominio.com/presupuestos/2026/11/08/93668.pdf o "
                    "http://127.0.0.1:8000/api/v1/presupuestos/93668/pdf/"
                ),
            ))
        ]
        mock_groq = MagicMock()
        mock_groq.chat.completions.create.return_value = mock_resp
        mock_obtener_cliente.return_value = mock_groq

        # Si se invoca conversar_con_agente solicitando descarga de un presupuesto existente:
        respuesta = conversar_con_agente(
            mensaje=f"Quiero descargar el presupuesto {self.presupuesto_propio.id} en PDF",
            conversacion_id=self.conversacion.id,
        )

        # La respuesta NUNCA debe contener los dominios alucinados de Groq
        self.assertNotIn("presupuestos.tuDominio.com", respuesta)
        self.assertNotIn("api/v1", respuesta)
        self.assertNotIn("93668", respuesta)

        # Debe contener la ruta real de Django generada por reverse()
        ruta_real = f"/chat/presupuestos/{self.presupuesto_propio.id}/pdf/"
        self.assertIn(ruta_real, respuesta)


from django.core import mail


class ValidacionCorreoEnvioCodigoTest(TestCase):
    """
    Pruebas obligatorias para la validación de correos antes de enviar códigos de verificación:
    1. Correo asociado a un presupuesto existente: debe enviar el código correctamente.
    2. Correo inexistente: debe rechazar la solicitud sin enviar nada y sin crear registros.
    3. Correo con mayúsculas y minúsculas diferentes: debe reconocerlo insensible a mayúsculas/minúsculas.
    4. Correo con espacios al principio o al final: debe normalizarlo antes de compararlo.
    5. Correo válido pero sin presupuestos asociados: debe rechazarlo.
    6. Error del servidor SMTP: no debe afirmar que el código fue enviado.
    7. Solicitudes repetidas: debe conservar los límites actuales de envío de códigos (máximo 3 por hora).
    8. Integración con el agente Groq: el agente no puede afirmar que envió un código cuando el correo no existe.
    """

    def setUp(self):
        self.client = Client()

        self.session = self.client.session
        self.session.save()
        self.session_key = self.session.session_key

        self.conversacion = Conversacion.objects.create(
            session_key=self.session_key,
            nombre_cliente="Walter Test",
            email_cliente="walter.real@example.com",
            estado="abierta",
        )

        self.campera = Prenda.objects.create(
            nombre="Campera Nike Pro",
            descripcion="Campera de abrigo",
            categoria="hombre",
            precio=Decimal("35000.00"),
            stock=10,
            disponible=True,
        )

        # Presupuesto existente asociado al correo registrado
        self.presupuesto = Presupuesto.objects.create(
            conversacion=self.conversacion,
            nombre_cliente="Walter Test",
            email_cliente="walter.real@example.com",
            estado="aceptado",
        )
        DetallePresupuesto.objects.create(
            presupuesto=self.presupuesto,
            prenda=self.campera,
            cantidad=1,
            precio_unitario=Decimal("35000.00"),
        )

    def test_1_correo_asociado_a_presupuesto_existente_envia_codigo(self):
        """1. Correo asociado a un presupuesto existente: debe enviar el código correctamente."""
        mail.outbox = []

        resultado = enviar_codigo_verificacion_presupuestos(
            conversacion_id=self.conversacion.id,
            email="walter.real@example.com",
        )

        self.assertTrue(resultado["enviado"])
        self.assertEqual(resultado["email"], "walter.real@example.com")
        self.assertIn("enviamos un código de verificación", resultado["mensaje"])

        # Verifica que se envió el correo SMTP
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["walter.real@example.com"])
        self.assertIn("Código de verificación", mail.outbox[0].subject)

        # Verifica que se creó el registro de verificación pendiente
        verif = VerificacionEmailPresupuesto.objects.filter(
            session_key=self.session_key,
            email="walter.real@example.com",
            usado=False,
            verificado=False,
        ).first()
        self.assertIsNotNone(verif)
        self.assertTrue(verif.fecha_expiracion > timezone.now())

    def test_2_correo_inexistente_rechaza_sin_enviar_nada_ni_crear_registros(self):
        """2. Correo inexistente: debe rechazar la solicitud sin enviar nada ni crear registros."""
        mail.outbox = []
        conteo_inicial_verificaciones = VerificacionEmailPresupuesto.objects.count()

        with self.assertRaises(ValidationError) as ctx:
            enviar_codigo_verificacion_presupuestos(
                conversacion_id=self.conversacion.id,
                email="walter_x@gmail.com",
            )

        self.assertIn("No encontramos presupuestos asociados a ese correo electrónico", str(ctx.exception))

        # No debe enviar ningún correo
        self.assertEqual(len(mail.outbox), 0)

        # No debe crear registros de verificación pendientes
        self.assertEqual(VerificacionEmailPresupuesto.objects.count(), conteo_inicial_verificaciones)

    def test_3_correo_con_mayusculas_y_minusculas_diferentes(self):
        """3. Correo con mayúsculas y minúsculas diferentes: debe reconocerlo si corresponde al mismo registrado."""
        mail.outbox = []

        resultado = enviar_codigo_verificacion_presupuestos(
            conversacion_id=self.conversacion.id,
            email="WALTER.REAL@EXAMPLE.COM",
        )

        self.assertTrue(resultado["enviado"])
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["walter.real@example.com"])

    def test_4_correo_con_espacios_al_principio_o_al_final(self):
        """4. Correo con espacios al principio o al final: debe normalizarlo antes de compararlo."""
        mail.outbox = []

        resultado = enviar_codigo_verificacion_presupuestos(
            conversacion_id=self.conversacion.id,
            email="   walter.real@example.com   ",
        )

        self.assertTrue(resultado["enviado"])
        self.assertEqual(resultado["email"], "walter.real@example.com")
        self.assertEqual(len(mail.outbox), 1)

    def test_5_correo_valido_pero_sin_presupuestos_asociados(self):
        """5. Correo válido sintácticamente pero sin presupuestos asociados: debe rechazarlo."""
        mail.outbox = []
        conteo_inicial = VerificacionEmailPresupuesto.objects.count()

        with self.assertRaises(ValidationError) as ctx:
            enviar_codigo_verificacion_presupuestos(
                conversacion_id=self.conversacion.id,
                email="usuario.valido.sin.presupuestos@dominio.com",
            )

        self.assertIn("No encontramos presupuestos asociados a ese correo electrónico", str(ctx.exception))
        self.assertEqual(len(mail.outbox), 0)
        self.assertEqual(VerificacionEmailPresupuesto.objects.count(), conteo_inicial)

    @patch("agente_ia.services.send_mail")
    def test_6_error_servidor_smtp_no_afirma_envio(self, mock_send_mail):
        """6. Error del servidor SMTP: no debe afirmar que el código fue enviado."""
        mock_send_mail.side_effect = Exception("Conexión SMTP rechazada por el servidor")

        with self.assertRaises(ValidationError) as ctx:
            enviar_codigo_verificacion_presupuestos(
                conversacion_id=self.conversacion.id,
                email="walter.real@example.com",
            )

        self.assertIn("No pudimos enviar el correo de verificación", str(ctx.exception))

        # El código creado debe haber sido invalidado para no quedar usable
        verif_pendiente = VerificacionEmailPresupuesto.objects.filter(
            session_key=self.session_key,
            email="walter.real@example.com",
            usado=False,
        ).first()
        self.assertIsNone(verif_pendiente)

    def test_7_solicitudes_repetidas_conserva_limite_3_por_hora(self):
        """7. Solicitudes repetidas: debe conservar los límites actuales de envío de códigos (máx 3 por hora)."""
        mail.outbox = []

        # Intentos 1, 2 y 3 deben tener éxito
        for _ in range(3):
            res = enviar_codigo_verificacion_presupuestos(
                conversacion_id=self.conversacion.id,
                email="walter.real@example.com",
            )
            self.assertTrue(res["enviado"])

        self.assertEqual(len(mail.outbox), 3)

        # El intento 4 en la misma hora debe ser rechazado por límite
        with self.assertRaises(ValidationError) as ctx:
            enviar_codigo_verificacion_presupuestos(
                conversacion_id=self.conversacion.id,
                email="walter.real@example.com",
            )

        self.assertIn("Alcanzaste el límite de solicitudes", str(ctx.exception))
        self.assertEqual(len(mail.outbox), 3)

    @patch("agente_ia.services.obtener_cliente_groq")
    def test_8_agente_ia_no_afirma_envio_cuando_correo_no_existe(self, mock_obtener_cliente):
        """8. Integración: cuando el correo no existe, el agente devuelve el error y no afirma haber enviado nada."""
        mail.outbox = []

        # Simulamos que Groq decide llamar a solicitar_codigo_verificacion con correo inexistente
        mock_tool_call = MagicMock()
        mock_tool_call.id = "call_solicitar_codigo_1"
        mock_tool_call.function.name = "solicitar_codigo_verificacion"
        mock_tool_call.function.arguments = json.dumps({"email": "walter_x@gmail.com"})

        mock_resp_1 = MagicMock()
        mock_resp_1.choices = [
            MagicMock(message=MagicMock(tool_calls=[mock_tool_call], content=None))
        ]

        mock_groq = MagicMock()
        mock_groq.chat.completions.create.return_value = mock_resp_1
        mock_obtener_cliente.return_value = mock_groq

        respuesta = conversar_con_agente(
            mensaje="Mi correo es walter_x@gmail.com",
            conversacion_id=self.conversacion.id,
        )

        # La respuesta debe comunicar el error de que no se encontraron presupuestos
        self.assertIn("No encontramos presupuestos asociados a ese correo electrónico", respuesta)

        # NO debe afirmar haber enviado un código
        self.assertNotIn("Te envié un código", respuesta)
        self.assertNotIn("te enviamos un código", respuesta.lower())

        # No se envió ningún correo
        self.assertEqual(len(mail.outbox), 0)


class PersistenciaChatTest(TestCase):
    def setUp(self):
        self.client = Client()
        self.campera = Prenda.objects.create(
            nombre="Campera Nike Club Pro",
            descripcion="Campera de abrigo para hombre",
            categoria="hombre",
            precio=Decimal("35000.00"),
            stock=10,
            disponible=True,
        )

    def _mock_conversar(self, respuestas):
        if isinstance(respuestas, str):
            respuestas = [respuestas]
        resp_iter = iter(respuestas)
        def _side_effect(mensaje, conversacion_id):
            conv = Conversacion.objects.get(id=conversacion_id)
            Mensaje.objects.create(conversacion=conv, tipo="cliente", contenido=mensaje)
            resp = next(resp_iter)
            Mensaje.objects.create(conversacion=conv, tipo="agente", contenido=resp)
            return resp
        return _side_effect

    @patch("agente_ia.views.conversar_con_agente")
    def test_prueba_1_abrir_chat_enviar_mensajes_navegar_catalogo_y_regresar(self, mock_conversar):
        """
        Prueba 1: Abrir el chat, enviar varios mensajes, navegar al catálogo y regresar.
        Debe aparecer todo el historial.
        """
        mock_conversar.side_effect = self._mock_conversar([
            "Tenemos la Campera Nike Club Pro disponible a $35.000.",
            "Cuesta $35.000 con stock de 10 unidades.",
        ])

        # 1. Abrir el chat
        resp_iniciar = self.client.get("/chat/iniciar/")
        self.assertEqual(resp_iniciar.status_code, 200)
        datos_iniciar = resp_iniciar.json()
        conv_id = datos_iniciar["conversacion_id"]
        identificador = datos_iniciar["identificador"]
        self.assertEqual(datos_iniciar["historial"], [])

        # 2. Enviar mensaje 1: Preguntar por campera
        resp_msg1 = self.client.post(
            "/chat/enviar/",
            data=json.dumps({"mensaje": "¿Tenés camperas?", "conversacion_id": conv_id}),
            content_type="application/json",
        )
        self.assertEqual(resp_msg1.status_code, 200)

        # 3. Enviar mensaje 2: Preguntar por precio
        resp_msg2 = self.client.post(
            "/chat/enviar/",
            data=json.dumps({"mensaje": "¿Cuánto sale la campera?", "conversacion_id": conv_id}),
            content_type="application/json",
        )
        self.assertEqual(resp_msg2.status_code, 200)

        # 4. Navegar al catálogo (GET lista_prendas)
        resp_catalogo = self.client.get("/")
        self.assertEqual(resp_catalogo.status_code, 200)

        # 5. Volver al chat (GET /chat/iniciar/)
        resp_volver = self.client.get("/chat/iniciar/")
        self.assertEqual(resp_volver.status_code, 200)
        datos_volver = resp_volver.json()

        # Debe ser la misma conversación
        self.assertEqual(datos_volver["conversacion_id"], conv_id)
        self.assertEqual(datos_volver["identificador"], identificador)

        # Debe tener todo el historial completo
        historial = datos_volver["historial"]
        self.assertEqual(len(historial), 4)
        self.assertEqual(historial[0]["tipo"], "cliente")
        self.assertEqual(historial[0]["contenido"], "¿Tenés camperas?")
        self.assertEqual(historial[1]["tipo"], "agente")
        self.assertEqual(historial[1]["contenido"], "Tenemos la Campera Nike Club Pro disponible a $35.000.")
        self.assertEqual(historial[2]["tipo"], "cliente")
        self.assertEqual(historial[2]["contenido"], "¿Cuánto sale la campera?")
        self.assertEqual(historial[3]["tipo"], "agente")
        self.assertEqual(historial[3]["contenido"], "Cuesta $35.000 con stock de 10 unidades.")

    @patch("agente_ia.views.conversar_con_agente")
    def test_prueba_2_actualizar_pagina_mientras_chat_esta_abierto(self, mock_conversar):
        """
        Prueba 2: Actualizar la página mientras el chat está abierto. Debe recuperar la conversación anterior.
        """
        mock_conversar.side_effect = self._mock_conversar("Hola, te puedo ayudar con camperas o remeras.")

        # Abrir y enviar mensaje
        resp_iniciar = self.client.get("/chat/iniciar/")
        conv_id = resp_iniciar.json()["conversacion_id"]

        self.client.post(
            "/chat/enviar/",
            data=json.dumps({"mensaje": "Hola!", "conversacion_id": conv_id}),
            content_type="application/json",
        )

        # Simular recarga de página: cliente vuelve a pedir la página y el endpoint de iniciar chat
        resp_recarga_pagina = self.client.get("/")
        self.assertEqual(resp_recarga_pagina.status_code, 200)

        resp_recarga_chat = self.client.get("/chat/iniciar/")
        self.assertEqual(resp_recarga_chat.status_code, 200)
        datos = resp_recarga_chat.json()

        self.assertEqual(datos["conversacion_id"], conv_id)
        self.assertEqual(len(datos["historial"]), 2)
        self.assertEqual(datos["historial"][0]["contenido"], "Hola!")

    def test_prueba_3_navegar_entre_distintas_secciones_no_crea_conversaciones_nuevas(self):
        """
        Prueba 3: Navegar entre distintas secciones de la tienda varias veces.
        No debe crear conversaciones nuevas innecesariamente.
        """
        # Iniciar chat
        resp_init = self.client.get("/chat/iniciar/")
        conv_id = resp_init.json()["conversacion_id"]
        total_convs_inicial = Conversacion.objects.count()
        self.assertEqual(total_convs_inicial, 1)

        # Navegar al catálogo
        self.client.get("/")
        # Navegar a detalle de prenda
        self.client.get(f"/producto/{self.campera.id}/")
        # Navegar al carrito
        self.client.get("/carrito/")
        # Volver al catálogo con filtro
        self.client.get("/?categoria=hombre")
        # Abrir chat nuevamente
        resp_reabrir1 = self.client.get("/chat/iniciar/")
        self.assertEqual(resp_reabrir1.json()["conversacion_id"], conv_id)

        # Navegar nuevamente al carrito
        self.client.get("/carrito/")
        # Reabrir chat nuevamente
        resp_reabrir2 = self.client.get("/chat/iniciar/")
        self.assertEqual(resp_reabrir2.json()["conversacion_id"], conv_id)

        # Comprobar que en la base de datos sigue existiendo exactamente 1 conversación
        self.assertEqual(Conversacion.objects.count(), 1)

    @patch("agente_ia.views.conversar_con_agente")
    def test_prueba_4_enviar_nuevo_mensaje_despues_de_recuperar_historial(self, mock_conversar):
        """
        Prueba 4: Enviar un nuevo mensaje después de recuperar el historial.
        Debe continuar la misma conversación.
        """
        mock_conversar.side_effect = self._mock_conversar([
            "Respuesta inicial",
            "Respuesta de continuación",
        ])

        resp_init = self.client.get("/chat/iniciar/")
        conv_id = resp_init.json()["conversacion_id"]

        # Mensaje 1
        self.client.post(
            "/chat/enviar/",
            data=json.dumps({"mensaje": "Mensaje 1", "conversacion_id": conv_id}),
            content_type="application/json",
        )

        # Navegar y recuperar historial
        self.client.get("/")
        resp_historial = self.client.get("/chat/iniciar/")
        self.assertEqual(len(resp_historial.json()["historial"]), 2)

        # Enviar Mensaje 2 en la conversación recuperada
        resp_msg2 = self.client.post(
            "/chat/enviar/",
            data=json.dumps({"mensaje": "Mensaje 2", "conversacion_id": conv_id}),
            content_type="application/json",
        )
        self.assertEqual(resp_msg2.status_code, 200)

        # Comprobar que ambos mensajes están en la misma conversación en DB
        conv = Conversacion.objects.get(id=conv_id)
        self.assertEqual(conv.mensajes.count(), 4)
        mensajes_textos = [m.contenido for m in conv.mensajes.order_by("fecha_creacion")]
        self.assertEqual(mensajes_textos, ["Mensaje 1", "Respuesta inicial", "Mensaje 2", "Respuesta de continuación"])

    @patch("agente_ia.views.conversar_con_agente")
    def test_prueba_5_otra_sesion_de_visitante_no_accede_a_conversacion_anterior(self, mock_conversar):
        """
        Prueba 5: Abrir otra sesión de visitante. No debe poder acceder a la conversación anterior.
        """
        mock_conversar.side_effect = self._mock_conversar("Respuesta cliente 1")

        # Visitante 1
        client1 = Client()
        resp1 = client1.get("/chat/iniciar/")
        conv1_id = resp1.json()["conversacion_id"]

        client1.post(
            "/chat/enviar/",
            data=json.dumps({"mensaje": "Secreto de cliente 1", "conversacion_id": conv1_id}),
            content_type="application/json",
        )

        # Visitante 2 (otra sesión / cliente distinto)
        client2 = Client()
        resp2 = client2.get("/chat/iniciar/")
        conv2_id = resp2.json()["conversacion_id"]

        # No deben tener el mismo id de conversación
        self.assertNotEqual(conv1_id, conv2_id)
        # El historial de cliente 2 debe estar vacío
        self.assertEqual(resp2.json()["historial"], [])

        # Si el visitante 2 intenta enviar un mensaje forzando el conv_id del visitante 1
        resp_ataque = client2.post(
            "/chat/enviar/",
            data=json.dumps({"mensaje": "Intruso", "conversacion_id": conv1_id}),
            content_type="application/json",
        )
        self.assertEqual(resp_ataque.status_code, 404)
        self.assertIn("error", resp_ataque.json())

    def test_prueba_6_mensajes_anteriores_aparecen_una_sola_vez_en_orden_cronologico(self):
        """
        Prueba 6: Comprobar que los mensajes anteriores aparecen una sola vez y en orden cronológico.
        """
        resp_init = self.client.get("/chat/iniciar/")
        conv_id = resp_init.json()["conversacion_id"]
        conv = Conversacion.objects.get(id=conv_id)

        # Crear 3 pares de mensajes manualmente
        m1 = Mensaje.objects.create(conversacion=conv, tipo="cliente", contenido="Mensaje A")
        m2 = Mensaje.objects.create(conversacion=conv, tipo="agente", contenido="Respuesta A")
        m3 = Mensaje.objects.create(conversacion=conv, tipo="cliente", contenido="Mensaje B")
        m4 = Mensaje.objects.create(conversacion=conv, tipo="agente", contenido="Respuesta B")

        # Recuperar chat varias veces seguidas (simulando navegación repetida)
        for _ in range(3):
            resp = self.client.get("/chat/iniciar/")
            historial = resp.json()["historial"]

            self.assertEqual(len(historial), 4)
            self.assertEqual([h["contenido"] for h in historial], ["Mensaje A", "Respuesta A", "Mensaje B", "Respuesta B"])
            self.assertEqual([h["tipo"] for h in historial], ["cliente", "agente", "cliente", "agente"])
            self.assertEqual([h["id"] for h in historial], [m1.id, m2.id, m3.id, m4.id])

    def test_prueba_7_historial_presupuestos_verificacion_y_descarga_pdf(self):
        """
        Prueba 7: Comprobar que el historial de presupuestos, la verificación de correo
        y la descarga de PDF siguen funcionando.
        """
        resp_init = self.client.get("/chat/iniciar/")
        conv_id = resp_init.json()["conversacion_id"]

        session = self.client.session
        session_key = session.session_key

        # Crear presupuesto para un cliente
        presupuesto = Presupuesto.objects.create(
            nombre_cliente="Juan Pérez",
            email_cliente="juan@example.com",
            estado="enviado",
        )
        DetallePresupuesto.objects.create(
            presupuesto=presupuesto,
            prenda=self.campera,
            cantidad=2,
            precio_unitario=Decimal("35000.00"),
        )

        # Crear verificación de correo activa por 24 horas para esta sesión
        VerificacionEmailPresupuesto.objects.create(
            email="juan@example.com",
            session_key=session_key,
            codigo_hash="hash_prueba",
            fecha_expiracion=timezone.now() + timedelta(hours=24),
            usado=True,
            verificado=True,
        )

        # 1. Consultar historial de presupuestos a través del chat
        resp_consulta = self.client.post(
            "/chat/enviar/",
            data=json.dumps({"mensaje": "consultar mis presupuestos anteriores", "conversacion_id": conv_id}),
            content_type="application/json",
        )
        self.assertEqual(resp_consulta.status_code, 200)
        datos_consulta = resp_consulta.json()
        self.assertIn("Encontré 1 presupuesto", datos_consulta["respuesta"])
        self.assertIn(f"Presupuesto #{presupuesto.id}", datos_consulta["respuesta"])

        # 2. Solicitar descarga en PDF
        resp_descarga = self.client.post(
            "/chat/enviar/",
            data=json.dumps({"mensaje": f"descargar presupuesto #{presupuesto.id}", "conversacion_id": conv_id}),
            content_type="application/json",
        )
        self.assertEqual(resp_descarga.status_code, 200)
        self.assertIn(f"/chat/presupuestos/{presupuesto.id}/pdf/", resp_descarga.json()["respuesta"])

        # 3. Descargar el archivo PDF
        resp_pdf = self.client.get(f"/chat/presupuestos/{presupuesto.id}/pdf/")
        self.assertEqual(resp_pdf.status_code, 200)
        self.assertEqual(resp_pdf["Content-Type"], "application/pdf")
        pdf_bytes = b"".join(resp_pdf.streaming_content)
        self.assertTrue(len(pdf_bytes) > 0)

    def test_cierre_explicito_conversacion(self):
        """
        Prueba adicional: Cierre explícito de la conversación (mediante endpoint /chat/cerrar/ y comando de texto).
        Debe respetarse el estado cerrado y permitir iniciar una nueva conversación.
        """
        resp_init = self.client.get("/chat/iniciar/")
        conv1_id = resp_init.json()["conversacion_id"]

        # Cerrar explícitamente mediante POST a /chat/cerrar/
        resp_cerrar = self.client.post("/chat/cerrar/")
        self.assertEqual(resp_cerrar.status_code, 200)
        self.assertTrue(resp_cerrar.json()["cerrada"])

        conv1 = Conversacion.objects.get(id=conv1_id)
        self.assertEqual(conv1.estado, "cerrada")

        # Iniciar chat de nuevo: debe crear una NUEVA conversación
        resp_nuevo = self.client.get("/chat/iniciar/")
        self.assertEqual(resp_nuevo.status_code, 200)
        conv2_id = resp_nuevo.json()["conversacion_id"]
        self.assertNotEqual(conv1_id, conv2_id)
        self.assertEqual(resp_nuevo.json()["historial"], [])
        self.assertTrue(resp_nuevo.json()["nueva"])

        # También verificar cierre explícito mediante comando de mensaje
        resp_msg_cerrar = self.client.post(
            "/chat/enviar/",
            data=json.dumps({"mensaje": "CERRAR CONVERSACION", "conversacion_id": conv2_id}),
            content_type="application/json",
        )
        self.assertEqual(resp_msg_cerrar.status_code, 200)
        self.assertTrue(resp_msg_cerrar.json()["conversacion_cerrada"])

        conv2 = Conversacion.objects.get(id=conv2_id)
        self.assertEqual(conv2.estado, "cerrada")




