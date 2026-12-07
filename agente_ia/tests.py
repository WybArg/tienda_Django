from django.test import TestCase, Client
from django.utils import timezone
from datetime import timedelta
from decimal import Decimal
import json
from unittest.mock import patch, MagicMock

from productos.models import Prenda, VariantePrenda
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
    buscar_prendas,
    obtener_prenda,
    consultar_catalogo_para_agente,
    generar_presupuesto,
    guardar_presupuesto_pendiente,
    consultar_propuesta_actual,
    guardar_datos_cliente_presupuesto,
)
from agente_ia.pdf_presupuestos import generar_pdf_presupuesto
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


class PresupuestosVariantesFase4Test(TestCase):
    """
    Pruebas automatizadas requeridas para la Fase 4:
    Integración de variantes y talles en el sistema de presupuestos.
    """

    def setUp(self):
        self.client = Client()

        # 1. Prenda multi-talle
        self.remera = Prenda.objects.create(
            nombre="Remera Aeris Polartec",
            descripcion="Remera deportiva transpirable",
            categoria="hombre",
            precio=Decimal("15000.00"),
            stock=8,
            disponible=True,
        )
        self.var_m = VariantePrenda.objects.create(
            prenda=self.remera,
            talle="M",
            color="Azul",
            sku="AERIS-M-AZU",
            stock=5,
            disponible=True,
        )
        self.var_l = VariantePrenda.objects.create(
            prenda=self.remera,
            talle="L",
            color="Azul",
            sku="AERIS-L-AZU",
            stock=3,
            disponible=True,
        )
        self.var_xl_agotada = VariantePrenda.objects.create(
            prenda=self.remera,
            talle="XL",
            color="Azul",
            sku="AERIS-XL-AZU",
            stock=0,
            disponible=True,
        )

        # 2. Prenda con talle único
        self.gorra = Prenda.objects.create(
            nombre="Gorra Trekking Patagonia",
            descripcion="Gorra impermeable con visera",
            categoria="accesorios",
            precio=Decimal("8000.00"),
            stock=12,
            disponible=True,
        )
        self.var_gorra_unica = VariantePrenda.objects.create(
            prenda=self.gorra,
            talle="Único",
            color="Negro",
            sku="GORRA-TREK-PAT",
            stock=12,
            disponible=True,
        )

        # Conversación base
        self.conv = Conversacion.objects.create(estado="abierta")

    def test_01_consulta_catalogo_devuelve_variantes_y_talles_disponibles(self):
        """1. Consulta de catálogo devuelve variantes y talles disponibles."""
        res = consultar_catalogo_para_agente(termino="Aeris")
        self.assertTrue(res["encontrado"])
        p = res["productos"][0]
        self.assertIn("talles_disponibles", p)
        # M y L tienen stock > 0, XL tiene stock 0
        self.assertIn("M", p["talles_disponibles"])
        self.assertIn("L", p["talles_disponibles"])
        self.assertNotIn("XL", p["talles_disponibles"])
        self.assertEqual(len(p["variantes"]), 2)

    def test_02_consulta_catalogo_producto_unico_no_muestra_lista_talles(self):
        """2. Consulta de catálogo para producto de talle «Único» no muestra lista de talles innecesaria."""
        res = consultar_catalogo_para_agente(termino="Gorra")
        self.assertTrue(res["encontrado"])
        # Al formatear la respuesta textual, no debe incluir la línea de talles
        from agente_ia.services import _formatear_respuesta_catalogo
        texto = _formatear_respuesta_catalogo(res["productos"], "Productos disponibles:")
        self.assertNotIn("Talles disponibles", texto)

    def test_03_preparar_propuesta_con_talle_especifico(self):
        """3. Preparación de propuesta indicando talle específico guarda variante_id, talle y subtotales."""
        resultado = guardar_presupuesto_pendiente(
            conversacion_id=self.conv.id,
            items=[{"prenda_id": self.remera.id, "cantidad": 2, "talle": "M"}],
        )
        self.assertTrue(resultado["guardado"])
        self.assertEqual(resultado["total"], "30000.00")
        item = resultado["productos"][0]
        self.assertEqual(item["talle"], "M")
        self.assertEqual(item["variante_id"], self.var_m.id)
        self.assertEqual(item["subtotal"], "30000.00")

    def test_04_preparar_propuesta_multiples_talles_sin_indicar_talle_lanza_error(self):
        """4. Preparación de propuesta para producto con múltiples talles sin indicar talle solicita talle."""
        with self.assertRaises(ValidationError) as ctx:
            guardar_presupuesto_pendiente(
                conversacion_id=self.conv.id,
                items=[{"prenda_id": self.remera.id, "cantidad": 1}],
            )
        err_msg = str(ctx.exception)
        self.assertIn("Por favor indicá qué talle necesitás", err_msg)
        self.assertIn("M", err_msg)
        self.assertIn("L", err_msg)

    def test_05_preparar_propuesta_multiples_talles_misma_prenda(self):
        """5. Preparación de propuesta con múltiples talles de la misma prenda genera items separados."""
        resultado = guardar_presupuesto_pendiente(
            conversacion_id=self.conv.id,
            items=[
                {"prenda_id": self.remera.id, "cantidad": 2, "talle": "M"},
                {"prenda_id": self.remera.id, "cantidad": 3, "talle": "L"},
            ],
        )
        self.assertTrue(resultado["guardado"])
        self.assertEqual(len(resultado["productos"]), 2)
        # Subtotales: 2 * 15000 = 30000, 3 * 15000 = 45000 -> Total = 75000
        self.assertEqual(resultado["total"], "75000.00")
        talles = {p["talle"]: p for p in resultado["productos"]}
        self.assertEqual(talles["M"]["cantidad"], 2)
        self.assertEqual(talles["M"]["variante_id"], self.var_m.id)
        self.assertEqual(talles["L"]["cantidad"], 3)
        self.assertEqual(talles["L"]["variante_id"], self.var_l.id)

    def test_06_preparar_propuesta_stock_insuficiente_variante(self):
        """6. Preparación de propuesta con stock insuficiente en variante elegida es rechazada."""
        with self.assertRaises(ValidationError) as ctx:
            guardar_presupuesto_pendiente(
                conversacion_id=self.conv.id,
                items=[{"prenda_id": self.remera.id, "cantidad": 10, "talle": "M"}],
            )
        err_msg = str(ctx.exception)
        self.assertIn("Stock insuficiente", err_msg)
        self.assertIn("talle m", err_msg.lower())
        self.assertIn("Stock actual: 5", err_msg)

    def test_07_preparar_propuesta_talle_inexistente(self):
        """7. Preparación de propuesta con talle inexistente o no disponible es rechazada."""
        with self.assertRaises(ValidationError) as ctx:
            guardar_presupuesto_pendiente(
                conversacion_id=self.conv.id,
                items=[{"prenda_id": self.remera.id, "cantidad": 1, "talle": "XXL"}],
            )
        err_msg = str(ctx.exception)
        self.assertIn("no está disponible", err_msg)
        self.assertIn("Talles disponibles:", err_msg)

    def test_08_confirmacion_propuesta_con_variantes_persiste_y_no_descuenta_stock(self):
        """8. Confirmación genera Presupuesto y DetallePresupuesto con variante_id y talle sin descontar stock."""
        guardar_presupuesto_pendiente(
            conversacion_id=self.conv.id,
            items=[{"prenda_id": self.remera.id, "cantidad": 2, "talle": "M"}],
        )
        guardar_datos_cliente_presupuesto(
            conversacion_id=self.conv.id,
            nombre="Juan Perez",
            email="juan.perez@example.com",
        )
        presupuesto = confirmar_presupuesto_pendiente(self.conv.id)
        self.assertIsNotNone(presupuesto)

        detalles = presupuesto.detalles.all()
        self.assertEqual(detalles.count(), 1)
        det = detalles.first()
        self.assertEqual(det.variante_id, self.var_m.id)
        self.assertEqual(det.talle, "M")
        self.assertEqual(det.cantidad, 2)
        self.assertEqual(det.precio_unitario, Decimal("15000.00"))

        # El stock de la variante NO debe haberse descontado
        self.var_m.refresh_from_db()
        self.assertEqual(self.var_m.stock, 5)

    def test_09_modificacion_propuesta_cambio_de_talle(self):
        """9. Modificación de propuesta: cambio de talle (de M a L) actualiza variante y talle."""
        guardar_presupuesto_pendiente(
            conversacion_id=self.conv.id,
            items=[{"prenda_id": self.remera.id, "cantidad": 1, "talle": "M"}],
        )
        res_mod = modificar_presupuesto_pendiente(
            conversacion_id=self.conv.id,
            items=[{"prenda_id": self.remera.id, "talle": "M", "nuevo_talle": "L"}],
        )
        self.assertEqual(len(res_mod["productos"]), 1)
        item_mod = res_mod["productos"][0]
        self.assertEqual(item_mod["talle"], "L")
        self.assertEqual(item_mod["variante_id"], self.var_l.id)
        self.assertEqual(item_mod["cantidad"], 1)

    def test_10_modificacion_propuesta_cambio_cantidad_un_talle(self):
        """10. Modificación de cantidad de un talle sin afectar a otro talle de la misma prenda."""
        guardar_presupuesto_pendiente(
            conversacion_id=self.conv.id,
            items=[
                {"prenda_id": self.remera.id, "cantidad": 2, "talle": "M"},
                {"prenda_id": self.remera.id, "cantidad": 3, "talle": "L"},
            ],
        )
        res_mod = modificar_presupuesto_pendiente(
            conversacion_id=self.conv.id,
            items=[{"prenda_id": self.remera.id, "talle": "M", "cantidad": 1}],
        )
        talles = {p["talle"]: p for p in res_mod["productos"]}
        self.assertEqual(talles["M"]["cantidad"], 1)
        self.assertEqual(talles["L"]["cantidad"], 3)
        self.assertEqual(res_mod["total"], "60000.00")

    def test_11_modificacion_propuesta_eliminacion_un_talle(self):
        """11. Modificación de propuesta: eliminación de un talle sin afectar a los demás."""
        guardar_presupuesto_pendiente(
            conversacion_id=self.conv.id,
            items=[
                {"prenda_id": self.remera.id, "cantidad": 2, "talle": "M"},
                {"prenda_id": self.remera.id, "cantidad": 3, "talle": "L"},
            ],
        )
        res_mod = modificar_presupuesto_pendiente(
            conversacion_id=self.conv.id,
            items=[{"prenda_id": self.remera.id, "talle": "M", "cantidad": 0}],
        )
        self.assertEqual(len(res_mod["productos"]), 1)
        self.assertEqual(res_mod["productos"][0]["talle"], "L")
        self.assertEqual(res_mod["productos"][0]["cantidad"], 3)
        self.assertEqual(res_mod["total"], "45000.00")

    def test_12_generacion_pdf_con_variantes_y_retrocompatibilidad(self):
        """12. Generación de PDF con columna de talle y soporte para presupuestos históricos."""
        presupuesto = Presupuesto.objects.create(
            conversacion=self.conv,
            nombre_cliente="Cliente PDF",
            email_cliente="cliente@pdf.com",
        )
        # Detalle con variante y color
        DetallePresupuesto.objects.create(
            presupuesto=presupuesto,
            prenda=self.remera,
            variante=self.var_m,
            talle="M",
            nombre_prenda=self.remera.nombre,
            cantidad=2,
            precio_unitario=self.remera.precio,
        )
        # Detalle con talle único o histórico sin variante
        DetallePresupuesto.objects.create(
            presupuesto=presupuesto,
            prenda=self.gorra,
            variante=None,
            talle="Único",
            nombre_prenda=self.gorra.nombre,
            cantidad=1,
            precio_unitario=Decimal("15000.00"),
        )

        pdf_bytes = generar_pdf_presupuesto(presupuesto)
        self.assertTrue(pdf_bytes.startswith(b"%PDF"))
        self.assertTrue(len(pdf_bytes) > 500)

    def test_13_eliminacion_variante_no_rompe_presupuestos_historicos(self):
        """13. Eliminación de variante del catálogo no rompe presupuestos históricos (SET_NULL y talle texto)."""
        presupuesto = Presupuesto.objects.create(
            conversacion=self.conv,
            nombre_cliente="Cliente Histórico",
            email_cliente="historico@test.com",
        )
        detalle = DetallePresupuesto.objects.create(
            presupuesto=presupuesto,
            prenda=self.remera,
            variante=self.var_m,
            talle="M",
            nombre_prenda=self.remera.nombre,
            cantidad=1,
            precio_unitario=self.remera.precio,
        )

        # Eliminar la variante de la base de datos
        self.var_m.delete()

        detalle.refresh_from_db()
        self.assertIsNone(detalle.variante)
        self.assertEqual(detalle.talle, "M")

        # Generar PDF debe seguir funcionando sin errores
        pdf_bytes = generar_pdf_presupuesto(presupuesto)
        self.assertTrue(pdf_bytes.startswith(b"%PDF"))

    def test_14_consultar_propuesta_actual_muestra_talles(self):
        """14. consultar_propuesta_actual muestra los talles de cada prenda en la propuesta."""
        guardar_presupuesto_pendiente(
            conversacion_id=self.conv.id,
            items=[{"prenda_id": self.remera.id, "cantidad": 2, "talle": "M"}],
        )
        res = consultar_propuesta_actual(self.conv.id)
        self.assertTrue(res["existe_propuesta"])
        self.assertIn("Talle M", res["mensaje"])
        self.assertEqual(res["productos"][0]["talle"], "M")


class ConversacionVariantesFase5Test(TestCase):
    """
    Pruebas automatizadas deterministas de la Fase 5:
    Integración conversacional, conservación de contexto, respuestas breves,
    búsqueda por talle/color y modificaciones en lenguaje natural.
    """

    def setUp(self):
        self.client = Client()

        self.campera = Prenda.objects.create(
            nombre="Campera Ansilta Crux",
            descripcion="Campera técnica impermeable",
            categoria="camperas",
            precio=Decimal("80000.00"),
            stock=10,
            disponible=True,
        )
        self.var_camp_m = VariantePrenda.objects.create(
            prenda=self.campera, talle="M", color="Negro", sku="CRUX-M-NEG", stock=4, disponible=True
        )
        self.var_camp_l = VariantePrenda.objects.create(
            prenda=self.campera, talle="L", color="Negro", sku="CRUX-L-NEG", stock=4, disponible=True
        )
        self.var_camp_xl = VariantePrenda.objects.create(
            prenda=self.campera, talle="XL", color="Negro", sku="CRUX-XL-NEG", stock=0, disponible=True
        )

        self.remera = Prenda.objects.create(
            nombre="Remera Aeris Polartec",
            descripcion="Remera deportiva",
            categoria="remeras",
            precio=Decimal("15000.00"),
            stock=10,
            disponible=True,
        )
        self.var_rem_s = VariantePrenda.objects.create(
            prenda=self.remera, talle="S", color="Azul", sku="AERIS-S-AZU", stock=3, disponible=True
        )
        self.var_rem_m = VariantePrenda.objects.create(
            prenda=self.remera, talle="M", color="Azul", sku="AERIS-M-AZU", stock=4, disponible=True
        )
        self.var_rem_l = VariantePrenda.objects.create(
            prenda=self.remera, talle="L", color="Rojo", sku="AERIS-L-ROJ", stock=3, disponible=True
        )

        self.gorra = Prenda.objects.create(
            nombre="Gorra Trekking",
            descripcion="Gorra liviana",
            categoria="accesorios",
            precio=Decimal("8000.00"),
            stock=6,
            disponible=True,
        )
        self.var_gorra = VariantePrenda.objects.create(
            prenda=self.gorra, talle="Único", color="Gris", sku="GORRA-UNI", stock=6, disponible=True
        )

        self.conv = Conversacion.objects.create(session_key="test-fase5", estado="abierta")

    def test_01_solicitud_presupuesto_sin_talle_guarda_solicitud_pendiente(self):
        """1. Solicitud de presupuesto sin talle registra solicitud pendiente."""
        from agente_ia.services import obtener_solicitud_pendiente_talle
        with self.assertRaises(ValidationError):
            guardar_presupuesto_pendiente(
                conversacion_id=self.conv.id,
                items=[{"prenda_id": self.campera.id, "cantidad": 2}],
            )
        sol = obtener_solicitud_pendiente_talle(self.conv.id)
        self.assertIsNotNone(sol)
        self.assertEqual(sol["prenda_id"], self.campera.id)
        self.assertEqual(sol["cantidad"], 2)

    def test_02_respuesta_posterior_con_un_talle(self):
        """2. Respuesta posterior con un talle ('L') prepara la propuesta conservando producto y cantidad."""
        from agente_ia.services import guardar_solicitud_pendiente_talle, resolver_respuesta_a_solicitud_pendiente
        guardar_solicitud_pendiente_talle(self.conv.id, prenda_id=self.campera.id, cantidad=2, accion="preparar")
        res = resolver_respuesta_a_solicitud_pendiente(self.conv.id, "L")
        self.assertIsNotNone(res)
        self.assertTrue(res["exito"])
        self.conv.refresh_from_db()
        items = self.conv.datos_presupuesto_pendiente["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["talle"], "L")
        self.assertEqual(items[0]["cantidad"], 2)

    def test_03_distribucion_cantidades_entre_varios_talles(self):
        """3. Distribución 'Una M y otra L' crea dos líneas separadas."""
        from agente_ia.services import guardar_solicitud_pendiente_talle, resolver_respuesta_a_solicitud_pendiente
        guardar_solicitud_pendiente_talle(self.conv.id, prenda_id=self.campera.id, cantidad=2, accion="preparar")
        res = resolver_respuesta_a_solicitud_pendiente(self.conv.id, "Una M y otra L")
        self.assertTrue(res["exito"])
        self.conv.refresh_from_db()
        items = self.conv.datos_presupuesto_pendiente["items"]
        self.assertEqual(len(items), 2)
        talles = {it["talle"]: it["cantidad"] for it in items}
        self.assertEqual(talles, {"M": 1, "L": 1})

    def test_04_consulta_catalogo_por_talle(self):
        """4. Consulta de catálogo por talle ('camperas talle L') filtra correctamente."""
        res = consultar_catalogo_para_agente(termino="camperas talle L")
        self.assertTrue(res["encontrado"])
        self.assertEqual(res["productos"][0]["id"], self.campera.id)
        self.assertEqual(res["productos"][0]["talle_filtrado"], "L")
        self.assertEqual(res["productos"][0]["stock_talle_filtrado"], 4)

    def test_05_consulta_catalogo_por_color(self):
        """5. Consulta de catálogo por color ('remera azul') filtra variantes por color."""
        res = consultar_catalogo_para_agente(termino="remera azul")
        self.assertTrue(res["encontrado"])
        self.assertEqual(res["productos"][0]["id"], self.remera.id)
        self.assertEqual(res["productos"][0]["color_filtrado"], "Azul")

    def test_06_consulta_stock_de_una_variante(self):
        """6. Consulta de stock de variante sin stock (XL) distingue sin stock vs inexistente."""
        res_xl = consultar_catalogo_para_agente(termino="campera talle XL")
        self.assertFalse(res_xl["encontrado"])
        self.assertIn("no tiene stock disponible en talle XL", res_xl["mensaje"])

        res_xxl = consultar_catalogo_para_agente(termino="campera talle XXL")
        self.assertFalse(res_xxl["encontrado"])
        self.assertIn("no se ofrece en talle XXL", res_xxl["mensaje"])

    def test_07_respuesta_breve_a_pregunta_pendiente(self):
        """7. Respuestas breves ('Las dos en M', 'Una de cada talle') se resuelven correctamente."""
        from agente_ia.services import guardar_solicitud_pendiente_talle, resolver_respuesta_a_solicitud_pendiente
        guardar_solicitud_pendiente_talle(self.conv.id, prenda_id=self.campera.id, cantidad=2, accion="preparar")
        res = resolver_respuesta_a_solicitud_pendiente(self.conv.id, "Las dos en M")
        self.assertTrue(res["exito"])
        self.assertEqual(self.conv.datos_presupuesto_pendiente if False else Conversacion.objects.get(id=self.conv.id).datos_presupuesto_pendiente["items"][0]["talle"], "M")

    def test_08_conservacion_producto_y_cantidad_entre_mensajes(self):
        """8. Conservación de producto y cantidad en datos_presupuesto_pendiente entre turnos."""
        from agente_ia.orchestrator import AgenteOrquestador
        from agente_ia.services import guardar_solicitud_pendiente_talle
        guardar_solicitud_pendiente_talle(self.conv.id, prenda_id=self.campera.id, cantidad=2, accion="preparar")
        orq = AgenteOrquestador(conversacion_id=self.conv.id, cliente_groq=MagicMock())
        resp = orq.conversar("Una M y otra L")
        self.assertIn("Talle M", resp)
        self.assertIn("Talle L", resp)
        self.assertIn("160.000", resp)

    def test_09_consulta_informativa_intermedia_sin_perder_propuesta(self):
        """9. Consulta intermedia de catálogo no borra la propuesta y permite 'agregá una'."""
        from agente_ia.orchestrator import AgenteOrquestador
        guardar_presupuesto_pendiente(
            conversacion_id=self.conv.id,
            items=[{"prenda_id": self.remera.id, "cantidad": 2, "talle": "M"}],
        )
        orq = AgenteOrquestador(conversacion_id=self.conv.id, cliente_groq=MagicMock())
        resp_cat = orq.conversar("¿Qué camperas tenés?")
        self.assertIn("Campera Ansilta Crux", resp_cat)

        # La propuesta anterior sigue intacta
        self.conv.refresh_from_db()
        self.assertEqual(len(self.conv.datos_presupuesto_pendiente["items"]), 1)
        self.assertEqual(self.conv.datos_presupuesto_pendiente["items"][0]["prenda_id"], self.remera.id)

        # Ahora el cliente dice "Perfecto, agregá una" -> pregunta talle de la campera
        resp_add = orq.conversar("Perfecto, agregá una")
        self.assertIn("Campera Ansilta Crux", resp_add)
        self.assertIn("talle", resp_add.lower())

        # Responde el talle "L" -> se agrega sin perder las 2 remeras M
        resp_talle = orq.conversar("L")
        self.assertIn("Remera Aeris Polartec", resp_talle)
        self.assertIn("Campera Ansilta Crux", resp_talle)

    def test_10_modificacion_talle_en_lenguaje_natural(self):
        """10. Modificación de talle: 'Cambiame una de las dos camperas a talle M'."""
        from agente_ia.services import interpretar_y_aplicar_modificacion
        guardar_presupuesto_pendiente(
            conversacion_id=self.conv.id,
            items=[{"prenda_id": self.campera.id, "cantidad": 2, "talle": "L"}],
        )
        res = interpretar_y_aplicar_modificacion(self.conv.id, "Cambiame una de las dos camperas a talle M")
        self.assertTrue(res["exito"])
        items = Conversacion.objects.get(id=self.conv.id).datos_presupuesto_pendiente["items"]
        talles = {it["talle"]: it["cantidad"] for it in items}
        self.assertEqual(talles, {"L": 1, "M": 1})

    def test_11_modificacion_cantidad_talle_especifico(self):
        """11. Modificación de cantidad de un talle específico: 'Aumentá a tres las remeras talle L'."""
        from agente_ia.services import interpretar_y_aplicar_modificacion
        guardar_presupuesto_pendiente(
            conversacion_id=self.conv.id,
            items=[
                {"prenda_id": self.remera.id, "cantidad": 2, "talle": "M"},
                {"prenda_id": self.remera.id, "cantidad": 1, "talle": "L"},
            ],
        )
        res = interpretar_y_aplicar_modificacion(self.conv.id, "Aumentá a tres las remeras talle L")
        self.assertTrue(res["exito"])
        items = Conversacion.objects.get(id=self.conv.id).datos_presupuesto_pendiente["items"]
        talles = {it["talle"]: it["cantidad"] for it in items}
        self.assertEqual(talles["M"], 2)
        self.assertEqual(talles["L"], 3)

    def test_12_eliminacion_variante_de_propuesta(self):
        """12. Eliminación de una variante: 'Sacá la campera talle M' conserva L."""
        from agente_ia.services import interpretar_y_aplicar_modificacion
        guardar_presupuesto_pendiente(
            conversacion_id=self.conv.id,
            items=[
                {"prenda_id": self.campera.id, "cantidad": 1, "talle": "M"},
                {"prenda_id": self.campera.id, "cantidad": 1, "talle": "L"},
            ],
        )
        res = interpretar_y_aplicar_modificacion(self.conv.id, "Sacá la campera talle M")
        self.assertTrue(res["exito"])
        items = Conversacion.objects.get(id=self.conv.id).datos_presupuesto_pendiente["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["talle"], "L")

    def test_13_manejo_referencias_ambiguas(self):
        """13. Si hay múltiples productos distintos y no se nombra cuál modificar, pide aclaración."""
        from agente_ia.services import interpretar_y_aplicar_modificacion
        guardar_presupuesto_pendiente(
            conversacion_id=self.conv.id,
            items=[
                {"prenda_id": self.campera.id, "cantidad": 1, "talle": "M"},
                {"prenda_id": self.remera.id, "cantidad": 1, "talle": "M"},
            ],
        )
        res = interpretar_y_aplicar_modificacion(self.conv.id, "Cambiá la cantidad a 3")
        self.assertFalse(res["exito"])
        self.assertIn("No pude identificar qué producto querés modificar", res["mensaje"])

    def test_14_stock_insuficiente_en_respuesta_pendiente(self):
        """14. Si responde con cantidad/talle superior al stock, rechaza sin guardar."""
        from agente_ia.services import guardar_solicitud_pendiente_talle, resolver_respuesta_a_solicitud_pendiente
        guardar_solicitud_pendiente_talle(self.conv.id, prenda_id=self.campera.id, cantidad=10, accion="preparar")
        res = resolver_respuesta_a_solicitud_pendiente(self.conv.id, "M")
        self.assertFalse(res["exito"])
        self.assertIn("stock suficiente", res["mensaje"].lower())

    def test_15_variante_inexistente_en_respuesta_pendiente(self):
        """15. Si responde con talle inexistente, informa talles disponibles."""
        from agente_ia.services import guardar_solicitud_pendiente_talle, resolver_respuesta_a_solicitud_pendiente
        guardar_solicitud_pendiente_talle(self.conv.id, prenda_id=self.campera.id, cantidad=1, accion="preparar")
        res = resolver_respuesta_a_solicitud_pendiente(self.conv.id, "XXL")
        self.assertFalse(res["exito"])
        self.assertIn("no está disponible", res["mensaje"].lower())

    def test_16_respuesta_error_de_herramienta(self):
        """16. Error en herramienta preparar_presupuesto retorna dict con error sin romper flujo."""
        from agente_ia.orchestrator import AgenteOrquestador
        orq = AgenteOrquestador(conversacion_id=self.conv.id, cliente_groq=MagicMock())
        res, resp_dir, fue_mod = orq.ejecutar_herramienta(
            nombre="preparar_presupuesto",
            argumentos={"items": [{"prenda_id": self.campera.id, "cantidad": 2}]},
            herramientas_permitidas={"preparar_presupuesto"},
            correo_verificado=False,
        )
        self.assertIn("error", res)
        self.assertFalse(fue_mod)

    def test_17_conservacion_historial_al_navegar_y_regresar_al_chat(self):
        """17. Al iniciar chat nuevamente en la misma sesión, se recupera el historial."""
        resp1 = self.client.get("/chat/iniciar/")
        conv_id = resp1.json()["conversacion_id"]
        conv = Conversacion.objects.get(id=conv_id)
        Mensaje.objects.create(conversacion=conv, tipo="cliente", contenido="Hola, busco camperas")
        Mensaje.objects.create(conversacion=conv, tipo="agente", contenido="Tenemos Campera Crux")

        resp2 = self.client.get("/chat/iniciar/")
        self.assertEqual(resp2.json()["conversacion_id"], conv_id)
        self.assertEqual(len(resp2.json()["historial"]), 2)

    def test_18_confirmacion_formal_del_presupuesto(self):
        """18. Solo 'CONFIRMAR PRESUPUESTO' confirma y persiste variantes sin descontar stock."""
        guardar_presupuesto_pendiente(
            conversacion_id=self.conv.id,
            items=[{"prenda_id": self.campera.id, "cantidad": 1, "talle": "M"}],
        )
        guardar_datos_cliente_presupuesto(self.conv.id, "Ana Gomez", "ana@test.com")
        pres = confirmar_presupuesto_pendiente(self.conv.id)
        self.assertEqual(pres.detalles.first().talle, "M")
        self.var_camp_m.refresh_from_db()
        self.assertEqual(self.var_camp_m.stock, 4)

    def test_19_compatibilidad_presupuestos_historicos(self):
        """19. Presupuesto histórico sin variante ni talle sigue generando PDF correctamente."""
        pres = Presupuesto.objects.create(conversacion=self.conv, nombre_cliente="Hist", email_cliente="h@test.com")
        DetallePresupuesto.objects.create(
            presupuesto=pres, prenda=self.campera, variante=None, talle="",
            nombre_prenda=self.campera.nombre, cantidad=1, precio_unitario=self.campera.precio
        )
        pdf = generar_pdf_presupuesto(pres)
        self.assertTrue(pdf.startswith(b"%PDF"))

    def test_20_compatibilidad_productos_talle_unico(self):
        """20. Producto con talle 'Único' se presupuesta directamente sin pedir talle."""
        res = guardar_presupuesto_pendiente(
            conversacion_id=self.conv.id,
            items=[{"prenda_id": self.gorra.id, "cantidad": 2}],
        )
        self.assertTrue(res["guardado"])
        self.assertEqual(res["productos"][0]["talle"], "Único")






class Fase8CatalogoRealYSeleccionTests(TestCase):
    """Tests de Fase 8: catálogo real, sin alucinaciones ni sustitución de productos."""

    def setUp(self):
        self.conv = Conversacion.objects.create()
        self.nike_pegasus = Prenda.objects.create(
            nombre="Nike Pegasus 41",
            precio=200000,
            stock=7,
            categoria="calzado",
            disponible=True,
        )
        self.nike_downshifter = Prenda.objects.create(
            nombre="Nike Downshifter 13",
            precio=150000,
            stock=4,
            categoria="calzado",
            disponible=True,
        )

    def test_consulta_zaparillas_nike_devuelve_solo_catalogo_real(self):
        from agente_ia.services import resolver_consulta_catalogo_directa

        resp = resolver_consulta_catalogo_directa(
            "Buenas tarde, me gustaria ver las zaparillas Nike que tengas en la tienda",
            conversacion_id=self.conv.id,
        )
        self.assertIsNotNone(resp)
        self.assertIn("Nike Pegasus 41", resp)
        self.assertIn("Nike Downshifter 13", resp)
        self.assertNotIn("Air Max 270", resp)
        self.assertNotIn("Air Jordan", resp)

    def test_consulta_mostrame_algunas_opciones_devuelve_catalogo_real(self):
        from agente_ia.services import resolver_consulta_catalogo_directa

        resp = resolver_consulta_catalogo_directa(
            "si mostrame algunas opciones",
            conversacion_id=self.conv.id,
        )
        self.assertIsNotNone(resp)
        self.assertIn("Nike Pegasus 41", resp)

    def test_buscar_prenda_por_mencion_no_sustituye_producto_inexistente(self):
        from agente_ia.services import _buscar_prenda_en_catalogo_por_mencion

        self.assertIsNone(_buscar_prenda_en_catalogo_por_mencion("Zaparilla Nike Air Jordan"))
        self.assertIsNone(_buscar_prenda_en_catalogo_por_mencion("zaparilla Nike Dunk High"))
        self.assertEqual(
            _buscar_prenda_en_catalogo_por_mencion("Nike Pegasus 41"),
            self.nike_pegasus,
        )


class Fase81DatosClienteOTPYPDFTests(TestCase):
    """Tests de Fase 8.1: datos reales del cliente, OTP oculto, expiración 10m/24h y PDF."""

    def setUp(self):
        from productos.models import VariantePrenda
        self.prenda = Prenda.objects.create(
            nombre="Nike Pegasus 41 Test",
            precio=200000,
            stock=5,
            categoria="calzado",
            disponible=True,
        )
        self.variante = VariantePrenda.objects.create(
            prenda=self.prenda, talle="42", color="Negro", stock=5
        )
        self.conv = Conversacion.objects.create(session_key="sess-fase81-a")
        guardar_presupuesto_pendiente(
            conversacion_id=self.conv.id,
            items=[{"prenda_id": self.prenda.id, "variante_id": self.variante.id, "talle": "42", "cantidad": 1}],
        )

    def test_datos_reales_cliente_se_guardan_y_rechaza_placeholders(self):
        from django.core.exceptions import ValidationError
        from agente_ia.services import guardar_datos_cliente_presupuesto

        with self.assertRaises(ValidationError):
            guardar_datos_cliente_presupuesto(self.conv.id, "Cliente", "cliente@example.com")

        res = guardar_datos_cliente_presupuesto(
            self.conv.id, "Pablo Aguirre", "walter.y.brun@gmail.com"
        )
        self.assertTrue(res["guardado"])
        self.conv.refresh_from_db()
        self.assertEqual(res["nombre"], "Pablo Aguirre")
        self.assertEqual(res["email"], "walter.y.brun@gmail.com")

    def test_otp_no_se_expone_y_autoriza_24h_misma_sesion_y_pdf(self):
        from datetime import timedelta
        from django.core import mail
        from django.core.exceptions import ValidationError
        from django.utils import timezone
        from agente_ia.models import VerificacionEmailPresupuesto
        from agente_ia.services import (
            enviar_codigo_verificacion_presupuestos,
            verificar_codigo_presupuestos,
            obtener_pdf_presupuesto,
            confirmar_presupuesto_pendiente,
            guardar_datos_cliente_presupuesto,
        )

        guardar_datos_cliente_presupuesto(self.conv.id, "Pablo Aguirre", "walter.y.brun@gmail.com")
        conf = confirmar_presupuesto_pendiente(self.conv.id)
        presupuesto_id = conf.id

        # PDF bloqueado antes de verificar
        with self.assertRaises(ValidationError):
            obtener_pdf_presupuesto(self.conv.id, presupuesto_id)

        # Enviar OTP: no debe estar en el retorno
        res_envio = enviar_codigo_verificacion_presupuestos(self.conv.id, "walter.y.brun@gmail.com")
        self.assertTrue(res_envio["enviado"])
        self.assertNotRegex(str(res_envio), r"\b\d{6}\b")
        self.assertEqual(len(mail.outbox), 1)
        import re
        m_code = re.search(r"\b(\d{6})\b", mail.outbox[0].body)
        self.assertIsNotNone(m_code)
        codigo_real = m_code.group(1)

        # Código vencido (>10 minutos) es rechazado
        verif = VerificacionEmailPresupuesto.objects.filter(session_key="sess-fase81-a").latest("id")
        verif.fecha_expiracion = timezone.now() - timedelta(minutes=1)
        verif.save()
        with self.assertRaises(ValidationError):
            verificar_codigo_presupuestos(self.conv.id, "walter.y.brun@gmail.com", codigo_real)

        # Restaurar vigencia (<10 minutos) y verificar correctamente -> autoriza 24h
        verif.fecha_expiracion = timezone.now() + timedelta(minutes=9)
        verif.save()
        res_verif = verificar_codigo_presupuestos(self.conv.id, "walter.y.brun@gmail.com", codigo_real)
        self.assertTrue(res_verif["verificado"])
        verif.refresh_from_db()
        self.assertGreater(verif.fecha_expiracion, timezone.now() + timedelta(hours=23))

        # PDF habilitado en la misma sesión
        res_pdf = obtener_pdf_presupuesto(self.conv.id, presupuesto_id)
        self.assertIn(f"/presupuestos/{presupuesto_id}/pdf", res_pdf["enlace"])

        # Otra sesión NO está autorizada
        otra_conv = Conversacion.objects.create(session_key="sess-fase81-b")
        with self.assertRaises(ValidationError):
            obtener_pdf_presupuesto(otra_conv.id, presupuesto_id)


class Fase82ContinuidadYSeleccionAcumulativaTests(TestCase):
    """Tests obligatorios de Fase 8.2: selección acumulativa, presupuesto nuevo, erratas y despedidas."""

    def setUp(self):
        from productos.models import VariantePrenda
        self.handball = Prenda.objects.create(
            nombre="Zapatillas Handball Spezial",
            precio=200000,
            stock=6,
            categoria="calzado",
            disponible=True,
        )
        self.var_handball = VariantePrenda.objects.create(
            prenda=self.handball, talle="41", color="Azul", stock=6
        )
        self.adistar = Prenda.objects.create(
            nombre="Zapatillas Adistar Control 3",
            precio=210000,
            stock=11,
            categoria="calzado",
            disponible=True,
        )
        self.var_adistar = VariantePrenda.objects.create(
            prenda=self.adistar, talle="42", color="Blanco", stock=11
        )
        self.nike = Prenda.objects.create(
            nombre="Nike Pegasus 41",
            precio=200000,
            stock=7,
            categoria="calzado",
            disponible=True,
        )
        self.conv = Conversacion.objects.create(session_key="sess-fase82")

    def test_01_a_08_seleccion_acumulativa_completa(self):
        from agente_ia.services import (
            resolver_consulta_catalogo_directa,
            interpretar_y_aplicar_modificacion,
            obtener_seleccion_informativa,
        )

        # 1. Iniciar selección con 3 Handball Spezial
        r1 = resolver_consulta_catalogo_directa("quiero 3 Zapatillas Handball Spezial", self.conv.id)
        self.assertIn("600.000", r1)

        # 4. Quitar 1 unidad sin alterar los demás
        r2 = interpretar_y_aplicar_modificacion(self.conv.id, "ahora quiero sacar 1 Zapatillas Handball Spezial")
        self.assertIsNotNone(r2)
        sel = obtener_seleccion_informativa(self.conv.id)
        self.assertEqual(sel["productos"][0]["cantidad"], 2)
        self.assertEqual(sel["total"], 400000)

        # 2. Agregar otro producto sin perder el anterior
        r3 = resolver_consulta_catalogo_directa("ahora quiero añadir 1 Zapatillas Adistar Control 3", self.conv.id)
        self.assertIsNone(r3)  # Debe derivar a modificación acumulativa
        r3_mod = interpretar_y_aplicar_modificacion(self.conv.id, "ahora quiero añadir 1 Zapatillas Adistar Control 3")
        self.assertIsNotNone(r3_mod)
        sel = obtener_seleccion_informativa(self.conv.id)
        self.assertEqual(len(sel["productos"]), 2)
        self.assertEqual(sel["total"], 610000)

        # 3. Agregar unidades de un producto ya seleccionado
        interpretar_y_aplicar_modificacion(self.conv.id, "agregar 1 Zapatillas Adistar Control 3")
        sel = obtener_seleccion_informativa(self.conv.id)
        adistar_item = [x for x in sel["productos"] if x["prenda_id"] == self.adistar.id][0]
        self.assertEqual(adistar_item["cantidad"], 2)

        # 6. Cambiar una cantidad
        interpretar_y_aplicar_modificacion(self.conv.id, "cambiar a 1 Zapatillas Adistar Control 3")
        sel = obtener_seleccion_informativa(self.conv.id)
        adistar_item = [x for x in sel["productos"] if x["prenda_id"] == self.adistar.id][0]
        self.assertEqual(adistar_item["cantidad"], 1)

        # 5. Retirar producto cuando su cantidad llega a cero
        interpretar_y_aplicar_modificacion(self.conv.id, "quitar 2 Zapatillas Handball Spezial")
        sel = obtener_seleccion_informativa(self.conv.id)
        self.assertEqual(len(sel["productos"]), 1)
        self.assertEqual(sel["productos"][0]["prenda_id"], self.adistar.id)
        self.assertEqual(sel["total"], 210000)

    def test_09_iniciar_presupuesto_nuevo_no_mezcla_seleccion(self):
        from agente_ia.services import (
            resolver_consulta_catalogo_directa,
            obtener_seleccion_informativa,
        )

        resolver_consulta_catalogo_directa("quiero 2 Zapatillas Handball Spezial", self.conv.id)
        resp = resolver_consulta_catalogo_directa("Quiero comenzar un presupuesto nuevo", self.conv.id)
        self.assertIn("presupuesto nuevo", resp.lower())
        sel = obtener_seleccion_informativa(self.conv.id)
        self.assertFalse(sel and sel.get("productos"))

    def test_10_y_11_despedida_no_altera_estado_y_permite_nueva_consulta(self):
        from agente_ia.services import (
            resolver_consulta_catalogo_directa,
            obtener_seleccion_informativa,
        )

        resolver_consulta_catalogo_directa("quiero 2 Zapatillas Handball Spezial", self.conv.id)
        resp_despedida = resolver_consulta_catalogo_directa("bueno eso es todo", self.conv.id)
        self.assertIn("hasta luego", resp_despedida.lower())
        sel = obtener_seleccion_informativa(self.conv.id)
        self.assertEqual(sel["productos"][0]["cantidad"], 2)

        resp_nueva = resolver_consulta_catalogo_directa("mostrame las zapatillas nike", self.conv.id)
        self.assertIn("Nike Pegasus 41", resp_nueva)

    def test_12_correccion_errata_marca_sin_inventar(self):
        from agente_ia.services import resolver_consulta_catalogo_directa

        resp = resolver_consulta_catalogo_directa("mostrame zapatillas nick", self.conv.id)
        self.assertIn("Nike Pegasus 41", resp)
        self.assertNotIn("Air Jordan", resp)


class RegresionSeguridadOTPTests(TestCase):
    """Tests de regresión OTP: respuesta determinista, sin exposición en chat ni historial."""

    def setUp(self):
        from productos.models import VariantePrenda
        from agente_ia.services import guardar_datos_cliente_presupuesto, confirmar_presupuesto_pendiente

        self.prenda = Prenda.objects.create(
            nombre="Zapatillas OTP Test",
            precio=100000,
            stock=5,
            categoria="calzado",
            disponible=True,
        )
        self.var = VariantePrenda.objects.create(prenda=self.prenda, talle="42", color="Negro", stock=5)
        self.conv = Conversacion.objects.create(session_key="sess-regresion-otp")
        guardar_presupuesto_pendiente(
            conversacion_id=self.conv.id,
            items=[{"prenda_id": self.prenda.id, "variante_id": self.var.id, "talle": "42", "cantidad": 1}],
        )
        guardar_datos_cliente_presupuesto(self.conv.id, "Pablo Aguirre", "walter.y.brun@gmail.com")
        self.presupuesto = confirmar_presupuesto_pendiente(self.conv.id)

    def test_solicitud_otp_determinista_y_bloqueo_123456(self):
        from unittest.mock import MagicMock, patch
        from agente_ia.orchestrator import AgenteOrquestador
        from agente_ia.models import Mensaje

        orq = AgenteOrquestador(self.conv.id)
        resultado, resp_directa, _ = orq.ejecutar_herramienta(
            "solicitar_codigo_verificacion",
            {"email": "walter.y.brun@gmail.com"},
            herramientas_permitidas=["solicitar_codigo_verificacion"],
            correo_verificado=False,
        )
        self.assertTrue(resultado["enviado"])
        self.assertIn("walter.y.brun@gmail.com", resp_directa)
        self.assertNotRegex(resp_directa, r"\b\d{6}\b")
        self.assertNotIn("10 minutos", resp_directa.lower())

        # Si Ollama intenta inventar "El código es: 123456." sin herramienta, el guardrail lo bloquea
        mock_msg = MagicMock()
        mock_msg.content = "El código es: 123456."
        mock_msg.tool_calls = None
        mock_choice = MagicMock()
        mock_choice.message = mock_msg
        mock_resp = MagicMock()
        mock_resp.choices = [mock_choice]

        mock_client = MagicMock()
        mock_client.chat.completions.create.return_value = mock_resp

        with patch("agente_ia.services.obtener_cliente_ia", return_value=mock_client):
            resp_chat = orq.conversar("mi correo es walter.y.brun@gmail.com")
            self.assertNotIn("123456", resp_chat)
            self.assertNotRegex(resp_chat, r"\b\d{6}\b")
            ultimo_msg = Mensaje.objects.filter(conversacion=self.conv).exclude(tipo="usuario").latest("id")
            self.assertNotIn("123456", ultimo_msg.contenido)


class OTPDeterministaYEnvioRealTests(TestCase):
    """Tests de implementación correctiva: OTP determinista, reenvío y validación de send_mail."""

    def setUp(self):
        from productos.models import VariantePrenda
        from agente_ia.services import guardar_datos_cliente_presupuesto, confirmar_presupuesto_pendiente

        self.prenda = Prenda.objects.create(
            nombre="Zapatillas OTP Determinista",
            precio=150000,
            stock=5,
            categoria="calzado",
            disponible=True,
        )
        self.var = VariantePrenda.objects.create(prenda=self.prenda, talle="41", color="Azul", stock=5)
        self.conv = Conversacion.objects.create(session_key="sess-otp-det")
        guardar_presupuesto_pendiente(
            conversacion_id=self.conv.id,
            items=[{"prenda_id": self.prenda.id, "variante_id": self.var.id, "talle": "41", "cantidad": 1}],
        )
        guardar_datos_cliente_presupuesto(self.conv.id, "Walter Brun", "walter.y.brun@gmail.com")
        self.presupuesto = confirmar_presupuesto_pendiente(self.conv.id)

    def test_01_y_02_envio_y_reenvio_determinista_sin_tool_call(self):
        from django.core import mail
        from agente_ia.models import VerificacionEmailPresupuesto
        from agente_ia.orchestrator import AgenteOrquestador

        orq = AgenteOrquestador(self.conv.id)
        # 1. Usuario envía su correo -> Django envía determinísticamente sin depender de Ollama
        resp = orq.conversar("mi correo es walter.y.brun@gmail.com")
        self.assertIn("walter.y.brun@gmail.com", resp)
        self.assertNotRegex(resp, r"\b\d{6}\b")
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(VerificacionEmailPresupuesto.objects.filter(session_key="sess-otp-det").count(), 1)

        # 2. Usuario dice que no recibió el código -> Django reenvía determinísticamente
        resp_reenvio = orq.conversar("No me llegó el código")
        self.assertIn("walter.y.brun@gmail.com", resp_reenvio)
        self.assertNotRegex(resp_reenvio, r"\b\d{6}\b")
        self.assertEqual(len(mail.outbox), 2)

    def test_04_send_mail_devuelve_cero_invalida_codigo_y_falla(self):
        from unittest.mock import patch
        from django.core.exceptions import ValidationError
        from agente_ia.models import VerificacionEmailPresupuesto
        from agente_ia.services import enviar_codigo_verificacion_presupuestos

        with patch("agente_ia.services.send_mail", return_value=0):
            with self.assertRaises(ValidationError):
                enviar_codigo_verificacion_presupuestos(self.conv.id, "walter.y.brun@gmail.com")

        verif = VerificacionEmailPresupuesto.objects.filter(session_key="sess-otp-det").latest("id")
        self.assertTrue(verif.usado)

    def test_06_limite_tres_solicitudes_por_hora(self):
        from django.core.exceptions import ValidationError
        from agente_ia.services import enviar_codigo_verificacion_presupuestos

        for _ in range(3):
            enviar_codigo_verificacion_presupuestos(self.conv.id, "walter.y.brun@gmail.com")
        with self.assertRaises(ValidationError):
            enviar_codigo_verificacion_presupuestos(self.conv.id, "walter.y.brun@gmail.com")

    def test_07_correo_distinto_al_presupuesto_es_rechazado(self):
        from django.core.exceptions import ValidationError
        from agente_ia.services import enviar_codigo_verificacion_presupuestos

        with self.assertRaises(ValidationError):
            enviar_codigo_verificacion_presupuestos(self.conv.id, "otro@gmail.com")


class FlujoADescargaPresupuestoActualTests(TestCase):
    """Tests de separación de flujos: Flujo A (actual sin OTP) vs Flujo B (historial con OTP)."""

    def setUp(self):
        from productos.models import VariantePrenda
        from agente_ia.services import guardar_presupuesto_pendiente

        self.prenda = Prenda.objects.create(
            nombre="Zapatilla Flujo A",
            precio=120000,
            stock=5,
            categoria="calzado",
            disponible=True,
        )
        self.var = VariantePrenda.objects.create(prenda=self.prenda, talle="42", color="Negro", stock=5)
        self.conv = Conversacion.objects.create(session_key="sess-flujo-a")
        guardar_presupuesto_pendiente(
            conversacion_id=self.conv.id,
            items=[{"prenda_id": self.prenda.id, "variante_id": self.var.id, "talle": "42", "cantidad": 1}],
        )

    def test_flujo_a_registra_nombre_apellido_correo_sin_otp_y_descarga_pdf(self):
        from django.core import mail
        from agente_ia.orchestrator import AgenteOrquestador
        from agente_ia.models import Presupuesto

        orq = AgenteOrquestador(self.conv.id)
        r1 = orq.conversar("Quiero descargar el presupuesto que acabamos de armar")
        self.assertIn("nombre, apellido y correo electrónico", r1)
        self.assertEqual(len(mail.outbox), 0)

        r2 = orq.conversar("Juan Pérez, juan@gmail.com")
        self.assertIn("/pdf/", r2)
        self.assertEqual(len(mail.outbox), 0)

        pres = Presupuesto.objects.filter(conversacion=self.conv).latest("id")
        self.assertEqual(pres.nombre_cliente, "Juan Pérez")
        self.assertEqual(pres.email_cliente, "juan@gmail.com")

        # Descarga HTTP permitida en la misma sesión sin OTP
        session = self.client.session
        session.save()
        from django.contrib.sessions.models import Session
        # Usar misma session_key
        self.conv.session_key = session.session_key
        self.conv.save(update_fields=["session_key"])
        resp_pdf = self.client.get(f"/chat/presupuestos/{pres.id}/pdf/")
        self.assertEqual(resp_pdf.status_code, 200)
        self.assertEqual(resp_pdf["Content-Type"], "application/pdf")

    def test_flujo_b_historial_sigue_protegido_por_otp(self):
        from agente_ia.models import Presupuesto
        otra_conv = Conversacion.objects.create(session_key="sess-otra-sesion")
        pres_ant = Presupuesto.objects.create(
            conversacion=otra_conv,
            nombre_cliente="Juan Pérez",
            email_cliente="juan@gmail.com",
        )
        session = self.client.session
        session.save()
        resp_pdf = self.client.get(f"/chat/presupuestos/{pres_ant.id}/pdf/")
        self.assertEqual(resp_pdf.status_code, 403)


class RegresionContinuidadPresupuestoTests(TestCase):
    """Test de regresión: continuidad de productos de distintas categorías al armar presupuesto."""

    def setUp(self):
        from productos.models import VariantePrenda
        self.remera = Prenda.objects.create(
            nombre="Remera Adidas Essentials",
            precio=44500,
            stock=10,
            categoria="remeras",
            disponible=True,
        )
        VariantePrenda.objects.create(prenda=self.remera, talle="Único", color="Negro", stock=10)
        self.pantalon = Prenda.objects.create(
            nombre="Pantalón Columbia Tidal Roamer II Stretch",
            precio=137000,
            stock=5,
            categoria="pantalones",
            disponible=True,
        )
        VariantePrenda.objects.create(prenda=self.pantalon, talle="Único", color="Gris", stock=5)
        self.campera_no_sel = Prenda.objects.create(
            nombre="Campera Reebok Icon Classic",
            precio=180000,
            stock=5,
            categoria="camperas",
            disponible=True,
        )
        self.conv = Conversacion.objects.create(session_key="sess-reg-cont")

    def test_escenario_completo_dos_productos_distintas_categorias_y_armar_presupuesto(self):
        from agente_ia.orchestrator import AgenteOrquestador

        orq = AgenteOrquestador(self.conv.id)
        r1 = orq.conversar("Buenas tardes, quiero ver remeras Adidas.")
        self.assertIn("Remera Adidas Essentials", r1)

        r2 = orq.conversar("Quiero comprar 2 Remera Adidas Essentials.")
        self.assertIn("89.000", r2)

        r3 = orq.conversar("¿Tenés pantalones?")
        self.assertIn("Pantalón Columbia Tidal Roamer II Stretch", r3)

        r4 = orq.conversar("Dame 1 Pantalón Columbia Tidal Roamer II Stretch.")
        self.assertIn("137.000", r4)

        r5 = orq.conversar("Armame un presupuesto.")
        self.assertIn("2 x Remera Adidas Essentials", r5)
        self.assertIn("89.000", r5)
        self.assertIn("1 x Pantalón Columbia Tidal Roamer II Stretch", r5)
        self.assertIn("137.000", r5)
        self.assertIn("226.000", r5)
        self.assertIn("CONFIRMAR PRESUPUESTO", r5)
        self.assertNotIn("Reebok", r5)

        self.conv.refresh_from_db()
        items_pend = self.conv.datos_presupuesto_pendiente.get("items", [])
        self.assertEqual(len(items_pend), 2)


class AuditoriaIntegralFiltrosVariantesPresupuestoTests(TestCase):
    """Tests para Problemas A (filtros), B (selección talles) y C (continuidad presupuesto)."""

    def setUp(self):
        from productos.models import VariantePrenda
        self.remera_adidas = Prenda.objects.create(
            nombre="Remera Adidas Base Essentials 3 Stripes",
            precio=44500,
            stock=10,
            categoria="remeras",
            disponible=True,
        )
        self.var_xl = VariantePrenda.objects.create(prenda=self.remera_adidas, talle="XL", color="Negro", stock=5)
        self.var_xxl = VariantePrenda.objects.create(prenda=self.remera_adidas, talle="XXL", color="Negro", stock=5)

        self.zapa_campus = Prenda.objects.create(
            nombre="Zapatillas Campus 00s Adidas",
            precio=190000,
            stock=6,
            categoria="calzado",
            disponible=True,
        )
        self.var_42 = VariantePrenda.objects.create(prenda=self.zapa_campus, talle="42", color="Negro", stock=3)
        self.var_44 = VariantePrenda.objects.create(prenda=self.zapa_campus, talle="44", color="Negro", stock=3)

        self.campera_reebok = Prenda.objects.create(
            nombre="Campera Reebok Icon Elements Ft Fz",
            precio=180000,
            stock=5,
            categoria="camperas",
            disponible=True,
        )
        self.conv = Conversacion.objects.create(session_key="sess-auditoria-abc")

    def test_problema_a_filtro_combinado_marca_y_categoria(self):
        from agente_ia.services import resolver_consulta_catalogo_directa

        r_rem = resolver_consulta_catalogo_directa("Quiero ver remeras Adidas", self.conv.id)
        self.assertIn("Remera Adidas Base Essentials 3 Stripes", r_rem)
        self.assertNotIn("Campus 00s", r_rem)

        r_zapa = resolver_consulta_catalogo_directa("¿Tenés zapatillas Adidas?", self.conv.id)
        self.assertIn("Zapatillas Campus 00s", r_zapa)
        self.assertNotIn("Remera Adidas", r_zapa)

        r_vacio = resolver_consulta_catalogo_directa("¿Tenés pantalones Adidas?", self.conv.id)
        self.assertIn("no tenemos pantalones 'adidas'", r_vacio.lower())

    def test_problema_b_y_c_seleccion_secuencial_talles_y_presupuesto_completo(self):
        from agente_ia.orchestrator import AgenteOrquestador

        orq = AgenteOrquestador(self.conv.id)
        orq.conversar("Quiero 2 Remera Adidas Base Essentials 3 Stripes")
        orq.conversar("Dame 1 Zapatillas Campus 00s Adidas")

        r_prep = orq.conversar("Armame el presupuesto")
        self.assertIn("Remera Adidas Base Essentials 3 Stripes", r_prep)
        self.assertIn("XL", r_prep)

        r_xl = orq.conversar("Selecciono XL")
        self.assertNotIn("Reebok", r_xl)
        self.assertIn("Zapatillas Campus 00s Adidas", r_xl)
        self.assertIn("42", r_xl)

        r_42 = orq.conversar("Selecciono 42")
        self.assertIn("2 x Remera Adidas Base Essentials 3 Stripes (Talle XL)", r_42)
        self.assertIn("1 x Zapatillas Campus 00s Adidas (Talle 42)", r_42)
        self.assertIn("279.000", r_42)
        self.assertIn("CONFIRMAR PRESUPUESTO", r_42)
        self.assertNotIn("Reebok", r_42)

        self.conv.refresh_from_db()
        items = self.conv.datos_presupuesto_pendiente.get("items", [])
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["talle"], "XL")
        self.assertEqual(items[1]["talle"], "42")


class DescargaPresupuestoHistoricoEnrutamientoTests(TestCase):
    """Tests para enrutamiento determinista de descarga de presupuestos históricos (sin caer al catálogo)."""

    def setUp(self):
        from datetime import timedelta
        from django.utils import timezone
        from agente_ia.models import Presupuesto, VerificacionEmailPresupuesto

        self.conv = Conversacion.objects.create(session_key="sess-hist-pdf")
        self.pres1 = Presupuesto.objects.create(
            conversacion=self.conv,
            nombre_cliente="Walter Brun",
            email_cliente="walter.y.brun@gmail.com",
        )
        VerificacionEmailPresupuesto.objects.create(
            email="walter.y.brun@gmail.com",
            session_key="sess-hist-pdf",
            codigo_hash="hash",
            fecha_expiracion=timezone.now() + timedelta(hours=24),
            usado=True,
            verificado=True,
        )

    def test_un_solo_presupuesto_si_quiero_descargar_entrega_pdf(self):
        from agente_ia.orchestrator import AgenteOrquestador
        orq = AgenteOrquestador(self.conv.id)
        resp = orq.conversar("Sí, quiero descargar")
        self.assertIn(f"/chat/presupuestos/{self.pres1.id}/pdf/", resp)
        resp2 = orq.conversar("quiero descargar el presupuesto")
        self.assertIn(f"/chat/presupuestos/{self.pres1.id}/pdf/", resp2)

    def test_varios_presupuestos_pregunta_cual_y_luego_selecciona_por_numero_y_primero(self):
        from agente_ia.models import Presupuesto
        from agente_ia.orchestrator import AgenteOrquestador

        pres2 = Presupuesto.objects.create(
            conversacion=self.conv,
            nombre_cliente="Walter Brun",
            email_cliente="walter.y.brun@gmail.com",
        )
        orq = AgenteOrquestador(self.conv.id)
        r_preg = orq.conversar("Sí, quiero descargar")
        self.assertIn("¿Cuál querés descargar?", r_preg)

        r_num = orq.conversar(f"Presupuesto #{self.pres1.id}")
        self.assertIn(f"/chat/presupuestos/{self.pres1.id}/pdf/", r_num)

        r_prim = orq.conversar("El primero")
        self.assertIn(f"/chat/presupuestos/{pres2.id}/pdf/", r_prim)

        r_seg = orq.conversar("El segundo")
        self.assertIn(f"/chat/presupuestos/{self.pres1.id}/pdf/", r_seg)

        r_dir = orq.conversar(f"Quiero descargar el presupuesto número {self.pres1.id}")
        self.assertIn(f"/chat/presupuestos/{self.pres1.id}/pdf/", r_dir)


class VerificacionOTPContinuaHistorialTests(TestCase):
    """Tests para verificar que tras validar OTP se muestra automáticamente el historial."""

    def setUp(self):
        from django.core import mail
        from agente_ia.models import Presupuesto
        from agente_ia.services import enviar_codigo_verificacion_presupuestos

        self.conv = Conversacion.objects.create(session_key="sess-otp-hist-auto")
        self.pres1 = Presupuesto.objects.create(
            conversacion=self.conv,
            nombre_cliente="Walter Brun",
            email_cliente="walter.y.brun@gmail.com",
        )
        enviar_codigo_verificacion_presupuestos(self.conv.id, "walter.y.brun@gmail.com")
        import re
        m_code = re.search(r"\b(\d{6})\b", mail.outbox[-1].body)
        self.codigo_real = m_code.group(1)

    def test_otp_correcto_muestra_historial_automaticamente(self):
        from agente_ia.orchestrator import AgenteOrquestador
        orq = AgenteOrquestador(self.conv.id)
        resp = orq.conversar(self.codigo_real)
        self.assertIn("Correo electrónico verificado correctamente", resp)
        self.assertIn(f"#{self.pres1.id}", resp)

    def test_otp_incorrecto_no_muestra_historial(self):
        from agente_ia.orchestrator import AgenteOrquestador
        orq = AgenteOrquestador(self.conv.id)
        resp = orq.conversar("000000")
        self.assertNotIn(f"Presupuesto #{self.pres1.id}", resp)


class AuditoriaNoCreacionPresupuestoEnHistorialTests(TestCase):
    """Verifica que consultar el historial nunca crea presupuestos y que generar_presupuesto rechaza ítems vacíos."""

    def test_consultar_historial_no_crea_presupuestos(self):
        from django.core import mail
        from agente_ia.models import Presupuesto
        from agente_ia.orchestrator import AgenteOrquestador
        import re

        conv = Conversacion.objects.create(session_key="sess-no-create-hist")
        Presupuesto.objects.create(
            conversacion=conv,
            nombre_cliente="Walter Brun",
            email_cliente="walter.y.brun@gmail.com",
        )
        conteo_inicial = Presupuesto.objects.count()

        orq = AgenteOrquestador(conv.id)
        orq.conversar("walter.y.brun@gmail.com")
        cod = re.search(r"\b(\d{6})\b", mail.outbox[-1].body).group(1)
        orq.conversar(cod)
        orq.conversar("Sí, quiero descargar")

        self.assertEqual(Presupuesto.objects.count(), conteo_inicial)

    def test_generar_presupuesto_rechaza_items_vacios(self):
        from django.core.exceptions import ValidationError
        from agente_ia.services import generar_presupuesto

        with self.assertRaises(ValidationError):
            generar_presupuesto(nombre_cliente="Walter Brun", email_cliente="walter.y.brun@gmail.com", items=[])
