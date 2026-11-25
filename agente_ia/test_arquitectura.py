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





