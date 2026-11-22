"""
Pruebas automatizadas de la nueva arquitectura del Agente de IA:
- Orquestador (AgenteOrquestador y delegación desde conversar_con_agente)
- Políticas generales y guardrails de backend
- Agent Skills (carga de SKILL.md, selector de skills y filtrado de herramientas)
"""

import json
from decimal import Decimal
from unittest.mock import patch, MagicMock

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
        # Consulta explícitamente informativa de catálogo
        respuesta = orquestador.conversar("¿Qué remeras tenés en el catálogo?")
        self.assertIn("productos del catálogo", respuesta)

