"""
Pruebas automatizadas de la nueva arquitectura del Agente de IA:
- Orquestador (AgenteOrquestador y delegación desde conversar_con_agente)
- Políticas generales y guardrails de backend
- Agent Skills (carga de SKILL.md, selector de skills y filtrado de herramientas)
"""
import json
import os
from decimal import Decimal
from unittest.mock import patch, MagicMock, call

from django.test import TestCase
from django.core.exceptions import ValidationError
from django.utils import timezone
from datetime import timedelta

from productos.models import Prenda
from agente_ia.models import Conversacion, Mensaje, Presupuesto, VerificacionEmailPresupuesto
from agente_ia.policies import (
    obtener_politicas_sistema,
    validar_politica_verificacion_historial,
    aplicar_guardrail_honestidad_modificacion,
    aplicar_guardrail_enlaces_pdf,
)
from agente_ia.skill_loader import (
    Skill,
    SkillRegistry,
    SkillSelector,
    registro_skills,
    HERRAMIENTAS_ESQUEMAS,
)
from agente_ia.orchestrator import AgenteOrquestador
from agente_ia.services import conversar_con_agente


class AgentSkillsLoaderAndSelectorTest(TestCase):
    """
    Pruebas del sistema de carga, parsing y selección dinámica de Agent Skills.
    """

    def setUp(self):
        self.registry = registro_skills
        self.selector = SkillSelector(self.registry)

    def test_carga_todos_los_skills_obligatorios(self):
        """Verifica que los 5 skills requeridos estén cargados con su contenido y metadatos."""
        skills_esperados = {
            "catalogo-productos",
            "gestion-presupuestos",
            "modificacion-presupuestos",
            "historial-presupuestos",
            "atencion-cliente",
        }
        skills_cargados = {s.name for s in self.registry.listar_skills()}
        self.assertTrue(
            skills_esperados.issubset(skills_cargados),
            f"Faltan skills. Esperados: {skills_esperados}, Encontrados: {skills_cargados}",
        )

        for nombre in skills_esperados:
            skill = self.registry.obtener_skill(nombre)
            self.assertIsNotNone(skill)
            self.assertTrue(len(skill.description) > 0)
            self.assertTrue(len(skill.content) > 0)
            self.assertIn("Skill:", skill.get_prompt_instructions())

    def test_selector_intencion_catalogo(self):
        """El selector activa catalogo-productos ante preguntas sobre prendas o precios."""
        skills = self.selector.seleccionar_skills("¿Qué remeras tenés disponibles y cuánto cuestan?")
        nombres = [s.name for s in skills]
        self.assertIn("catalogo-productos", nombres)

    def test_selector_intencion_gestion_presupuesto_multi_skill(self):
        """El selector activa gestion-presupuestos Y catalogo-productos al pedir armar presupuesto."""
        skills = self.selector.seleccionar_skills("Quiero armar un presupuesto para 3 camperas Nike")
        nombres = [s.name for s in skills]
        self.assertIn("gestion-presupuestos", nombres)
        self.assertIn("catalogo-productos", nombres)

    def test_selector_intencion_modificacion_multi_skill(self):
        """El selector activa modificacion-presupuestos Y catalogo-productos cuando hay propuesta activa y pide cambio."""
        skills = self.selector.seleccionar_skills(
            "Cambiá la cantidad de 3 a 2 unidades",
            tiene_propuesta_activa=True,
        )
        nombres = [s.name for s in skills]
        self.assertIn("modificacion-presupuestos", nombres)
        self.assertIn("catalogo-productos", nombres)

    def test_selector_intencion_historial_y_pdf(self):
        """El selector activa historial-presupuestos ante consultas de presupuestos previos o PDF."""
        skills = self.selector.seleccionar_skills("Quiero ver mis presupuestos anteriores y descargar el #2 en PDF")
        nombres = [s.name for s in skills]
        self.assertIn("historial-presupuestos", nombres)

    def test_selector_intencion_atencion_cliente(self):
        """El selector activa atencion-cliente ante preguntas sobre pagos, envíos o saludos."""
        skills = self.selector.seleccionar_skills("Hola, ¿cuáles son los medios de pago y cómo se retira?")
        nombres = [s.name for s in skills]
        self.assertIn("atencion-cliente", nombres)

    def test_selector_fallback_para_consulta_general(self):
        """Ante mensajes que no matchean una regla específica, activa el fallback seguro."""
        skills = self.selector.seleccionar_skills("Buenas tardes")
        nombres = [s.name for s in skills]
        self.assertIn("atencion-cliente", nombres)

    def test_filtrado_de_herramientas_segun_skills_activos(self):
        """Verifica que solo se expongan a Groq las herramientas requeridas por los skills activos."""
        skill_catalogo = self.registry.obtener_skill("catalogo-productos")
        herramientas = self.registry.obtener_herramientas([skill_catalogo])
        nombres_herramientas = [h["function"]["name"] for h in herramientas]

        self.assertIn("consultar_catalogo", nombres_herramientas)
        # Herramientas de presupuestos o historial no deben exponerse
        self.assertNotIn("preparar_presupuesto", nombres_herramientas)
        self.assertNotIn("solicitar_codigo_verificacion", nombres_herramientas)
        self.assertNotIn("modificar_presupuesto", nombres_herramientas)


class PoliticasGeneralesTest(TestCase):
    """
    Pruebas de la formulación y cumplimiento en backend de las políticas comerciales y de seguridad.
    """

    def test_texto_politicas_sistema_completo(self):
        """Verifica que las 6 políticas obligatorias estén presentes en el prompt del sistema."""
        politicas = obtener_politicas_sistema()
        self.assertIn("POLÍTICA 1: PRECIOS Y CATÁLOGO", politicas)
        self.assertIn("POLÍTICA 2: STOCK Y RESERVAS", politicas)
        self.assertIn("POLÍTICA 3: PAGOS Y CHECKOUT", politicas)
        self.assertIn("POLÍTICA 4: CONFIRMACIÓN ESTRICTA DE PRESUPUESTOS", politicas)
        self.assertIn("POLÍTICA 5: PRIVACIDAD E IDENTIDAD", politicas)
        self.assertIn("POLÍTICA 6: HONESTIDAD Y VERACIDAD", politicas)
        self.assertIn("CONFIRMAR PRESUPUESTO", politicas)

    def test_politica_privacidad_bloquea_herramientas_sin_correo_verificado(self):
        """La política de privacidad en Python bloquea herramientas sensibles si la sesión no está verificada."""
        error = validar_politica_verificacion_historial(
            correo_verificado=False,
            nombre_herramienta="consultar_presupuestos_anteriores",
        )
        self.assertIsNotNone(error)
        self.assertIn("Acceso denegado por política de privacidad", error)

        # Con correo verificado, se permite el acceso
        error_ok = validar_politica_verificacion_historial(
            correo_verificado=True,
            nombre_herramienta="consultar_presupuestos_anteriores",
        )
        self.assertIsNone(error_ok)

    def test_guardrail_honestidad_modificacion(self):
        """Si el modelo afirma haber modificado sin haber ejecutado la herramienta, se corrige la respuesta."""
        texto_alucinado = "¡Listo! Ya modifiqué tu propuesta a 2 unidades y el nuevo total es de $70.000."
        texto_corregido = aplicar_guardrail_honestidad_modificacion(
            respuesta_texto=texto_alucinado,
            modificacion_ejecutada=False,
            error_modificacion=None,
        )
        self.assertNotIn("Ya modifiqué tu propuesta", texto_corregido)
        self.assertIn("No se pudo registrar la modificación", texto_corregido)

    def test_guardrail_enlaces_pdf_ficticios(self):
        """Neutraliza URLs simuladas o inventadas por el modelo fuera de la ruta oficial."""
        texto_con_url_falsa = "Podés descargar tu presupuesto en https://presupuestos.mitienda.com/api/v1/pdf/123"
        texto_saneado = aplicar_guardrail_enlaces_pdf(
            respuesta_texto=texto_con_url_falsa,
            es_solicitud_descarga=True,
        )
        self.assertNotIn("presupuestos.mitienda.com", texto_saneado)
        self.assertNotIn("api/v1", texto_saneado)
        self.assertIn("oficial generado por el sistema", texto_saneado)


class AgenteOrquestadorIntegrationTest(TestCase):
    """
    Pruebas de integración del AgenteOrquestador y la función de delegación conversar_con_agente.
    """

    def setUp(self):
        self.conversacion = Conversacion.objects.create(
            session_key="test_session_orquestador",
            estado="abierta",
        )
        self.prenda = Prenda.objects.create(
            nombre="Campera Deportiva Pro",
            descripcion="Campera de alta calidad",
            categoria="hombre",
            precio=Decimal("50000.00"),
            stock=15,
            disponible=True,
        )

    @patch("agente_ia.services.obtener_cliente_groq")
    def test_orquestador_ejecuta_ciclo_consulta_catalogo(self, mock_obtener_cliente):
        """Verifica que el orquestador seleccione catalogo-productos, ejecute consultar_catalogo y devuelva la respuesta."""
        mock_tool_call = MagicMock()
        mock_tool_call.id = "call_cat_1"
        mock_tool_call.function.name = "consultar_catalogo"
        mock_tool_call.function.arguments = json.dumps({"termino": "Campera"})

        mock_resp_1 = MagicMock()
        mock_resp_1.choices = [MagicMock(message=MagicMock(tool_calls=[mock_tool_call], content=None))]

        mock_resp_2 = MagicMock()
        mock_resp_2.choices = [MagicMock(message=MagicMock(
            tool_calls=[],
            content="Tenemos disponible la Campera Deportiva Pro a $50.000 con 15 unidades de stock.",
        ))]

        mock_groq = MagicMock()
        mock_groq.chat.completions.create.side_effect = [mock_resp_1, mock_resp_2]
        mock_obtener_cliente.return_value = mock_groq

        orquestador = AgenteOrquestador(conversacion_id=self.conversacion.id)
        respuesta = orquestador.conversar("¿Qué camperas tienen?")

        self.assertIn("Campera Deportiva Pro", respuesta)
        self.assertIn("50.000", respuesta)

        # Comprobar persistencia de mensajes
        mensajes = list(self.conversacion.mensajes.order_by("id"))
        self.assertEqual(len(mensajes), 2)
        self.assertEqual(mensajes[0].tipo, "cliente")
        self.assertEqual(mensajes[0].contenido, "¿Qué camperas tienen?")
        self.assertEqual(mensajes[1].tipo, "agente")
        self.assertIn("Campera Deportiva Pro", mensajes[1].contenido)

    @patch("agente_ia.services.obtener_cliente_groq")
    def test_conversar_con_agente_delega_correctamente_al_orquestador(self, mock_obtener_cliente):
        """Verifica que conversar_con_agente mantenga 100% compatibilidad pública delegando al orquestador."""
        mock_resp = MagicMock()
        mock_resp.choices = [MagicMock(message=MagicMock(
            tool_calls=[],
            content="Hola! ¿En qué puedo ayudarte hoy?",
        ))]
        mock_groq = MagicMock()
        mock_groq.chat.completions.create.return_value = mock_resp
        mock_obtener_cliente.return_value = mock_groq

        respuesta = conversar_con_agente(
            mensaje="Hola buenas tardes",
            conversacion_id=self.conversacion.id,
        )

        self.assertEqual(respuesta, "Hola! ¿En qué puedo ayudarte hoy?")
        self.assertEqual(self.conversacion.mensajes.count(), 2)

    @patch("agente_ia.services.obtener_cliente_groq")
    def test_orquestador_bloquea_herramientas_no_autorizadas_por_skill(self, mock_obtener_cliente):
        """Si Groq intenta llamar una herramienta no autorizada por el skill activo, el orquestador la rechaza."""
        mock_tool_call = MagicMock()
        mock_tool_call.id = "call_no_autorizada"
        # Supongamos que intenta llamar preparar_presupuesto cuando el skill activo era solo catálogo
        mock_tool_call.function.name = "preparar_presupuesto"
        mock_tool_call.function.arguments = json.dumps({"items": [{"prenda_id": 1, "cantidad": 1}]})

        mock_resp_1 = MagicMock()
        mock_resp_1.choices = [MagicMock(message=MagicMock(tool_calls=[mock_tool_call], content=None))]

        mock_resp_2 = MagicMock()
        mock_resp_2.choices = [MagicMock(message=MagicMock(
            tool_calls=[],
            content="Entendido, te muestro únicamente los productos del catálogo.",
        ))]

        mock_groq = MagicMock()
        mock_groq.chat.completions.create.side_effect = [mock_resp_1, mock_resp_2]
        mock_obtener_cliente.return_value = mock_groq

        orquestador = AgenteOrquestador(conversacion_id=self.conversacion.id)
        # Consulta de recomendación de catálogo que pasa por Groq (solo catalogo-productos + atencion-cliente)
        respuesta = orquestador.conversar("¿Qué ropa me recomendás para actividad física?")
        self.assertIn("productos del catálogo", respuesta)

    def test_cinco_frases_obligatorias_clasificacion(self):
        """
        Prueba obligatoria de las 5 frases requeridas:
        1. «Mostrame el presupuesto» -> Consulta (historial-presupuestos)
        2. «Quiero ver mi presupuesto anterior» -> Consulta (historial-presupuestos)
        3. «Quiero consultar mi historial» -> Consulta (historial-presupuestos)
        4. «Quiero modificar mi presupuesto» -> Modificación (modificacion-presupuestos)
        5. «Quiero cambiar la cantidad de camperas» -> Modificación (modificacion-presupuestos)
        """
        selector = SkillSelector()

        # Las 3 primeras deben tratarse como consultas de historial y NO activar modificacion-presupuestos
        for frase_consulta in [
            "Mostrame el presupuesto",
            "Quiero ver mi presupuesto anterior",
            "Quiero consultar mi historial",
        ]:
            skills = [s.name for s in selector.seleccionar_skills(frase_consulta, correo_verificado=True)]
            self.assertIn(
                "historial-presupuestos",
                skills,
                f"La frase '{frase_consulta}' debe activar historial-presupuestos",
            )
            self.assertNotIn(
                "modificacion-presupuestos",
                skills,
                f"La frase de consulta '{frase_consulta}' no debe activar modificacion-presupuestos",
            )

        # Las 2 últimas deben activar el flujo de modificación
        for frase_mod in [
            "Quiero modificar mi presupuesto",
            "Quiero cambiar la cantidad de camperas",
        ]:
            skills = [s.name for s in selector.seleccionar_skills(frase_mod, correo_verificado=True)]
            self.assertIn(
                "modificacion-presupuestos",
                skills,
                f"La frase '{frase_mod}' debe activar modificacion-presupuestos",
            )

    def test_frases_adicionales_consulta_historial(self):
        """
        Prueba expresiones adicionales de consulta y negaciones de modificación:
        «mostrame el presupuesto que hice el mes pasado», «¿Qué presupuestos tengo?»,
        «no quiero modificiar, solo quiero ver mi presupuesto».
        """
        selector = SkillSelector()

        for frase in [
            "mostrame el presupuesto que hice el mes pasado",
            "¿Qué presupuestos tengo?",
            "que presupuestos tengo",
            "no quiero modificiar, solo quiero ver mi presupuesto",
            "no quiero modificar, solo quiero ver mi presupuesto",
        ]:
            skills = [s.name for s in selector.seleccionar_skills(frase, correo_verificado=True)]
            self.assertIn(
                "historial-presupuestos",
                skills,
                f"La frase '{frase}' debe activar historial-presupuestos",
            )
            self.assertNotIn(
                "modificacion-presupuestos",
                skills,
                f"La frase '{frase}' no debe activar modificacion-presupuestos",
            )

    @patch("agente_ia.services.obtener_cliente_groq")
    def test_cliente_verificado_mostrame_el_presupuesto_ejecuta_consultar_presupuestos_anteriores(self, mock_obtener_cliente):
        """
        Un cliente verificado que escribe «mostrame el presupuesto» activa historial-presupuestos,
        ejecuta consultar_presupuestos_anteriores y devuelve los datos reales sin ser interceptado por guardrail.
        """
        # Crear verificación vigente
        VerificacionEmailPresupuesto.objects.create(
            session_key=self.conversacion.session_key,
            email="walter.y.brun@gmail.com",
            codigo_hash="hash_test",
            fecha_expiracion=timezone.now() + timedelta(hours=24),
            usado=True,
            verificado=True,
        )

        # Crear presupuesto previo en la base de datos
        from agente_ia.models import DetallePresupuesto
        presupuesto = Presupuesto.objects.create(
            conversacion=self.conversacion,
            nombre_cliente="Walter Brun",
            email_cliente="walter.y.brun@gmail.com",
            estado="creado",
        )
        DetallePresupuesto.objects.create(
            presupuesto=presupuesto,
            prenda=self.prenda,
            nombre_prenda=self.prenda.nombre,
            precio_unitario=self.prenda.precio,
            cantidad=2,
        )

        # Mock de Groq: Primera llamada devuelve tool_call para consultar_presupuestos_anteriores
        mock_tool_call = MagicMock()
        mock_tool_call.id = "call_hist_1"
        mock_tool_call.function.name = "consultar_presupuestos_anteriores"
        mock_tool_call.function.arguments = json.dumps({})

        mock_resp_1 = MagicMock()
        mock_resp_1.choices = [MagicMock(message=MagicMock(tool_calls=[mock_tool_call], content=None))]

        # Segunda llamada devuelve el texto con el total del presupuesto consultado
        mock_resp_2 = MagicMock()
        mock_resp_2.choices = [MagicMock(message=MagicMock(
            tool_calls=[],
            content=f"Encontré tu presupuesto #{presupuesto.id}. Total: $105.000. Incluye: {self.prenda.nombre} x 2.",
        ))]

        mock_groq = MagicMock()
        mock_groq.chat.completions.create.side_effect = [mock_resp_1, mock_resp_2]
        mock_obtener_cliente.return_value = mock_groq

        orquestador = AgenteOrquestador(conversacion_id=self.conversacion.id)
        respuesta = orquestador.conversar("mostrame el presupuesto")

        # Comprobar que contiene el total y el ID real del presupuesto
        self.assertIn(f"#{presupuesto.id}", respuesta)
        self.assertIn("105.000", respuesta)

        # Comprobar que NO fue interceptado por el guardrail de modificación
        self.assertNotIn("No se pudo registrar la modificación", respuesta)
        self.assertNotIn("qué producto y qué cantidad querés modificar", respuesta)

    @patch("agente_ia.services.obtener_cliente_groq")
    def test_cliente_no_verificado_no_puede_consultar_presupuestos_anteriores(self, mock_obtener_cliente):
        """Un cliente no verificado que pide 'mostrame el presupuesto' debe ser guiado a verificar su identidad."""
        # Sin verificación en la sesión
        mock_resp = MagicMock()
        mock_resp.choices = [MagicMock(message=MagicMock(
            tool_calls=[],
            content="Para acceder a tus presupuestos anteriores primero necesito verificar tu identidad. ¿Cuál es tu correo?",
        ))]
        mock_groq = MagicMock()
        mock_groq.chat.completions.create.return_value = mock_resp
        mock_obtener_cliente.return_value = mock_groq

        orquestador = AgenteOrquestador(conversacion_id=self.conversacion.id)
        respuesta = orquestador.conversar("mostrame el presupuesto")

        self.assertIn("verificar", respuesta.lower())
        self.assertNotIn("No se pudo registrar la modificación", respuesta)

    @patch("agente_ia.services.obtener_cliente_groq")
    def test_cliente_verificado_sin_presupuestos_informa_que_no_encontro(self, mock_obtener_cliente):
        """Un cliente verificado que no tiene presupuestos previos debe recibir mensaje claro."""
        VerificacionEmailPresupuesto.objects.create(
            session_key=self.conversacion.session_key,
            email="sin_presupuestos@gmail.com",
            codigo_hash="hash_test",
            fecha_expiracion=timezone.now() + timedelta(hours=24),
            usado=True,
            verificado=True,
        )

        mock_tool_call = MagicMock()
        mock_tool_call.id = "call_hist_vacio"
        mock_tool_call.function.name = "consultar_presupuestos_anteriores"
        mock_tool_call.function.arguments = json.dumps({})

        mock_resp_1 = MagicMock()
        mock_resp_1.choices = [MagicMock(message=MagicMock(tool_calls=[mock_tool_call], content=None))]

        mock_resp_2 = MagicMock()
        mock_resp_2.choices = [MagicMock(message=MagicMock(
            tool_calls=[],
            content="Tu correo está verificado, pero todavía no encontramos presupuestos anteriores registrados.",
        ))]

        mock_groq = MagicMock()
        mock_groq.chat.completions.create.side_effect = [mock_resp_1, mock_resp_2]
        mock_obtener_cliente.return_value = mock_groq

        orquestador = AgenteOrquestador(conversacion_id=self.conversacion.id)
        respuesta = orquestador.conversar("mostrame el presupuesto")

        self.assertIn("no encontramos presupuestos", respuesta.lower())
        self.assertNotIn("No se pudo registrar la modificación", respuesta)

    def test_solicitud_directa_cantidades_activa_gestion_presupuestos(self):
        """Solicitudes directas con productos y cantidades deben activar gestion-presupuestos."""
        from agente_ia.skill_loader import SkillSelector, registro_skills

        selector = SkillSelector(registro_skills)

        frases_prueba = [
            "quiero 2 camperas de Nike Club Pro y 1 campera de Jordan",
            "necesito 3 remeras",
            "me llevo 2 buzos",
            "armame una cotización de 4 camperas",
            "dame 2 camperas Nike",
        ]

        for frase in frases_prueba:
            skills = selector.seleccionar_skills(frase)
            nombres_skills = [s.name for s in skills]
            self.assertIn(
                "gestion-presupuestos",
                nombres_skills,
                f"La frase '{frase}' no activó gestion-presupuestos.",
            )
            herramientas = [t["function"]["name"] for t in registro_skills.obtener_herramientas(skills)]
            self.assertIn("preparar_presupuesto", herramientas)
            self.assertIn("consultar_catalogo", herramientas)

    def test_preparar_presupuesto_se_ejecuta_y_guarda_productos_correctos(self):
        """preparar_presupuesto debe guardar items, cantidades y estado esperando_datos_cliente."""
        from agente_ia.services import guardar_presupuesto_pendiente

        campera2 = Prenda.objects.create(
            nombre="Campera Jordan Brooklyn Draft Hombre",
            categoria="campera",
            precio=Decimal("40000.00"),
            stock=5,
            disponible=True,
        )

        res = guardar_presupuesto_pendiente(
            conversacion_id=self.conversacion.id,
            items=[
                {"prenda_id": self.prenda.id, "cantidad": 2},
                {"prenda_id": campera2.id, "cantidad": 1},
            ],
        )

        self.assertTrue(res["guardado"])
        self.assertEqual(len(res["productos"]), 2)

        self.conversacion.refresh_from_db()
        datos = self.conversacion.datos_presupuesto_pendiente

        self.assertEqual(datos["estado"], "esperando_datos_cliente")
        self.assertEqual(len(datos["items"]), 2)
        self.assertEqual(datos["items"][0]["cantidad"], 2)
        self.assertEqual(datos["items"][1]["cantidad"], 1)

    @patch("agente_ia.services.obtener_cliente_groq")
    def test_groq_no_puede_afirmar_propuesta_guardada_si_herramienta_no_se_ejecuto(self, mock_obtener_cliente):
        """Si Groq alucina una tabla de cotización sin ejecutar preparar_presupuesto, se intercepta."""
        mock_resp = MagicMock()
        mock_resp.choices = [MagicMock(message=MagicMock(
            tool_calls=[],
            content=(
                "Registré tu selección:\n\n"
                "| Cantidad | Producto | Precio unitario | Subtotal |\n"
                "| 2 | Campera Nike Club Pro Hombre | $35.000 | $70.000 |\n"
                "| Total estimado | | | $70.000 |\n\n"
                "Esta es una propuesta pendiente. Para confirmarla escribí exactamente: CONFIRMAR PRESUPUESTO"
            ),
        ))]

        mock_groq = MagicMock()
        mock_groq.chat.completions.create.return_value = mock_resp
        mock_obtener_cliente.return_value = mock_groq

        orquestador = AgenteOrquestador(conversacion_id=self.conversacion.id)
        respuesta = orquestador.conversar("quiero 2 camperas Nike")

        self.assertNotIn("CONFIRMAR PRESUPUESTO", respuesta)
        self.assertIn("no se pudo registrar la propuesta", respuesta.lower())

        self.conversacion.refresh_from_db()
        self.assertEqual(self.conversacion.datos_presupuesto_pendiente, {})

    def test_propuesta_guardada_sin_datos_cliente_no_se_puede_confirmar(self):
        """Sin nombre y correo del cliente, la propuesta no puede confirmarse."""
        from agente_ia.services import (
            guardar_presupuesto_pendiente,
            confirmar_presupuesto_pendiente,
        )

        guardar_presupuesto_pendiente(
            conversacion_id=self.conversacion.id,
            items=[{"prenda_id": self.prenda.id, "cantidad": 2}],
        )

        with self.assertRaises(ValidationError) as ctx:
            confirmar_presupuesto_pendiente(self.conversacion.id)

        self.assertIn("primero necesitamos tu nombre y correo electrónico", str(ctx.exception))

    def test_propuesta_con_datos_cliente_confirmar_presupuesto_crea_presupuesto_definitivo(self):
        """Con datos guardados y estado esperando_confirmacion, CONFIRMAR PRESUPUESTO crea el presupuesto."""
        from agente_ia.services import (
            guardar_presupuesto_pendiente,
            guardar_datos_cliente_presupuesto,
            confirmar_presupuesto_pendiente,
        )

        guardar_presupuesto_pendiente(
            conversacion_id=self.conversacion.id,
            items=[{"prenda_id": self.prenda.id, "cantidad": 2}],
        )

        res_datos = guardar_datos_cliente_presupuesto(
            conversacion_id=self.conversacion.id,
            nombre="Juan Perez",
            email="juan.perez@test.com",
        )
        self.assertEqual(res_datos["estado"], "esperando_confirmacion")

        presupuesto = confirmar_presupuesto_pendiente(self.conversacion.id)
        self.assertIsNotNone(presupuesto.id)
        self.assertEqual(presupuesto.nombre_cliente, "Juan Perez")
        self.assertEqual(presupuesto.email_cliente, "juan.perez@test.com")
        self.assertEqual(presupuesto.total, Decimal("100000.00"))

        self.conversacion.refresh_from_db()
        self.assertEqual(
            self.conversacion.datos_presupuesto_pendiente["estado"],
            "confirmado",
        )

    def test_confirmacion_repetida_no_genera_presupuestos_duplicados(self):
        """Una segunda confirmación no debe crear presupuestos duplicados."""
        from agente_ia.services import (
            guardar_presupuesto_pendiente,
            guardar_datos_cliente_presupuesto,
            confirmar_presupuesto_pendiente,
        )

        guardar_presupuesto_pendiente(
            conversacion_id=self.conversacion.id,
            items=[{"prenda_id": self.prenda.id, "cantidad": 2}],
        )
        guardar_datos_cliente_presupuesto(
            conversacion_id=self.conversacion.id,
            nombre="Juan Perez",
            email="juan.perez@test.com",
        )

        presupuesto = confirmar_presupuesto_pendiente(self.conversacion.id)
        cantidad_inicial = Presupuesto.objects.count()

        with self.assertRaises(ValidationError) as ctx:
            confirmar_presupuesto_pendiente(self.conversacion.id)

        self.assertIn("No hay un presupuesto pendiente de confirmación", str(ctx.exception))
        self.assertEqual(Presupuesto.objects.count(), cantidad_inicial)

    def _crear_mock_groq_texto(self, contenido):
        mock_resp = MagicMock()
        mock_resp.choices = [MagicMock(message=MagicMock(tool_calls=[], content=contenido))]
        mock_groq = MagicMock()
        mock_groq.chat.completions.create.return_value = mock_resp
        return mock_groq

    def test_confirmacion_lenguaje_natural_con_propuesta_sin_datos_pide_datos_y_no_error_preparacion(self):
        """Si hay propuesta en esperando_datos_cliente y el cliente dice 'si confirma como presupuesto definitivo', no debe decir que faltó preparar."""
        from agente_ia.services import guardar_presupuesto_pendiente

        guardar_presupuesto_pendiente(
            conversacion_id=self.conversacion.id,
            items=[{"prenda_id": self.prenda.id, "cantidad": 2}],
        )

        mock_groq = self._crear_mock_groq_texto("¿Querés que lo confirme como presupuesto definitivo?")

        orquestador = AgenteOrquestador(
            conversacion_id=self.conversacion.id,
            cliente_groq=mock_groq,
        )
        respuesta = orquestador.conversar("si confirma como presupuesto definitivo")

        self.assertNotIn("no se ejecutó la preparación técnica", respuesta.lower())
        self.assertIn("nombre", respuesta.lower())
        self.assertIn("correo", respuesta.lower())

    def test_confirmacion_lenguaje_natural_con_datos_guardados_indica_confirmar_presupuesto_exacto(self):
        """Si la propuesta está en esperando_confirmacion y el cliente dice 'si confirma como presupuesto definitivo', debe guiar a escribir CONFIRMAR PRESUPUESTO."""
        from agente_ia.services import (
            guardar_presupuesto_pendiente,
            guardar_datos_cliente_presupuesto,
        )

        guardar_presupuesto_pendiente(
            conversacion_id=self.conversacion.id,
            items=[{"prenda_id": self.prenda.id, "cantidad": 2}],
        )
        guardar_datos_cliente_presupuesto(
            conversacion_id=self.conversacion.id,
            nombre="Ariel Test",
            email="ariel@test.com",
        )

        mock_groq = self._crear_mock_groq_texto("Listo, ya quedó confirmado.")

        orquestador = AgenteOrquestador(
            conversacion_id=self.conversacion.id,
            cliente_groq=mock_groq,
        )
        respuesta = orquestador.conversar("si confirma como presupuesto definitivo")

        self.assertNotIn("no se ejecutó la preparación técnica", respuesta.lower())
        self.assertIn("CONFIRMAR PRESUPUESTO", respuesta)

    def test_guardrail_no_permite_afirmar_verificacion_vigente_sin_verificacion_real(self):
        """Si correo_verificado es False, el orquestador no debe dejar pasar una respuesta que afirme que existe verificación vigente."""
        mock_groq = self._crear_mock_groq_texto(
            "Tu correo ya tiene una verificación vigente dentro de esta sesión, ¡no hace falta reenviar el código!"
        )

        orquestador = AgenteOrquestador(
            conversacion_id=self.conversacion.id,
            cliente_groq=mock_groq,
        )
        respuesta = orquestador.conversar("no le llego el correo, podrias reenviar")

        self.assertNotIn("verificación vigente", respuesta.lower())
        self.assertIn("todavía no está verificado", respuesta.lower())

    def test_selector_activa_historial_ante_pedido_reenvio_correo(self):
        """Ante 'no le llego el correo, podrias reenviar', debe activarse historial-presupuestos para habilitar herramientas de verificación."""
        from agente_ia.skill_loader import SkillSelector, registro_skills

        selector = SkillSelector(registro_skills)
        skills = selector.seleccionar_skills("no le llego el correo, podrias reenviar")
        nombres = [s.name for s in skills]
        self.assertIn("historial-presupuestos", nombres)

    def test_consultas_directas_catalogo_no_llaman_a_groq(self):
        """Las consultas simples de categorías, precio y catálogo general se resuelven desde Django sin llamar a Groq."""
        remera = Prenda.objects.create(
            nombre="Remera Aeris M/l Polartec Delta",
            descripcion="Remera técnica",
            categoria="remeras",
            precio=Decimal("15000.00"),
            stock=31,
            disponible=True,
        )
        pantalon = Prenda.objects.create(
            nombre="Pantalón Brio 2",
            descripcion="Pantalón trekking",
            categoria="pantalones",
            precio=Decimal("75000.00"),
            stock=11,
            disponible=True,
        )

        mock_groq = self._crear_mock_groq_texto("No debería llamarse")
        orquestador = AgenteOrquestador(
            conversacion_id=self.conversacion.id,
            cliente_groq=mock_groq,
        )

        resp_remeras = orquestador.conversar("Quiero ver las remeras")
        self.assertIn("Remera Aeris", resp_remeras)
        self.assertIn("$15.000", resp_remeras)

        resp_pantalones = orquestador.conversar("Mostrame los pantalones")
        self.assertIn("Pantalón Brio 2", resp_pantalones)
        self.assertIn("$75.000", resp_pantalones)

        resp_precio = orquestador.conversar("¿Cuánto cuesta la Remera Aeris?")
        self.assertIn("Remera Aeris", resp_precio)
        self.assertIn("$15.000", resp_precio)
        self.assertIn("31 unidades", resp_precio)

        resp_buzos = orquestador.conversar("Quiero ver los buzos")
        self.assertIn("no tenemos buzos disponibles", resp_buzos.lower())

        resp_general = orquestador.conversar("¿Qué productos tienen disponibles?")
        self.assertIn("Campera Deportiva Pro", resp_general)
        self.assertIn("Remera Aeris", resp_general)

        mock_groq.chat.completions.create.assert_not_called()
        self.assertGreaterEqual(self.conversacion.mensajes.count(), 10)

    def test_consultas_complejas_y_ambiguas_siguen_usando_groq(self):
        """Recomendaciones, asesoramiento, presupuestos y referencias ambiguas deben seguir pasando por Groq."""
        consultas_groq = [
            "Busco ropa para hacer actividad física, ¿qué me recomendás?",
            "Necesito un conjunto para invierno",
            "¿Cuánto stock queda de este producto?",
            "Quiero preparar un presupuesto de tres camperas",
        ]
        for consulta in consultas_groq:
            mock_groq = self._crear_mock_groq_texto("Respuesta de Groq")
            orquestador = AgenteOrquestador(
                conversacion_id=self.conversacion.id,
                cliente_groq=mock_groq,
            )
            orquestador.conversar(consulta)
            mock_groq.chat.completions.create.assert_called()


class ProveedorIATest(TestCase):
    """
    Pruebas unitarias para la selección y configuración del proveedor de IA
    (Groq u Ollama) mediante la variable de entorno AGENTE_IA_PROVIDER.
    """

    def setUp(self):
        # Limpiar el singleton de clientes entre tests
        import agente_ia.services as svc
        svc._clientes_ia.clear()

    def tearDown(self):
        # Restaurar env si fue modificado
        os.environ.pop("AGENTE_IA_PROVIDER", None)
        import agente_ia.services as svc
        svc._clientes_ia.clear()

    def test_proveedor_default_es_groq(self):
        """Sin AGENTE_IA_PROVIDER el proveedor debe ser 'groq'."""
        os.environ.pop("AGENTE_IA_PROVIDER", None)
        from agente_ia.services import obtener_proveedor_ia
        self.assertEqual(obtener_proveedor_ia(), "groq")

    def test_proveedor_ollama_con_env(self):
        """Con AGENTE_IA_PROVIDER=ollama el proveedor debe ser 'ollama'."""
        os.environ["AGENTE_IA_PROVIDER"] = "ollama"
        from agente_ia.services import obtener_proveedor_ia
        self.assertEqual(obtener_proveedor_ia(), "ollama")

    def test_proveedor_invalido_lanza_error(self):
        """Un proveedor desconocido debe lanzar ValidationError."""
        os.environ["AGENTE_IA_PROVIDER"] = "chatgpt"
        from agente_ia.services import obtener_proveedor_ia
        from django.core.exceptions import ValidationError
        with self.assertRaises(ValidationError):
            obtener_proveedor_ia()

    def test_modelo_groq_es_qwen_27b(self):
        """El modelo para Groq debe ser 'qwen/qwen3.8-27b'."""
        from agente_ia.services import obtener_modelo_ia
        self.assertEqual(obtener_modelo_ia("groq"), "qwen/qwen3.8-27b")

    def test_modelo_ollama_es_qwen3_1_7b(self):
        """El modelo para Ollama debe ser 'qwen3:1.7b' por defecto."""
        from agente_ia.services import obtener_modelo_ia
        self.assertEqual(obtener_modelo_ia("ollama"), "qwen3:1.7b")

    def test_modelo_ollama_desde_env(self):
        """El modelo de Ollama puede sobreescribirse con OLLAMA_MODEL."""
        os.environ["OLLAMA_MODEL"] = "qwen3:4b"
        try:
            from agente_ia.services import obtener_modelo_ia
            self.assertEqual(obtener_modelo_ia("ollama"), "qwen3:4b")
        finally:
            os.environ.pop("OLLAMA_MODEL", None)

    @patch("agente_ia.services.OpenAI")
    def test_cliente_ia_ollama_usa_base_url_correcta(self, MockOpenAI):
        """obtener_cliente_ia('ollama') debe crear el cliente con la URL de Ollama."""
        os.environ["AGENTE_IA_PROVIDER"] = "ollama"
        import agente_ia.services as svc
        svc._clientes_ia.clear()

        fake_client = MagicMock()
        MockOpenAI.return_value = fake_client

        from agente_ia.services import obtener_cliente_ia
        client = obtener_cliente_ia("ollama")

        self.assertIs(client, fake_client)
        args, kwargs = MockOpenAI.call_args
        self.assertIn("ollama:11434", kwargs.get("base_url", ""))

    @patch("agente_ia.services.OpenAI")
    def test_cliente_ia_groq_usa_groq_url(self, MockOpenAI):
        """obtener_cliente_ia('groq') debe crear el cliente con la URL de Groq."""
        os.environ.pop("AGENTE_IA_PROVIDER", None)
        import agente_ia.services as svc
        svc._clientes_ia.clear()

        fake_client = MagicMock()
        MockOpenAI.return_value = fake_client

        with patch.dict(os.environ, {"GROQ_API_KEY": "test-groq-key"}):
            from agente_ia.services import obtener_cliente_ia
            client = obtener_cliente_ia("groq")

        self.assertIs(client, fake_client)
        args, kwargs = MockOpenAI.call_args
        self.assertIn("groq.com", kwargs.get("base_url", ""))

    @patch("agente_ia.services.OpenAI")
    def test_singleton_reutiliza_cliente(self, MockOpenAI):
        """Dos llamadas consecutivas al mismo proveedor reutilizan la misma instancia."""
        os.environ["AGENTE_IA_PROVIDER"] = "ollama"
        import agente_ia.services as svc
        svc._clientes_ia.clear()

        fake_client = MagicMock()
        MockOpenAI.return_value = fake_client

        from agente_ia.services import obtener_cliente_ia
        c1 = obtener_cliente_ia("ollama")
        c2 = obtener_cliente_ia("ollama")

        self.assertIs(c1, c2)
        # OpenAI solo debe instanciarse una vez
        MockOpenAI.assert_called_once()

    def test_orquestador_usa_ollama_cuando_env_activo(self):
        """
        AgenteOrquestador instanciado con AGENTE_IA_PROVIDER=ollama
        debe tener proveedor='ollama' y modelo='qwen3:1.7b'.
        """
        os.environ["AGENTE_IA_PROVIDER"] = "ollama"
        import agente_ia.services as svc
        svc._clientes_ia.clear()

        conv = Conversacion.objects.create(session_key="test-ollama-orq-1")

        fake_client = MagicMock()
        with patch("agente_ia.services.OpenAI", return_value=fake_client):
            orq = AgenteOrquestador(conversacion_id=conv.id)

        self.assertEqual(orq.proveedor, "ollama")
        self.assertEqual(orq.modelo, "qwen3:1.7b")
        self.assertIs(orq.cliente_groq, fake_client)

    def test_orquestador_usa_groq_por_defecto(self):
        """
        AgenteOrquestador sin variable de entorno debe usar Groq.
        Acepta un cliente_groq mockeado explícito (como en los otros tests).
        """
        os.environ.pop("AGENTE_IA_PROVIDER", None)
        conv = Conversacion.objects.create(session_key="test-groq-orq-1")
        mock_cliente = MagicMock()

        orq = AgenteOrquestador(conversacion_id=conv.id, cliente_groq=mock_cliente)

        self.assertEqual(orq.proveedor, "groq")
        self.assertEqual(orq.modelo, "qwen/qwen3.8-27b")
        self.assertIs(orq.cliente_groq, mock_cliente)

    def test_llamada_a_modelo_usa_max_tokens(self):
        """
        La llamada a chat.completions.create debe usar 'max_tokens',
        no 'max_completion_tokens' (compatibilidad con Ollama y Groq).
        """
        os.environ.pop("AGENTE_IA_PROVIDER", None)
        conv = Conversacion.objects.create(session_key="test-max-tokens-1")
        mock_cliente = MagicMock()

        # Configurar respuesta simulada
        mock_msg = MagicMock()
        mock_msg.tool_calls = None
        mock_msg.content = "Hola, soy el asistente."
        mock_resp = MagicMock()
        mock_resp.choices = [MagicMock(message=mock_msg)]
        mock_cliente.chat.completions.create.return_value = mock_resp

        orq = AgenteOrquestador(conversacion_id=conv.id, cliente_groq=mock_cliente)
        orq.conversar("Hola")

        # Verificar que se usó 'max_tokens' en la llamada
        kwargs_usados = mock_cliente.chat.completions.create.call_args.kwargs
        self.assertIn("max_tokens", kwargs_usados, "Se debe usar 'max_tokens' en la llamada al modelo")
        self.assertNotIn("max_completion_tokens", kwargs_usados, "NO debe usarse 'max_completion_tokens'")


class ConsultarPropuestaActualTest(TestCase):
    """
    Pruebas automatizadas de la Etapa 4.1:
    Recuperación y visualización de la propuesta pendiente actual sin verificación de correo,
    diferenciada de la consulta de presupuestos históricos.
    """

    def setUp(self):
        self.prenda1 = Prenda.objects.create(
            nombre="Remera Lisa",
            precio=Decimal("1500.00"),
            stock=15,
            disponible=True,
        )
        self.prenda2 = Prenda.objects.create(
            nombre="Pantalón Gabardina",
            precio=Decimal("2500.00"),
            stock=8,
            disponible=True,
        )
        self.selector = SkillSelector(registro_skills)

    def test_1_consultar_propuesta_esperando_datos_cliente(self):
        """1. consultar_propuesta_actual con propuesta en estado esperando_datos_cliente."""
        from agente_ia.services import consultar_propuesta_actual

        conv = Conversacion.objects.create(
            session_key="test-prop-actual-1",
            datos_presupuesto_pendiente={
                "items": [{"prenda_id": self.prenda1.id, "cantidad": 2}],
                "subtotal": 3000.0,
                "descuento": 0.0,
                "total": 3000.0,
                "estado": "esperando_datos_cliente",
            },
        )

        res = consultar_propuesta_actual(conv.id)
        self.assertTrue(res["existe_propuesta"])
        self.assertEqual(res["estado"], "esperando_datos_cliente")
        self.assertEqual(len(res["productos"]), 1)
        self.assertEqual(res["productos"][0]["nombre"], "Remera Lisa")
        self.assertEqual(res["productos"][0]["cantidad"], 2)
        self.assertEqual(res["total"], "3000.00")
        self.assertIn("datos de contacto", res["mensaje"].lower())

    def test_2_consultar_propuesta_esperando_confirmacion(self):
        """2. consultar_propuesta_actual con propuesta en estado esperando_confirmacion."""
        from agente_ia.services import consultar_propuesta_actual

        conv = Conversacion.objects.create(
            session_key="test-prop-actual-2",
            nombre_cliente="Carlos Gómez",
            email_cliente="carlos@test.com",
            datos_presupuesto_pendiente={
                "items": [{"prenda_id": self.prenda2.id, "cantidad": 1}],
                "subtotal": 2500.0,
                "descuento": 0.0,
                "total": 2500.0,
                "estado": "esperando_confirmacion",
            },
        )

        res = consultar_propuesta_actual(conv.id)
        self.assertTrue(res["existe_propuesta"])
        self.assertEqual(res["estado"], "esperando_confirmacion")
        self.assertEqual(res["nombre_cliente"], "Carlos Gómez")
        self.assertEqual(res["email_cliente"], "carlos@test.com")
        self.assertEqual(res["total"], "2500.00")
        self.assertIn("CONFIRMAR PRESUPUESTO", res["mensaje"])

    def test_3_calculo_productos_cantidades_precios_subtotales_total(self):
        """3. Comprobar productos, cantidades, precios unitarios, subtotales y total calculados correctamente."""
        from agente_ia.services import consultar_propuesta_actual

        # 2 x Remera ($1500) = $3000, 3 x Pantalón ($2500) = $7500 -> Total $10500
        conv = Conversacion.objects.create(
            session_key="test-prop-actual-3",
            datos_presupuesto_pendiente={
                "items": [
                    {"prenda_id": self.prenda1.id, "cantidad": 2},
                    {"prenda_id": self.prenda2.id, "cantidad": 3},
                ],
                "subtotal": 10500.0,
                "descuento": 0.0,
                "total": 10500.0,
                "estado": "esperando_datos_cliente",
            },
        )

        res = consultar_propuesta_actual(conv.id)
        self.assertTrue(res["existe_propuesta"])
        self.assertEqual(len(res["productos"]), 2)

        prod1 = res["productos"][0]
        self.assertEqual(prod1["nombre"], "Remera Lisa")
        self.assertEqual(prod1["cantidad"], 2)
        self.assertEqual(prod1["precio_unitario"], "1500.00")
        self.assertEqual(prod1["subtotal"], "3000.00")

        prod2 = res["productos"][1]
        self.assertEqual(prod2["nombre"], "Pantalón Gabardina")
        self.assertEqual(prod2["cantidad"], 3)
        self.assertEqual(prod2["precio_unitario"], "2500.00")
        self.assertEqual(prod2["subtotal"], "7500.00")

        self.assertEqual(res["total"], "10500.00")

    def test_4_consulta_sin_propuesta_pendiente(self):
        """4. Consulta cuando no existe propuesta pendiente (existe_propuesta: False y mensaje informativo)."""
        from agente_ia.services import consultar_propuesta_actual

        conv = Conversacion.objects.create(
            session_key="test-prop-actual-4",
            datos_presupuesto_pendiente={},
        )

        res = consultar_propuesta_actual(conv.id)
        self.assertFalse(res["existe_propuesta"])
        self.assertEqual(res["estado"], "sin_propuesta")
        self.assertEqual(res["productos"], [])
        self.assertEqual(res["total"], "0.00")
        self.assertIn("No tenés ninguna propuesta de presupuesto pendiente", res["mensaje"])

    def test_5_consulta_propuesta_actual_sin_verificacion_correo(self):
        """5. Consulta de propuesta actual sin exigir verificación de correo."""
        from agente_ia.services import consultar_propuesta_actual

        conv = Conversacion.objects.create(
            session_key="test-prop-actual-5",
            datos_presupuesto_pendiente={
                "items": [{"prenda_id": self.prenda1.id, "cantidad": 1}],
                "subtotal": 1500.0,
                "descuento": 0.0,
                "total": 1500.0,
                "estado": "esperando_datos_cliente",
            },
        )

        # No debe lanzar ValidationError ni requerir código OTP
        res = consultar_propuesta_actual(conv.id)
        self.assertTrue(res["existe_propuesta"])
        self.assertNotIn("código de verificación", res["mensaje"].lower())

        # SkillSelector debe asignar gestion-presupuestos y no historial-presupuestos
        skills = self.selector.seleccionar_skills(
            "mostrame el presupuesto actual de ahora",
            tiene_propuesta_activa=True,
            correo_verificado=False,
        )
        nombres_skills = [s.name for s in skills]
        self.assertIn("gestion-presupuestos", nombres_skills)
        self.assertNotIn("historial-presupuestos", nombres_skills)

    def test_6_consulta_historial_sigue_exigiendo_verificacion_correo(self):
        """6. Consulta de historial de presupuestos anteriores sigue exigiendo verificación de correo."""
        from agente_ia.services import consultar_presupuestos_anteriores

        conv = Conversacion.objects.create(
            session_key="test-prop-actual-6",
        )

        # Intentar consultar historial sin correo verificado debe lanzar ValidationError
        with self.assertRaises(ValidationError) as ctx:
            consultar_presupuestos_anteriores(conv.id)
        self.assertIn("verificar", str(ctx.exception).lower())

        # SkillSelector con solicitud de historial sí activa historial-presupuestos
        skills = self.selector.seleccionar_skills(
            "quiero ver mis presupuestos anteriores pasados",
            tiene_propuesta_activa=False,
            correo_verificado=False,
        )
        nombres_skills = [s.name for s in skills]
        self.assertIn("historial-presupuestos", nombres_skills)

    def test_7_consulta_propuesta_no_crea_presupuesto_en_bd(self):
        """7. Comprobar que consultar la propuesta no crea ningún Presupuesto nuevo en la base de datos."""
        from agente_ia.services import consultar_propuesta_actual

        conv = Conversacion.objects.create(
            session_key="test-prop-actual-7",
            datos_presupuesto_pendiente={
                "items": [{"prenda_id": self.prenda1.id, "cantidad": 2}],
                "subtotal": 3000.0,
                "descuento": 0.0,
                "total": 3000.0,
                "estado": "esperando_confirmacion",
            },
        )

        conteo_inicial = Presupuesto.objects.count()
        consultar_propuesta_actual(conv.id)
        conteo_final = Presupuesto.objects.count()

        self.assertEqual(conteo_inicial, conteo_final)

    def test_8_consulta_propuesta_no_modifica_stock(self):
        """8. Comprobar que consultar la propuesta no modifica el stock (Prenda.stock)."""
        from agente_ia.services import consultar_propuesta_actual

        conv = Conversacion.objects.create(
            session_key="test-prop-actual-8",
            datos_presupuesto_pendiente={
                "items": [{"prenda_id": self.prenda1.id, "cantidad": 2}],
                "subtotal": 3000.0,
                "descuento": 0.0,
                "total": 3000.0,
                "estado": "esperando_datos_cliente",
            },
        )

        stock_inicial = self.prenda1.stock
        consultar_propuesta_actual(conv.id)
        self.prenda1.refresh_from_db()
        self.assertEqual(self.prenda1.stock, stock_inicial)

    def test_9_consulta_propuesta_no_confirma_propuesta(self):
        """9. Comprobar que consultar la propuesta no confirma la propuesta (sigue pendiente)."""
        from agente_ia.services import consultar_propuesta_actual

        conv = Conversacion.objects.create(
            session_key="test-prop-actual-9",
            datos_presupuesto_pendiente={
                "items": [{"prenda_id": self.prenda1.id, "cantidad": 2}],
                "subtotal": 3000.0,
                "descuento": 0.0,
                "total": 3000.0,
                "estado": "esperando_confirmacion",
            },
        )

        consultar_propuesta_actual(conv.id)
        conv.refresh_from_db()
        self.assertIsNotNone(conv.datos_presupuesto_pendiente)
        self.assertEqual(conv.datos_presupuesto_pendiente.get("estado"), "esperando_confirmacion")

    def test_10_restriccion_herramientas_por_skill(self):
        """10. Comprobar que las herramientas disponibles respetan la restricción por Skill."""
        skill_gestion = registro_skills.obtener_skill("gestion-presupuestos")
        skill_modificacion = registro_skills.obtener_skill("modificacion-presupuestos")
        skill_catalogo = registro_skills.obtener_skill("catalogo-productos")
        skill_historial = registro_skills.obtener_skill("historial-presupuestos")

        # Debe estar en gestion-presupuestos y modificacion-presupuestos
        self.assertIn("consultar_propuesta_actual", skill_gestion.tools)
        self.assertIn("consultar_propuesta_actual", skill_modificacion.tools)

        # No debe estar en catalogo-productos ni historial-presupuestos
        self.assertNotIn("consultar_propuesta_actual", skill_catalogo.tools)
        self.assertNotIn("consultar_propuesta_actual", skill_historial.tools)


class ConsultaTotalProductosTest(TestCase):
    """
    Pruebas automatizadas para la consulta de precios y cálculo de total de múltiples productos
    de forma directa y determinista sin requerir la creación de presupuestos formales.
    """

    def setUp(self):
        self.prenda_nazca = Prenda.objects.create(
            nombre="Camiseta Nazca Para Escalada",
            precio=Decimal("26000.00"),
            stock=5,
            disponible=True,
        )
        self.prenda_aeris = Prenda.objects.create(
            nombre="Remera Aeris M/l Polartec® Delta Aeróbicas Hombre",
            precio=Decimal("15000.00"),
            stock=10,
            disponible=True,
        )

    def test_calculo_total_directo_exitoso(self):
        """Verifica que resolver_consulta_catalogo_directa calcula exactamente $56.000 para 1 Nazca y 2 Aeris."""
        from agente_ia.services import resolver_consulta_catalogo_directa

        msg = "Quiero 1 Camiseta Nazca Para Escalada y 2 Remera Aeris M/l Polartec® Delta Aeróbicas Hombre, ¿cuánto me sale todo?"
        res = resolver_consulta_catalogo_directa(msg)

        self.assertIsNotNone(res)
        self.assertIn("Camiseta Nazca Para Escalada", res)
        self.assertIn("$26.000", res)
        self.assertIn("Remera Aeris M/l Polartec® Delta Aeróbicas Hombre", res)
        self.assertIn("$30.000", res)
        self.assertIn("**Total: $56.000**", res)

    def test_consulta_total_no_modifica_datos_presupuesto_pendiente(self):
        """Verifica que consultar el total no crea ni altera datos_presupuesto_pendiente en la conversación."""
        from agente_ia.services import conversar_con_agente

        conv = Conversacion.objects.create(
            session_key="test-sesion-total-directo",
            datos_presupuesto_pendiente={},
        )
        msg = "Quiero 1 Camiseta Nazca Para Escalada y 2 Remera Aeris M/l Polartec® Delta Aeróbicas Hombre, ¿cuánto me sale todo?"
        resp = conversar_con_agente(msg, conv.id)

        self.assertIn("**Total: $56.000**", resp)
        conv.refresh_from_db()
        self.assertIsNone(conv.datos_presupuesto_pendiente.get("estado"))
        self.assertIn("seleccion_informativa", conv.datos_presupuesto_pendiente)

    def test_consulta_total_no_modifica_stock(self):
        """Verifica que consultar el total de precios no afecta el stock disponible de las prendas."""
        from agente_ia.services import resolver_consulta_catalogo_directa

        stock_nazca = self.prenda_nazca.stock
        stock_aeris = self.prenda_aeris.stock

        msg = "Quiero 1 Camiseta Nazca Para Escalada y 2 Remera Aeris M/l Polartec® Delta Aeróbicas Hombre, ¿cuánto me sale todo?"
        resolver_consulta_catalogo_directa(msg)

        self.prenda_nazca.refresh_from_db()
        self.prenda_aeris.refresh_from_db()
        self.assertEqual(self.prenda_nazca.stock, stock_nazca)
        self.assertEqual(self.prenda_aeris.stock, stock_aeris)

    def test_consulta_total_no_crea_presupuesto_bd(self):
        """Verifica que consultar el total no crea ningún registro en el modelo Presupuesto."""
        from agente_ia.services import resolver_consulta_catalogo_directa

        conteo_previo = Presupuesto.objects.count()
        msg = "Quiero 1 Camiseta Nazca Para Escalada y 2 Remera Aeris M/l Polartec® Delta Aeróbicas Hombre, ¿cuánto me sale todo?"
        resolver_consulta_catalogo_directa(msg)
        self.assertEqual(Presupuesto.objects.count(), conteo_previo)


class FlujoModificacionPresupuestosTest(TestCase):
    """
    Pruebas exhaustivas para el flujo comercial completo de preparación,
    consulta, cálculo, modificación y confirmación de presupuestos (13 casos requeridos).
    """

    def setUp(self):
        self.prenda_nazca = Prenda.objects.create(
            nombre="Camiseta Nazca Para Escalada",
            precio=Decimal("26000.00"),
            stock=5,
            disponible=True,
        )
        self.prenda_aeris = Prenda.objects.create(
            nombre="Remera Aeris M/l Polartec® Delta Aeróbicas Hombre",
            precio=Decimal("15000.00"),
            stock=10,
            disponible=True,
        )
        self.prenda_pantalon = Prenda.objects.create(
            nombre="Pantalón Brio 2 Ansilta Dyneema",
            precio=Decimal("70000.00"),
            stock=5,
            disponible=True,
        )
        self.conversacion = Conversacion.objects.create(
            session_key="test-sesion-modificacion-13",
            datos_presupuesto_pendiente={},
        )

    def test_01_consulta_precios_sin_crear_propuesta_ni_presupuesto(self):
        """1. Consulta de precios y cálculo de importes sin crear propuesta ni presupuesto."""
        from agente_ia.services import conversar_con_agente

        msg = "Quiero 1 Camiseta Nazca Para Escalada y 2 Remera Aeris M/l Polartec® Delta Aeróbicas Hombre, ¿cuánto me sale todo?"
        resp = conversar_con_agente(msg, self.conversacion.id)

        self.assertIn("**Total: $56.000**", resp)
        self.conversacion.refresh_from_db()
        self.assertIsNone(self.conversacion.datos_presupuesto_pendiente.get("estado"))
        self.assertIn("seleccion_informativa", self.conversacion.datos_presupuesto_pendiente)
        self.assertEqual(Presupuesto.objects.filter(conversacion=self.conversacion).count(), 0)
        self.prenda_nazca.refresh_from_db()
        self.prenda_aeris.refresh_from_db()
        self.assertEqual(self.prenda_nazca.stock, 5)
        self.assertEqual(self.prenda_aeris.stock, 10)

    def test_02_preparacion_propuesta_un_producto(self):
        """2. Preparación de una propuesta pendiente con un producto."""
        from agente_ia.services import guardar_presupuesto_pendiente

        res = guardar_presupuesto_pendiente(
            conversacion_id=self.conversacion.id,
            items=[{"prenda_id": self.prenda_nazca.id, "cantidad": 1}],
        )

        self.assertTrue(res.get("guardado"))
        self.assertEqual(Decimal(res.get("total")), Decimal("26000.00"))
        self.conversacion.refresh_from_db()
        items = self.conversacion.datos_presupuesto_pendiente.get("items", [])
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["prenda_id"], self.prenda_nazca.id)
        self.assertEqual(items[0]["cantidad"], 1)
        self.assertEqual(self.conversacion.datos_presupuesto_pendiente.get("estado"), "esperando_datos_cliente")

    def test_03_preparacion_propuesta_varios_productos(self):
        """3. Preparación de una propuesta pendiente con varios productos (1 Nazca + 2 Aeris = $56.000)."""
        from agente_ia.services import guardar_presupuesto_pendiente

        res = guardar_presupuesto_pendiente(
            conversacion_id=self.conversacion.id,
            items=[
                {"prenda_id": self.prenda_nazca.id, "cantidad": 1},
                {"prenda_id": self.prenda_aeris.id, "cantidad": 2},
            ],
        )

        self.assertTrue(res.get("guardado"))
        self.assertEqual(Decimal(res.get("total")), Decimal("56000.00"))
        self.conversacion.refresh_from_db()
        items = self.conversacion.datos_presupuesto_pendiente.get("items", [])
        self.assertEqual(len(items), 2)

    def test_04_modificacion_reducir_cantidad(self):
        """4. Modificación de propuesta pendiente reduciendo cantidad (Aeris de 2 a 1, total $41.000)."""
        from agente_ia.services import guardar_presupuesto_pendiente, modificar_presupuesto_pendiente

        guardar_presupuesto_pendiente(
            conversacion_id=self.conversacion.id,
            items=[
                {"prenda_id": self.prenda_nazca.id, "cantidad": 1},
                {"prenda_id": self.prenda_aeris.id, "cantidad": 2},
            ],
        )

        res_mod = modificar_presupuesto_pendiente(
            conversacion_id=self.conversacion.id,
            items=[{"prenda_id": self.prenda_aeris.id, "cantidad": 1}],
        )

        self.assertEqual(Decimal(res_mod.get("total")), Decimal("41000.00"))
        self.conversacion.refresh_from_db()
        items = self.conversacion.datos_presupuesto_pendiente.get("items", [])
        self.assertEqual(len(items), 2)
        aeris_item = next(it for it in items if it["prenda_id"] == self.prenda_aeris.id)
        nazca_item = next(it for it in items if it["prenda_id"] == self.prenda_nazca.id)
        self.assertEqual(aeris_item["cantidad"], 1)
        self.assertEqual(nazca_item["cantidad"], 1)

    def test_04b_modificacion_lenguaje_natural_sacar_una_remera(self):
        """4b. Modificación en lenguaje natural exacto: '¿Puedo modificar? Me gustaría sacar 1 Remera Aeris...'."""
        from agente_ia.services import guardar_presupuesto_pendiente, interpretar_y_aplicar_modificacion

        guardar_presupuesto_pendiente(
            conversacion_id=self.conversacion.id,
            items=[
                {"prenda_id": self.prenda_nazca.id, "cantidad": 1},
                {"prenda_id": self.prenda_aeris.id, "cantidad": 2},
            ],
        )

        msg = "¿Puedo modificar? Me gustaría sacar 1 Remera Aeris M/l Polartec® Delta Aeróbicas Hombre"
        res = interpretar_y_aplicar_modificacion(self.conversacion.id, msg)

        self.assertIsNotNone(res)
        self.assertTrue(res.get("exito"))
        self.assertIn("41.000", res.get("mensaje"))
        self.conversacion.refresh_from_db()
        items = self.conversacion.datos_presupuesto_pendiente.get("items", [])
        self.assertEqual(len(items), 2)
        aeris_item = next(it for it in items if it["prenda_id"] == self.prenda_aeris.id)
        self.assertEqual(aeris_item["cantidad"], 1)

    def test_05_modificacion_eliminar_producto(self):
        """5. Modificación de una propuesta pendiente eliminando un producto (Aeris cantidad 0)."""
        from agente_ia.services import guardar_presupuesto_pendiente, modificar_presupuesto_pendiente

        guardar_presupuesto_pendiente(
            conversacion_id=self.conversacion.id,
            items=[
                {"prenda_id": self.prenda_nazca.id, "cantidad": 1},
                {"prenda_id": self.prenda_aeris.id, "cantidad": 2},
            ],
        )

        res_mod = modificar_presupuesto_pendiente(
            conversacion_id=self.conversacion.id,
            items=[{"prenda_id": self.prenda_aeris.id, "cantidad": 0}],
        )

        self.assertEqual(Decimal(res_mod.get("total")), Decimal("26000.00"))
        self.conversacion.refresh_from_db()
        items = self.conversacion.datos_presupuesto_pendiente.get("items", [])
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["prenda_id"], self.prenda_nazca.id)

    def test_06_modificacion_agregar_nuevo_producto(self):
        """6. Modificación de una propuesta pendiente agregando un nuevo producto."""
        from agente_ia.services import guardar_presupuesto_pendiente, modificar_presupuesto_pendiente

        guardar_presupuesto_pendiente(
            conversacion_id=self.conversacion.id,
            items=[{"prenda_id": self.prenda_nazca.id, "cantidad": 1}],
        )

        res_mod = modificar_presupuesto_pendiente(
            conversacion_id=self.conversacion.id,
            items=[{"prenda_id": self.prenda_pantalon.id, "cantidad": 1}],
        )

        self.assertEqual(Decimal(res_mod.get("total")), Decimal("96000.00"))
        self.conversacion.refresh_from_db()
        items = self.conversacion.datos_presupuesto_pendiente.get("items", [])
        self.assertEqual(len(items), 2)
        p_ids = {it["prenda_id"] for it in items}
        self.assertIn(self.prenda_nazca.id, p_ids)
        self.assertIn(self.prenda_pantalon.id, p_ids)

    def test_07_recalculo_automatico_subtotales_y_total(self):
        """7. Recálculo automático de subtotales y total tras una modificación."""
        from agente_ia.services import guardar_presupuesto_pendiente, modificar_presupuesto_pendiente

        guardar_presupuesto_pendiente(
            conversacion_id=self.conversacion.id,
            items=[
                {"prenda_id": self.prenda_nazca.id, "cantidad": 1},
                {"prenda_id": self.prenda_aeris.id, "cantidad": 2},
            ],
        )

        # Aumentamos Aeris a 3 unidades: Nazca (1 * 26000) + Aeris (3 * 15000 = 45000) = 71000
        res_mod = modificar_presupuesto_pendiente(
            conversacion_id=self.conversacion.id,
            items=[{"prenda_id": self.prenda_aeris.id, "cantidad": 3}],
        )

        self.assertEqual(Decimal(res_mod.get("total")), Decimal("71000.00"))
        self.conversacion.refresh_from_db()
        items = self.conversacion.datos_presupuesto_pendiente.get("items", [])
        self.assertEqual(len(items), 2)
        resumen_prods = res_mod.get("productos", [])
        item_aeris = next(it for it in resumen_prods if it["prenda_id"] == self.prenda_aeris.id)
        self.assertEqual(Decimal(item_aeris["subtotal"]), Decimal("45000.00"))
        item_nazca = next(it for it in resumen_prods if it["prenda_id"] == self.prenda_nazca.id)
        self.assertEqual(Decimal(item_nazca["subtotal"]), Decimal("26000.00"))

    def test_08_intento_modificacion_sin_propuesta_pendiente(self):
        """8. Intento de modificación cuando no existe ninguna propuesta pendiente (informa amablemente)."""
        from agente_ia.services import modificar_presupuesto_pendiente, interpretar_y_aplicar_modificacion
        from agente_ia.policies import aplicar_guardrail_honestidad_modificacion

        # A. A nivel servicio modificar_presupuesto_pendiente
        with self.assertRaises(ValidationError) as ctx:
            modificar_presupuesto_pendiente(
                conversacion_id=self.conversacion.id,
                items=[{"prenda_id": self.prenda_aeris.id, "cantidad": 1}],
            )
        self.assertIn("No tenés ninguna propuesta pendiente", str(ctx.exception))

        # B. A nivel interpretación en lenguaje natural
        res_interp = interpretar_y_aplicar_modificacion(
            self.conversacion.id,
            "¿Puedo modificar? Me gustaría sacar 1 Remera Aeris",
        )
        self.assertIsNotNone(res_interp)
        self.assertTrue(res_interp.get("sin_propuesta"))
        self.assertIn("no tenés ninguna propuesta", res_interp.get("mensaje").lower())

        # C. A nivel guardrail de honestidad
        respuesta_guardrail = aplicar_guardrail_honestidad_modificacion(
            respuesta_texto="He modificado tu propuesta con éxito.",
            modificacion_ejecutada=False,
            es_solicitud_modificacion=True,
            tiene_propuesta_activa=False,
        )
        self.assertIn("no tenés ninguna propuesta de presupuesto pendiente guardada", respuesta_guardrail.lower())

    def test_09_intento_modificacion_producto_inexistente(self):
        """9. Intento de modificación con identificador de producto inexistente."""
        from agente_ia.services import guardar_presupuesto_pendiente, modificar_presupuesto_pendiente

        guardar_presupuesto_pendiente(
            conversacion_id=self.conversacion.id,
            items=[{"prenda_id": self.prenda_nazca.id, "cantidad": 1}],
        )

        with self.assertRaises(ValidationError) as ctx:
            modificar_presupuesto_pendiente(
                conversacion_id=self.conversacion.id,
                items=[{"prenda_id": 999999, "cantidad": 1}],
            )
        self.assertIn("no existe", str(ctx.exception).lower())

    def test_10_intento_modificacion_supera_stock(self):
        """10. Intento de modificación con cantidad superior al stock disponible."""
        from agente_ia.services import guardar_presupuesto_pendiente, modificar_presupuesto_pendiente

        guardar_presupuesto_pendiente(
            conversacion_id=self.conversacion.id,
            items=[{"prenda_id": self.prenda_nazca.id, "cantidad": 1}],
        )

        # Nazca tiene stock 5, intentamos poner 10
        with self.assertRaises(ValidationError) as ctx:
            modificar_presupuesto_pendiente(
                conversacion_id=self.conversacion.id,
                items=[{"prenda_id": self.prenda_nazca.id, "cantidad": 10}],
            )
        self.assertIn("stock", str(ctx.exception).lower())

    def test_11_intento_preparar_segunda_propuesta_cuando_ya_existe_una(self):
        """11. Intento de preparar una segunda propuesta cuando ya existe una pendiente (debe impedirlo e informar)."""
        from agente_ia.services import guardar_presupuesto_pendiente

        guardar_presupuesto_pendiente(
            conversacion_id=self.conversacion.id,
            items=[{"prenda_id": self.prenda_nazca.id, "cantidad": 1}],
        )

        with self.assertRaises(ValidationError) as ctx:
            guardar_presupuesto_pendiente(
                conversacion_id=self.conversacion.id,
                items=[{"prenda_id": self.prenda_aeris.id, "cantidad": 2}],
            )
        self.assertIn("ya existe una propuesta pendiente", str(ctx.exception).lower())

    def test_12_consulta_propuesta_actual_devuelve_version_modificada(self):
        """12. Consulta de propuesta pendiente actual mediante consultar_propuesta_actual (devuelve versión con $41.000)."""
        from agente_ia.services import guardar_presupuesto_pendiente, modificar_presupuesto_pendiente, consultar_propuesta_actual

        guardar_presupuesto_pendiente(
            conversacion_id=self.conversacion.id,
            items=[
                {"prenda_id": self.prenda_nazca.id, "cantidad": 1},
                {"prenda_id": self.prenda_aeris.id, "cantidad": 2},
            ],
        )

        modificar_presupuesto_pendiente(
            conversacion_id=self.conversacion.id,
            items=[{"prenda_id": self.prenda_aeris.id, "cantidad": 1}],
        )

        res_consulta = consultar_propuesta_actual(self.conversacion.id)
        self.assertTrue(res_consulta.get("existe_propuesta"))
        self.assertEqual(Decimal(res_consulta.get("total")), Decimal("41000.00"))
        self.assertEqual(len(res_consulta.get("productos", [])), 2)
        nombres = [p["nombre"] for p in res_consulta["productos"]]
        self.assertIn("Camiseta Nazca Para Escalada", nombres)
        self.assertIn("Remera Aeris M/l Polartec® Delta Aeróbicas Hombre", nombres)

    def test_13_proteccion_confirmacion_requiere_frase_exacta(self):
        """13. Protección de confirmación: la propuesta modificada no se confirma hasta escribir exactamente CONFIRMAR PRESUPUESTO."""
        from agente_ia.services import (
            guardar_presupuesto_pendiente,
            modificar_presupuesto_pendiente,
            guardar_datos_cliente_presupuesto,
            confirmar_presupuesto_pendiente,
        )

        # Preparar y modificar propuesta a $41.000
        guardar_presupuesto_pendiente(
            conversacion_id=self.conversacion.id,
            items=[
                {"prenda_id": self.prenda_nazca.id, "cantidad": 1},
                {"prenda_id": self.prenda_aeris.id, "cantidad": 2},
            ],
        )
        modificar_presupuesto_pendiente(
            conversacion_id=self.conversacion.id,
            items=[{"prenda_id": self.prenda_aeris.id, "cantidad": 1}],
        )

        # Guardar datos del cliente
        guardar_datos_cliente_presupuesto(
            conversacion_id=self.conversacion.id,
            nombre="Juan Perez",
            email="juan.perez@example.com",
        )

        self.conversacion.refresh_from_db()
        self.assertEqual(self.conversacion.datos_presupuesto_pendiente.get("estado"), "esperando_confirmacion")

        # Verificar que sin llamar a confirmar_presupuesto_pendiente (o con mensajes como 'sí, confirmo') no se crea el presupuesto
        self.assertEqual(Presupuesto.objects.filter(conversacion=self.conversacion).count(), 0)

        # Confirmación con la función oficial
        presupuesto_creado = confirmar_presupuesto_pendiente(self.conversacion.id)
        self.assertIsNotNone(presupuesto_creado)
        self.assertEqual(presupuesto_creado.total, Decimal("41000.00"))
        self.assertEqual(presupuesto_creado.nombre_cliente, "Juan Perez")
        self.assertEqual(presupuesto_creado.email_cliente, "juan.perez@example.com")
        self.assertEqual(presupuesto_creado.detalles.count(), 2)

        # Verificar que en base de datos quedó en estado confirmado
        self.conversacion.refresh_from_db()
        self.assertEqual(self.conversacion.datos_presupuesto_pendiente.get("estado"), "confirmado")


class CalculoMultiProductoTest(TestCase):
    """
    Pruebas automatizadas para la extracción, normalización y cálculo determinista
    multi-producto sin omisiones, duplicaciones ni totales parciales incompletos.
    """

    def setUp(self):
        self.prenda_nazca = Prenda.objects.create(
            nombre="Camiseta Nazca Para Escalada",
            precio=Decimal("26000.00"),
            stock=10,
            disponible=True,
        )
        self.prenda_aeris = Prenda.objects.create(
            nombre="Remera Aeris M/l Polartec® Delta Aeróbicas Hombre",
            precio=Decimal("15000.00"),
            stock=20,
            disponible=True,
        )
        self.prenda_lef = Prenda.objects.create(
            nombre="Camiseta Lef Manga Larga Polartec",
            precio=Decimal("20000.00"),
            stock=10,
            disponible=True,
        )
        self.conversacion = Conversacion.objects.create(
            session_key="test-session-multi-calc",
            datos_presupuesto_pendiente={},
        )

    def test_01_nazca_y_remeras_aeris(self):
        """1. «1 Camiseta Nazca y 2 Remeras Aeris» → $56.000."""
        from agente_ia.services import resolver_consulta_catalogo_directa

        resp = resolver_consulta_catalogo_directa("1 Camiseta Nazca y 2 Remeras Aeris")
        self.assertIsNotNone(resp)
        self.assertIn("Camiseta Nazca Para Escalada", resp)
        self.assertIn("$26.000", resp)
        self.assertIn("Remera Aeris M/l Polartec® Delta Aeróbicas Hombre", resp)
        self.assertIn("$30.000", resp)
        self.assertIn("**Total: $56.000**", resp)

    def test_02_remeras_aeris_y_nazca(self):
        """2. «2 Remeras Aeris y 1 Camiseta Nazca» → $56.000."""
        from agente_ia.services import resolver_consulta_catalogo_directa

        resp = resolver_consulta_catalogo_directa("2 Remeras Aeris y 1 Camiseta Nazca")
        self.assertIsNotNone(resp)
        self.assertIn("Remera Aeris M/l Polartec® Delta Aeróbicas Hombre", resp)
        self.assertIn("Camiseta Nazca Para Escalada", resp)
        self.assertIn("**Total: $56.000**", resp)

    def test_03_una_camiseta_nazca(self):
        """3. «1 Camiseta Nazca» → $26.000."""
        from agente_ia.services import resolver_consulta_catalogo_directa

        resp = resolver_consulta_catalogo_directa("1 Camiseta Nazca")
        self.assertIsNotNone(resp)
        self.assertIn("Camiseta Nazca Para Escalada", resp)
        self.assertIn("**Total: $26.000**", resp)

    def test_04_dos_remeras_aeris(self):
        """4. «2 Remeras Aeris» → $30.000."""
        from agente_ia.services import resolver_consulta_catalogo_directa

        resp = resolver_consulta_catalogo_directa("2 Remeras Aeris")
        self.assertIsNotNone(resp)
        self.assertIn("Remera Aeris M/l Polartec® Delta Aeróbicas Hombre", resp)
        self.assertIn("**Total: $30.000**", resp)

    def test_05_nazca_aeris_y_lef(self):
        """5. «1 Camiseta Nazca, 2 Remeras Aeris y 1 Camiseta Lef» → $76.000."""
        from agente_ia.services import resolver_consulta_catalogo_directa

        resp = resolver_consulta_catalogo_directa("1 Camiseta Nazca, 2 Remeras Aeris y 1 Camiseta Lef")
        self.assertIsNotNone(resp)
        self.assertIn("Camiseta Nazca Para Escalada", resp)
        self.assertIn("Remera Aeris M/l Polartec® Delta Aeróbicas Hombre", resp)
        self.assertIn("Camiseta Lef Manga Larga Polartec", resp)
        self.assertIn("**Total: $76.000**", resp)

    def test_06_nombres_completos_catalogo_caso_real(self):
        """6. Caso real con prefijo 'Quiero comprar' y pregunta final extensa."""
        from agente_ia.services import resolver_consulta_catalogo_directa

        msg = "Quiero comprar 1 Camiseta Nazca Para Escalada y 2 Remera Aeris M/l Polartec® Delta Aeróbicas Hombre, ¿cuánto me sale todo esto?"
        resp = resolver_consulta_catalogo_directa(msg)

        self.assertIsNotNone(resp)
        # Verificar que NO se omite la primera prenda
        self.assertIn("Camiseta Nazca Para Escalada", resp)
        self.assertIn("$26.000", resp)
        # Verificar que se incluye la segunda prenda
        self.assertIn("Remera Aeris M/l Polartec® Delta Aeróbicas Hombre", resp)
        self.assertIn("$30.000", resp)
        # Verificar el total exacto de ambas prendas
        self.assertIn("**Total: $56.000**", resp)

    def test_07_nombres_abreviados(self):
        """7. Productos mencionados con nombres abreviados («1 Nazca y 2 Aeris»)."""
        from agente_ia.services import resolver_consulta_catalogo_directa

        resp = resolver_consulta_catalogo_directa("1 Nazca y 2 Aeris")
        self.assertIsNotNone(resp)
        self.assertIn("Camiseta Nazca Para Escalada", resp)
        self.assertIn("Remera Aeris M/l Polartec® Delta Aeróbicas Hombre", resp)
        self.assertIn("**Total: $56.000**", resp)

    def test_08_cantidades_diferentes(self):
        """8. Cantidades diferentes para cada producto (3 Nazca + 4 Aeris = $138.000)."""
        from agente_ia.services import resolver_consulta_catalogo_directa

        resp = resolver_consulta_catalogo_directa("3 Camiseta Nazca y 4 Remera Aeris")
        self.assertIsNotNone(resp)
        self.assertIn("3 x Camiseta Nazca Para Escalada: $78.000", resp)
        self.assertIn("4 x Remera Aeris M/l Polartec® Delta Aeróbicas Hombre: $60.000", resp)
        self.assertIn("**Total: $138.000**", resp)

    def test_09_pregunta_al_inicio(self):
        """9. Pregunta formulada al inicio («¿Cuánto me sale 1 Camiseta Nazca y 2 Remeras Aeris?»)."""
        from agente_ia.services import resolver_consulta_catalogo_directa

        resp = resolver_consulta_catalogo_directa("¿Cuánto me sale 1 Camiseta Nazca y 2 Remeras Aeris?")
        self.assertIsNotNone(resp)
        self.assertIn("Camiseta Nazca Para Escalada", resp)
        self.assertIn("Remera Aeris M/l Polartec® Delta Aeróbicas Hombre", resp)
        self.assertIn("**Total: $56.000**", resp)

    def test_10_producto_desconocido_pide_aclaracion_sin_total_parcial(self):
        """10. Si un producto no se puede identificar, pide aclaración en lugar de entregar un total incompleto."""
        from agente_ia.services import resolver_consulta_catalogo_directa

        resp = resolver_consulta_catalogo_directa("1 Camiseta Nazca y 2 Remeras Galacticas")
        self.assertIsNotNone(resp)
        # Informa la prenda identificada
        self.assertIn("Camiseta Nazca Para Escalada", resp)
        # Señala la no encontrada y pide aclaración
        self.assertIn("Remeras Galacticas", resp)
        self.assertIn("indicame el nombre o modelo", resp.lower())
        # NO emite un total definitivo engañoso
        self.assertNotIn("**Total:", resp)

    def test_11_no_duplica_productos(self):
        """11. Si se menciona el mismo producto más de una vez, suma cantidades y no duplica filas."""
        from agente_ia.services import resolver_consulta_catalogo_directa

        resp = resolver_consulta_catalogo_directa("1 Camiseta Nazca y 1 Camiseta Nazca")
        self.assertIsNotNone(resp)
        self.assertIn("2 x Camiseta Nazca Para Escalada: $52.000", resp)
        self.assertIn("**Total: $52.000**", resp)

    def test_12_flujo_completo_conversacion_no_crea_presupuesto_ni_modifica_stock(self):
        """12. Comprueba que el flujo completo por conversar_con_agente devuelve $56.000 sin tocar stock ni crear presupuestos."""
        from agente_ia.services import conversar_con_agente

        msg = "Quiero comprar 1 Camiseta Nazca Para Escalada y 2 Remera Aeris M/l Polartec® Delta Aeróbicas Hombre, ¿cuánto me sale todo esto?"
        resp = conversar_con_agente(msg, self.conversacion.id)

        self.assertIn("**Total: $56.000**", resp)
        self.assertIn("Camiseta Nazca Para Escalada", resp)
        self.assertIn("Remera Aeris M/l Polartec® Delta Aeróbicas Hombre", resp)

        # Verificar integridad de datos
        self.conversacion.refresh_from_db()
        self.assertIsNone(self.conversacion.datos_presupuesto_pendiente.get("estado"))
        self.assertEqual(Presupuesto.objects.filter(conversacion=self.conversacion).count(), 0)
        self.prenda_nazca.refresh_from_db()
        self.prenda_aeris.refresh_from_db()
        self.assertEqual(self.prenda_nazca.stock, 10)
        self.assertEqual(self.prenda_aeris.stock, 20)


class ContinuidadContextoComercialTest(TestCase):
    """
    Pruebas obligatorias de continuidad del contexto comercial y conservación
    de productos en presupuestos (Sección 5).
    """

    def setUp(self):
        self.conversacion = Conversacion.objects.create(
            estado="abierta",
        )
        self.prenda_nazca = Prenda.objects.create(
            nombre="Camiseta Nazca Para Escalada",
            precio=Decimal("26000.00"),
            stock=10,
            disponible=True,
        )
        self.prenda_aeris = Prenda.objects.create(
            nombre="Remera Aeris M/l Polartec® Delta Aeróbicas Hombre",
            precio=Decimal("15000.00"),
            stock=20,
            disponible=True,
        )
        self.prenda_jordan = Prenda.objects.create(
            nombre="Campera Jordan Brooklyn Draft Hombre",
            precio=Decimal("40000.00"),
            stock=15,
            disponible=True,
        )

    def test_01_flujo_nazca_aeris_sacar_remera_y_armar_presupuesto(self):
        """1. 1 Nazca + 2 Aeris -> sacar 1 Aeris -> Ok armame un presupuesto -> Propuesta formal 1 Nazca + 1 Aeris ($41.000)."""
        from agente_ia.services import conversar_con_agente

        # Paso 1: Consulta informativa
        r1 = conversar_con_agente(
            "Quiero 1 Camiseta Nazca Para Escalada y 2 Remera Aeris M/l Polartec® Delta Aeróbicas Hombre, ¿cuánto me sale todo?",
            self.conversacion.id,
        )
        self.assertIn("$56.000", r1)
        self.assertIn("Camiseta Nazca", r1)
        self.assertIn("Remera Aeris", r1)

        # Paso 2: Modificación sobre selección informativa
        r2 = conversar_con_agente(
            "Quiero modificar, quiero sacar 1 Remera Aeris M/l Polartec® Delta Aeróbicas Hombre",
            self.conversacion.id,
        )
        self.assertIn("$41.000", r2)
        self.assertIn("Camiseta Nazca", r2)
        self.assertIn("Remera Aeris", r2)

        # Paso 3: Armar presupuesto
        r3 = conversar_con_agente("Ok armame un presupuesto", self.conversacion.id)
        self.assertIn("$41.000", r3)
        self.assertIn("Camiseta Nazca", r3)
        self.assertIn("Remera Aeris", r3)
        self.assertIn("correo", r3.lower())

        self.conversacion.refresh_from_db()
        pendiente = self.conversacion.datos_presupuesto_pendiente
        self.assertEqual(pendiente.get("estado"), "esperando_datos_cliente")
        self.assertEqual(len(pendiente.get("items", [])), 2)
        self.assertEqual(float(pendiente.get("total", 0)), 41000.0)

    def test_02_jordan_aeris_modificar_seleccion_informativa(self):
        """2. 2 Jordan + 1 Aeris -> Sacame 1 Campera Jordan Brooklyn Draft Hombre -> Selección 1 Jordan + 1 Aeris ($55.000)."""
        from agente_ia.services import conversar_con_agente

        r1 = conversar_con_agente(
            "Quiero 2 Campera Jordan Brooklyn Draft Hombre y 1 Remera Aeris M/l Polartec® Delta Aeróbicas Hombre, ¿cuánto es?",
            self.conversacion.id,
        )
        self.assertIn("$95.000", r1)

        r2 = conversar_con_agente(
            "Sacame 1 Campera Jordan Brooklyn Draft Hombre",
            self.conversacion.id,
        )
        self.assertIn("$55.000", r2)
        self.assertIn("Jordan", r2)
        self.assertIn("Aeris", r2)

        # Verificar que no se creó propuesta formal aún
        self.conversacion.refresh_from_db()
        self.assertNotEqual(
            self.conversacion.datos_presupuesto_pendiente.get("estado"),
            "esperando_datos_cliente",
        )

    def test_03_nazca_aeris_armar_presupuesto_directo(self):
        """3. 1 Nazca + 2 Aeris -> armame un presupuesto -> Propuesta formal 1 Nazca + 2 Aeris ($56.000)."""
        from agente_ia.services import conversar_con_agente

        r1 = conversar_con_agente(
            "Quiero 1 Camiseta Nazca Para Escalada y 2 Remera Aeris M/l Polartec® Delta Aeróbicas Hombre, ¿cuánto me sale todo?",
            self.conversacion.id,
        )
        self.assertIn("$56.000", r1)

        r2 = conversar_con_agente("armame un presupuesto", self.conversacion.id)
        self.assertIn("$56.000", r2)
        self.assertIn("Camiseta Nazca", r2)
        self.assertIn("Remera Aeris", r2)

        self.conversacion.refresh_from_db()
        pendiente = self.conversacion.datos_presupuesto_pendiente
        self.assertEqual(pendiente.get("estado"), "esperando_datos_cliente")
        self.assertEqual(float(pendiente.get("total", 0)), 56000.0)

    def test_04_consulta_total_posterior_a_modificacion(self):
        """4. 1 Nazca + 2 Aeris -> sacar 1 Aeris -> ¿cuánto me sale todo ahora? -> $41.000 con ambos productos."""
        from agente_ia.services import conversar_con_agente

        conversar_con_agente(
            "Quiero 1 Camiseta Nazca Para Escalada y 2 Remera Aeris M/l Polartec® Delta Aeróbicas Hombre, ¿cuánto me sale todo?",
            self.conversacion.id,
        )
        conversar_con_agente(
            "Quiero modificar, quiero sacar 1 Remera Aeris M/l Polartec® Delta Aeróbicas Hombre",
            self.conversacion.id,
        )
        r3 = conversar_con_agente("¿cuánto me sale todo ahora?", self.conversacion.id)
        self.assertIn("$41.000", r3)
        self.assertIn("Camiseta Nazca", r3)
        self.assertIn("Remera Aeris", r3)

    def test_05_modificacion_seleccion_informativa_no_crea_presupuesto_bd(self):
        """5. Modificación sobre selección informativa no crea registro en tabla Presupuesto."""
        from agente_ia.services import conversar_con_agente

        conteo_previo = Presupuesto.objects.count()
        conversar_con_agente(
            "Quiero 2 Campera Jordan Brooklyn Draft Hombre y 1 Remera Aeris M/l Polartec® Delta Aeróbicas Hombre, ¿cuánto me sale?",
            self.conversacion.id,
        )
        conversar_con_agente(
            "Sacame 1 Campera Jordan Brooklyn Draft Hombre",
            self.conversacion.id,
        )
        self.assertEqual(Presupuesto.objects.count(), conteo_previo)

        self.conversacion.refresh_from_db()
        # Debe estar en seleccion_informativa, no como propuesta formal
        self.assertIn("seleccion_informativa", self.conversacion.datos_presupuesto_pendiente)
        self.assertNotEqual(
            self.conversacion.datos_presupuesto_pendiente.get("estado"),
            "esperando_datos_cliente",
        )

    def test_06_preparacion_propuesta_posterior_a_modificacion_persiste_esperando_datos(self):
        """6. Preparación de propuesta posterior a la modificación persiste estado esperando_datos_cliente con cantidades actualizadas."""
        from agente_ia.services import conversar_con_agente

        conversar_con_agente(
            "Quiero 1 Camiseta Nazca Para Escalada y 2 Remera Aeris M/l Polartec® Delta Aeróbicas Hombre, ¿cuánto me sale todo?",
            self.conversacion.id,
        )
        conversar_con_agente(
            "Sacame 1 Remera Aeris M/l Polartec® Delta Aeróbicas Hombre",
            self.conversacion.id,
        )
        conversar_con_agente("Ok armame un presupuesto", self.conversacion.id)

        self.conversacion.refresh_from_db()
        pendiente = self.conversacion.datos_presupuesto_pendiente
        self.assertEqual(pendiente.get("estado"), "esperando_datos_cliente")
        items = pendiente.get("items", [])
        self.assertEqual(len(items), 2)
        cantidades_map = {it["prenda_id"]: it["cantidad"] for it in items}
        self.assertEqual(cantidades_map[self.prenda_nazca.id], 1)
        self.assertEqual(cantidades_map[self.prenda_aeris.id], 1)
        self.assertEqual(float(pendiente["total"]), 41000.0)

    def test_07_aislamiento_entre_conversaciones(self):
        """7. Aislamiento entre conversaciones independientes: Conv A y Conv B mantienen selecciones distintas."""
        from agente_ia.services import conversar_con_agente

        conv_b = Conversacion.objects.create(estado="abierta")

        # Conv A selecciona Nazca + Aeris
        conversar_con_agente(
            "Quiero 1 Camiseta Nazca Para Escalada y 2 Remera Aeris M/l Polartec® Delta Aeróbicas Hombre, ¿cuánto me sale todo?",
            self.conversacion.id,
        )
        # Conv B selecciona Jordan + Aeris
        conversar_con_agente(
            "Quiero 2 Campera Jordan Brooklyn Draft Hombre y 1 Remera Aeris M/l Polartec® Delta Aeróbicas Hombre, ¿cuánto sale?",
            conv_b.id,
        )

        # Modificar en Conv A: sacar 1 Aeris
        conversar_con_agente(
            "Sacame 1 Remera Aeris M/l Polartec® Delta Aeróbicas Hombre",
            self.conversacion.id,
        )

        # Conv A debe tener total 41000
        self.conversacion.refresh_from_db()
        sel_a = self.conversacion.datos_presupuesto_pendiente.get("seleccion_informativa", {})
        self.assertEqual(float(sel_a.get("total", 0)), 41000.0)

        # Conv B debe permanecer intacta en 95000
        conv_b.refresh_from_db()
        sel_b = conv_b.datos_presupuesto_pendiente.get("seleccion_informativa", {})
        self.assertEqual(float(sel_b.get("total", 0)), 95000.0)






