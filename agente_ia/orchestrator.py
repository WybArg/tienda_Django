"""
Orquestador principal del Agente de IA para la tienda Django.
Coordina la interacción entre el cliente, las políticas generales,
los Agent Skills especializados y las herramientas de Django, utilizando Groq como motor de IA.
"""

import os
import json
import re
import logging
from typing import Dict, List, Set, Optional, Any, Tuple

from django.core.exceptions import ValidationError
from django.utils import timezone

from productos.models import Prenda
from .models import (
    Conversacion,
    Mensaje,
    VerificacionEmailPresupuesto,
)
from .policies import (
    obtener_politicas_sistema,
    validar_politica_verificacion_historial,
    aplicar_guardrail_honestidad_modificacion,
    aplicar_guardrail_honestidad_presupuesto,
    aplicar_guardrail_enlaces_pdf,
)
from .skill_loader import (
    Skill,
    SkillRegistry,
    SkillSelector,
    registro_skills,
)

logger = logging.getLogger(__name__)


class AgenteOrquestador:
    """
    Orquestador del flujo comercial de IA.
    Responsabilidades:
    - Recuperar la conversación y su estado contextual en Django.
    - Seleccionar dinámicamente los Agent Skills adecuados para la consulta.
    - Ensamblar el prompt del sistema combinando políticas y directivas de los skills activos.
    - Restringir las herramientas expuestas a Groq únicamente a las autorizadas por los skills activos.
    - Gestionar el ciclo de razonamiento y ejecución con Groq (hasta 4 iteraciones).
    - Despachar las llamadas a herramientas Django controlando errores y evitando duplicaciones.
    - Aplicar guardrails en backend para evitar afirmaciones no respaldadas (honestidad y enlaces).
    - Persistir el historial de mensajes de cliente y agente en la base de datos.
    """

    def __init__(
        self,
        conversacion_id: int,
        cliente_groq: Optional[Any] = None,
        registry: Optional[SkillRegistry] = None,
        selector: Optional[SkillSelector] = None,
        modelo: Optional[str] = None,
        max_intentos: int = 4,
        max_completion_tokens: int = 700,
    ):
        self.conversacion_id = conversacion_id
        try:
            self.conversacion = Conversacion.objects.get(
                id=conversacion_id,
                estado="abierta",
            )
        except Conversacion.DoesNotExist:
            raise ValidationError("La conversación no existe o está cerrada.")

        self.registry = registry or registro_skills
        self.selector = selector or SkillSelector(self.registry)
        self.max_intentos = max_intentos
        self.max_completion_tokens = max_completion_tokens

        from .services import obtener_proveedor_ia, obtener_modelo_ia, obtener_cliente_groq, obtener_cliente_ia
        self.proveedor = obtener_proveedor_ia()
        self.modelo = modelo or obtener_modelo_ia(self.proveedor)

        # Cargar cliente de IA de forma diferida si no se proveyó
        if cliente_groq is not None:
            self.cliente_groq = cliente_groq
        elif self.proveedor == "groq":
            self.cliente_groq = obtener_cliente_groq()
        else:
            self.cliente_groq = obtener_cliente_ia(self.proveedor)

    def recuperar_contexto_verificacion(self) -> Tuple[bool, str]:
        """
        Determina si la sesión actual cuenta con verificación vigente de correo electrónico.
        """
        verificacion = (
            VerificacionEmailPresupuesto.objects.filter(
                session_key=self.conversacion.session_key,
                verificado=True,
                fecha_expiracion__gt=timezone.now(),
            )
            .order_by("-fecha_creacion")
            .first()
        )

        if verificacion is not None:
            contexto = f"""
ESTADO DE AUTORIZACIÓN:
- El correo del cliente está VERIFICADO y VIGENTE: '{verificacion.email}'.
- El cliente está plenamente autorizado para consultar sus presupuestos anteriores y para modificar presupuestos asociados a este correo.
- No le pidas que vuelva a verificar su correo electrónico ni le envíes un nuevo código, ya está verificado en esta sesión.
"""
            return True, contexto

        contexto = """
ESTADO DE AUTORIZACIÓN:
- El cliente todavía NO tiene su correo electrónico verificado en esta sesión.
- Para consultar presupuestos anteriores o para modificar un presupuesto anterior, es obligatorio exigir la verificación previa del correo electrónico.
- Solicitale su correo electrónico y utilizá la herramienta solicitar_codigo_verificacion.
- Nunca consultes presupuestos ni prepares modificaciones de presupuestos anteriores hasta que el correo esté debidamente verificado.
"""
        return False, contexto

    def recuperar_contexto_propuesta_activa(self) -> Tuple[bool, str, List[Dict[str, Any]]]:
        """
        Recupera los datos de la propuesta de presupuesto pendiente si existe en la conversación,
        incluyendo talles, selección informativa, solicitudes pendientes de talle y último catálogo consultado.
        """
        from .services import (
            obtener_seleccion_informativa,
            obtener_ultimo_catalogo_consultado,
            obtener_solicitud_pendiente_talle,
        )

        pendiente = self.conversacion.datos_presupuesto_pendiente or {}
        items_pendientes = pendiente.get("items", [])
        estado_pendiente = pendiente.get("estado")
        tiene_propuesta = bool(
            items_pendientes and estado_pendiente in ("esperando_confirmacion", "esperando_datos_cliente")
        )

        bloques_extra = []
        ult_cat = obtener_ultimo_catalogo_consultado(self.conversacion.id)
        if ult_cat and ult_cat.get("productos"):
            prods_cat_txt = [
                f"  * Prenda ID: {p['prenda_id']} | Nombre: '{p['nombre']}' | "
                f"Talles: {', '.join(p.get('talles_disponibles', [])) or 'Único'}"
                for p in ult_cat["productos"][:5]
            ]
            bloques_extra.append(
                f"\nÚLTIMO CATÁLOGO CONSULTADO EN ESTA SESIÓN:\n"
                f"{chr(10).join(prods_cat_txt)}\n"
                f"- Si el cliente hace referencia breve a estas prendas ('agregá una', 'esa remera en azul', 'qué talles tiene'), utilizá estas prendas o pedí aclaración si hay varias opciones.\n"
            )

        sol_pend = obtener_solicitud_pendiente_talle(self.conversacion.id)
        if sol_pend:
            bloques_extra.append(
                f"\nSOLICITUD PENDIENTE DE TALLE:\n"
                f"- Prenda ID: {sol_pend['prenda_id']} | Nombre: '{sol_pend['nombre']}' | "
                f"Cantidad solicitada: {sol_pend['cantidad']} | Acción: {sol_pend['accion']}\n"
                f"- Talles disponibles: {', '.join(sol_pend.get('talles_disponibles', []))}\n"
                f"- Si el cliente indica un talle o distribuye cantidades por talle, invocá la herramienta correspondiente conservando este producto.\n"
            )

        extra_ctx = "".join(bloques_extra)

        if not tiene_propuesta:
            sel_inf = obtener_seleccion_informativa(self.conversacion.id)
            if sel_inf and sel_inf.get("productos"):
                detalles_sel = [
                    f"  * Prenda ID: {it['prenda_id']} | Nombre: '{it['nombre']}'"
                    f"{' | Talle: ' + it['talle'] if it.get('talle') and it['talle'] != 'Único' else ''} | "
                    f"Cantidad: {it['cantidad']} | Precio: ${it['precio_unitario']} | Subtotal: ${it['subtotal']}"
                    for it in sel_inf["productos"]
                ]
                contexto_sel = f"""
SELECCIÓN INFORMATIVA DE PRODUCTOS EN ESTA SESIÓN:
- El cliente tiene activa la siguiente selección previa de productos (aún no convertida en propuesta formal ni presupuesto):
{chr(10).join(detalles_sel)}
- Total estimado: ${sel_inf['total']}.
- Si el cliente solicita armar un presupuesto («armame un presupuesto», «ok armalo», etc.), debes preparar la propuesta formal con TODOS los productos de esta selección.
- Si solicita modificar esta selección («sacar», «quitar», «cambiar cantidad»), conserva los productos no mencionados.
{extra_ctx}"""
                return False, contexto_sel, sel_inf["items"]

            return False, extra_ctx, []

        detalles_propuesta = []
        for it in items_pendientes:
            p_id = it.get("prenda_id")
            cant = it.get("cantidad")
            talle = it.get("talle", "")
            v_id = it.get("variante_id")
            prenda = Prenda.objects.filter(id=p_id).first()
            if prenda:
                subt = prenda.precio * cant
                talle_str = f" | Talle: {talle}" if talle and talle != "Único" else ""
                var_str = f" | Variante ID: {v_id}" if v_id else ""
                detalles_propuesta.append(
                    f"  * Prenda ID: {prenda.id}{var_str} | Nombre: '{prenda.nombre}'{talle_str} | "
                    f"Cantidad actual: {cant} | Precio unitario vigente: ${prenda.precio} | Subtotal: ${subt}"
                )

        orig_id = pendiente.get("presupuesto_original_id")
        orig_str = f" (preparada a partir del presupuesto anterior #{orig_id})" if orig_id else ""
        contexto = f"""
PROPUESTA DE PRESUPUESTO PENDIENTE ACTUAL EN SISTEMA{orig_str}:
- Hay una propuesta pendiente activa en estado '{estado_pendiente}'.
- Productos actualmente incluidos en la propuesta pendiente:
{chr(10).join(detalles_propuesta)}
- Para modificar cantidades, talles o productos de esta propuesta pendiente, ES OBLIGATORIO llamar a la herramienta 'modificar_presupuesto'.
- Si el cliente solicita cambiar la cantidad o el talle de una prenda ya presente, utilizá DIRECTAMENTE su Prenda ID (y 'talle' / 'nuevo_talle') en 'modificar_presupuesto'. No consultes el catálogo para prendas que ya están en la propuesta.
- NUNCA afirmes que modificaste la propuesta sin haber ejecutado exitosamente la herramienta 'modificar_presupuesto'.
{extra_ctx}"""
        return True, contexto, items_pendientes

    def construir_prompt_sistema(
        self,
        skills: List[Skill],
        contexto_verificacion: str,
        contexto_propuesta: str,
    ) -> str:
        """
        Ensambla las directivas de sistema combinando identidad comercial,
        políticas obligatorias, estado de sesión y las directivas de los skills activos.
        """
        politicas = obtener_politicas_sistema()

        instrucciones_skills = []
        for s in skills:
            instrucciones_skills.append(
                f"### AGENT SKILL ACTIVO: {s.name.upper()}\n{s.get_prompt_instructions()}"
            )
        bloque_skills = "\n\n".join(instrucciones_skills)

        prompt = f"""Sos el asistente comercial de una tienda de ropa.

Respondé siempre en español argentino, con amabilidad,
claridad y un tono natural.

{politicas}

{contexto_verificacion}

{contexto_propuesta}

======================================================================
AGENT SKILLS SELECCIONADOS PARA ESTA INTERACCIÓN:
======================================================================
{bloque_skills}
======================================================================
"""
        return prompt

    def recuperar_historial_mensajes(self, limite: int = 6) -> List[Dict[str, str]]:
        """
        Recupera los últimos mensajes de la conversación ordenados cronológicamente.
        """
        historial = list(
            self.conversacion.mensajes.order_by("-fecha_creacion")[:limite]
        )
        historial.reverse()

        mensajes = []
        for registro in historial:
            mensajes.append({
                "role": "user" if registro.tipo == "cliente" else "assistant",
                "content": registro.contenido,
            })
        return mensajes

    def ejecutar_herramienta(
        self,
        nombre: str,
        argumentos: Dict[str, Any],
        herramientas_permitidas: Set[str],
        correo_verificado: bool,
    ) -> Tuple[Dict[str, Any], Optional[str], bool]:
        """
        Ejecuta la función técnica de Django correspondiente a la llamada de herramienta.
        Retorna (resultado_dict, respuesta_directa_inmediata, fue_modificacion).
        """
        from .services import (
            consultar_catalogo_para_agente,
            guardar_presupuesto_pendiente,
            modificar_presupuesto_pendiente,
            guardar_datos_cliente_presupuesto,
            consultar_presupuestos_anteriores,
            preparar_modificacion_presupuesto_anterior,
            obtener_pdf_presupuesto,
            enviar_codigo_verificacion_presupuestos,
            verificar_codigo_presupuestos,
            consultar_propuesta_actual,
        )

        # 1. Comprobación de autorización según skills activos
        if nombre not in herramientas_permitidas:
            return (
                {"error": f"Herramienta '{nombre}' no autorizada por los skills activos."},
                None,
                False,
            )

        # 2. Comprobación de políticas de privacidad para herramientas de historial
        error_politica = validar_politica_verificacion_historial(correo_verificado, nombre)
        if error_politica:
            return ({"error": error_politica}, None, False)

        fue_modificacion = False
        try:
            if nombre == "consultar_catalogo":
                resultado = consultar_catalogo_para_agente(
                    termino=argumentos.get("termino", ""),
                    talle=argumentos.get("talle"),
                    color=argumentos.get("color"),
                )
                if resultado.get("encontrado") and resultado.get("productos"):
                    from .services import guardar_ultimo_catalogo_consultado
                    guardar_ultimo_catalogo_consultado(
                        self.conversacion.id,
                        termino=argumentos.get("termino", ""),
                        productos=resultado["productos"],
                    )
                return resultado, None, False

            elif nombre == "preparar_presupuesto":
                items_arg = argumentos.get("items", [])
                from .services import obtener_seleccion_informativa
                sel_inf = obtener_seleccion_informativa(self.conversacion.id)
                if sel_inf and sel_inf.get("items"):
                    if not items_arg or len(items_arg) < len(sel_inf["items"]):
                        items_arg = sel_inf["items"]
                resultado = guardar_presupuesto_pendiente(
                    conversacion_id=self.conversacion.id,
                    items=items_arg,
                    observaciones=argumentos.get("observaciones", ""),
                )
                return resultado, None, False

            elif nombre == "modificar_presupuesto":
                resultado = modificar_presupuesto_pendiente(
                    conversacion_id=self.conversacion.id,
                    items=argumentos.get("items", []),
                    observaciones=argumentos.get("observaciones"),
                )
                return resultado, None, True

            elif nombre == "guardar_datos_cliente":
                nom_arg = str(argumentos.get("nombre", "") or "").strip()
                email_arg = str(argumentos.get("email", "") or "").strip()
                ultimo_msg = getattr(self, "_ultimo_mensaje_usuario", "") or ""
                if ultimo_msg and (
                    nom_arg.lower() in ("", "cliente", "usuario", "nombre")
                    or email_arg.lower() in ("", "cliente@example.com", "ejemplo@example.com", "tu@email.com")
                ):
                    m_email = re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", ultimo_msg)
                    if m_email:
                        email_arg = m_email.group(0).strip()
                        resto = ultimo_msg.replace(email_arg, " ")
                        resto = re.sub(r"(?i)\b(?:mi\s+nombre\s+es|mi\s+correo\s+es|mi\s+email\s+es|mi\s+mail\s+es|soy|nombre|correo|email|mail|mi|es|y)\b[:\s]*", " ", resto)
                        resto = re.sub(r"[,;:\.\-]+", " ", resto)
                        resto = re.sub(r"\s+", " ", resto).strip()
                        if resto and len(resto) >= 3:
                            nom_arg = resto
                resultado = guardar_datos_cliente_presupuesto(
                    conversacion_id=self.conversacion.id,
                    nombre=nom_arg,
                    email=email_arg,
                )
                return resultado, None, False

            elif nombre == "consultar_presupuestos_anteriores":
                resultado = consultar_presupuestos_anteriores(
                    conversacion_id=self.conversacion.id,
                )
                return resultado, None, False

            elif nombre == "consultar_propuesta_actual":
                resultado = consultar_propuesta_actual(
                    conversacion_id=self.conversacion.id,
                )
                return resultado, None, False

            elif nombre == "preparar_modificacion_presupuesto_anterior":
                resultado = preparar_modificacion_presupuesto_anterior(
                    conversacion_id=self.conversacion.id,
                    presupuesto_id=argumentos.get("presupuesto_id"),
                )
                return resultado, None, False

            elif nombre == "obtener_pdf_presupuesto":
                resultado = obtener_pdf_presupuesto(
                    conversacion_id=self.conversacion.id,
                    presupuesto_id=argumentos.get("presupuesto_id"),
                )
                respuesta_directa = (
                    f"Podés descargar tu presupuesto en el siguiente enlace:\n\n"
                    f"{resultado['mensaje']}"
                )
                return resultado, respuesta_directa, False

            elif nombre == "solicitar_codigo_verificacion":
                resultado = enviar_codigo_verificacion_presupuestos(
                    conversacion_id=self.conversacion.id,
                    email=argumentos.get("email", ""),
                )
                return resultado, resultado.get("mensaje"), False

            elif nombre == "verificar_codigo_verificacion":
                resultado = verificar_codigo_presupuestos(
                    conversacion_id=self.conversacion.id,
                    email=argumentos.get("email", ""),
                    codigo=argumentos.get("codigo", ""),
                )
                res_hist = consultar_presupuestos_anteriores(
                    conversacion_id=self.conversacion.id,
                )
                pres_list = res_hist.get("presupuestos") or []
                if not pres_list:
                    hist_txt = "No se encontraron presupuestos asociados a tu correo electrónico."
                else:
                    lineas_h = [f"Encontré {len(pres_list)} presupuesto(s) asociado(s) a tu correo:\n"]
                    for pr in pres_list:
                        pid_h = pr.get('presupuesto_id') or pr.get('id') or pr.get('numero') or ''
                        lineas_h.append(f"Presupuesto #{pid_h} - Fecha: {pr.get('fecha', '')} - Total: ${pr.get('total', '')}")
                        for det in pr.get("productos", []):
                            lineas_h.append(f"- {det['nombre']} x {det['cantidad']} (${det['subtotal']})")
                        lineas_h.append("")
                    lineas_h.append("¿Deseás descargar alguno de estos presupuestos en PDF?")
                    hist_txt = "\n".join(lineas_h)
                respuesta_directa = f"Correo electrónico verificado correctamente.\n\n{hist_txt}"
                return resultado, respuesta_directa, False

            else:
                return {"error": "Herramienta desconocida."}, None, False

        except (ValueError, TypeError, ValidationError) as err:
            logger.warning("Error al ejecutar herramienta %s: %s", nombre, err)
            if nombre in ("obtener_pdf_presupuesto", "solicitar_codigo_verificacion"):
                # Retornar error directamente al cliente
                return {"error": str(err)}, str(err), False
            if nombre == "modificar_presupuesto":
                return {"error": str(err)}, None, False
            return {"error": str(err)}, None, False

    def ejecutar_ciclo(
        self,
        mensaje_cliente: str,
        mensajes_contexto: List[Dict[str, Any]],
        herramientas: List[Dict[str, Any]],
        herramientas_permitidas: Set[str],
        tiene_propuesta_activa: bool,
        items_pendientes: List[Dict[str, Any]],
        correo_verificado: bool,
    ) -> str:
        """
        Ejecuta el ciclo de llamadas y respuestas con Groq controlando iteraciones,
        ejecución de herramientas y aplicación de salvaguardas.
        """
        from .services import (
            extraer_cambio_cantidad_simple,
            modificar_presupuesto_pendiente,
            obtener_pdf_presupuesto,
            consultar_presupuestos_anteriores,
            consultar_propuesta_actual,
        )

        mensaje_normalizado = mensaje_cliente.lower()

        # Detección de intenciones para guardrails
        es_negacion_modificacion = bool(
            re.search(
                r"\b(?:no\s+(?:quiero|deseo|voy\s+a)\s+(?:modificar|modificiar|cambiar|editar)|"
                r"no\s+(?:modificar|modificiar|cambiar|editar)|"
                r"sin\s+(?:modificar|modificiar|cambiar|editar)|"
                r"no\s+es\s+(?:para\s+)?(?:modificar|cambiar)|"
                r"tampoco\s+(?:quiero\s+)?(?:modificar|cambiar))\b",
                mensaje_normalizado,
            )
        )

        # Detección de referencia explícita a la propuesta actual / presupuesto en curso
        patrones_propuesta_actual = [
            r"\b(?:actual|actuales|de\s+ahora|de\s+ahora\s+mismo|por\s+el\s+momento|hasta\s+ahora)\b",
            r"\b(?:lo\s+que\s+llevamos|cu[aá]nto\s+llevamos|qu[eé]\s+llevamos|cu[aá]nto\s+va|cuanto\s+va)\b",
            r"\b(?:estamos\s+armando|estoy\s+armando|armamos|armando)\b",
            r"\b(?:esta\s+propuesta|este\s+presupuesto|la\s+propuesta\s+actual|el\s+presupuesto\s+actual)\b",
            r"\b(?:qu[eé]\s+productos?\s+tengo|cu[aá]l\s+es\s+el\s+total|total\s+de\s+(?:mi\s+)?propuesta)\b",
            r"\b(?:mostra|mostrame|mostrar|ver|consultar|revisar)\b.*\b(?:la\s+propuesta|esta\s+propuesta|propuesta\s+actual|lo\s+que\s+llevamos|el\s+total)\b",
            r"\b(?:propuesta\s+pendiente|presupuesto\s+pendiente)\b",
            r"\b(?:presupuesto|propuesta)\b.*\b(?:que\s+tengo\b(?!\s+(?:hecho|hice|anterior)))",
        ]
        es_referencia_actual = any(
            re.search(p, mensaje_normalizado) for p in patrones_propuesta_actual
        )
        es_referencia_historial = (
            any(ph in mensaje_normalizado for ph in ("anterior", "anteriores", "previo", "previos", "pasado", "pasados", "historial", "que hice", "mes pasado", "semana pasada"))
            or "mis presupuestos" in mensaje_normalizado
        )
        es_negacion_historial = bool(
            re.search(r"\bno\s+(?:quiero|deseo|busco)\s+(?:los\s+)?(?:presupuestos?\s+)?(?:anteriores?|previos?|historial)\b", mensaje_normalizado)
            or re.search(r"\bno\s+(?:los\s+)?(?:anteriores?|previos?)\b", mensaje_normalizado)
        )

        es_solicitud_propuesta_actual = (
            (es_referencia_actual or (
                tiene_propuesta_activa
                and any(w in mensaje_normalizado for w in ("mostra", "mostrame", "mostrar", "ver", "revisar", "consultar", "cuanto", "cuánto", "total", "llevamos"))
                and any(w in mensaje_normalizado for w in ("presupuesto", "propuesta", "llevamos", "total", "productos"))
                and not es_referencia_historial
            ))
            and not (es_referencia_historial and not es_negacion_historial)
        )

        patrones_consulta_historial = [
            r"\b(?:mostra|mostrame|mostranos|mostrar|ver|consultar|revisar|buscar|visualizar|listar)\b.*\b(?:presupuesto|presupuestos|historial)\b",
            r"\b(?:quiero|deseo|quisiera|podr[ií]a|podr[ií]as|puedo)\b.*\b(?:ver|consultar|revisar|buscar|mostrar)\b.*\b(?:presupuesto|presupuestos|historial)\b",
            r"\b(?:qu[eé]|cu[aá]les)\b.*\bpresupuestos?\b.*\b(?:tengo|hay|hice|existen|registrad[oa]s?)\b",
            r"\bpresupuestos?\b.*\b(?:que\s+hice|del\s+mes\s+pasado|de\s+la\s+semana\s+pasada|anteriores?|previos?|pasados?)\b",
            r"\b(?:mis?\s+presupuestos?\s+(?:anteriores?|previos?|pasados?))\b",
            r"\bhistorial\b",
        ]
        es_solicitud_historial = (
            any(re.search(p, mensaje_normalizado) for p in patrones_consulta_historial)
            and not es_solicitud_propuesta_actual
            and not es_negacion_historial
        )
        if es_negacion_modificacion and es_referencia_historial and not es_negacion_historial:
            es_solicitud_historial = True

        palabras_modificacion = (
            "modificar", "modificá", "modificame", "modifica", "modificacion", "modificación",
            "cambiar", "cambiá", "cambiame", "cambia", "cambio", "cambios",
            "editar", "editá", "editame", "edicion", "edición",
            "actualizar", "actualizá", "actualizacion", "actualización",
            "corregir", "corregí", "correccion", "corrección", "rehacer",
            "retomar", "recuperar", "ajustar", "ajustá", "ajuste", "ajustes",
            "reemplazar", "reemplazá", "sustituir",
            "poner", "poné", "pone", "dejar", "dejá", "dejame", "deja",
            "quitar", "quitá", "quitame", "quita",
            "eliminar", "eliminá", "eliminame", "elimina",
            "sacar", "sacá", "sacame", "saca",
            "agregar", "agregá", "agregame", "agrega",
            "sumar", "sumá", "sumame", "suma",
            "aumentar", "aumentá", "aumentame", "aumenta",
            "subir", "subí", "subime", "reducir", "reducí", "reducime",
            "pasar", "pasá", "pasame",
        )
        patron_cambio_cantidad = bool(
            re.search(r"\bde\s+\d+\s+a\s+\d+\b", mensaje_normalizado)
            or re.search(r"\b(?:cambiar|cambiá|cambia|pasar|pasá|pasa|modificar|modificá|modifica|ajustar|ajustá|ajusta|aumentar|aumentá|subir|subí|reducir|reducí)\b.*\b(?:cantidad|unidades?|talle|color|\d+|camperas|remeras|pantalones|buzos)\b", mensaje_normalizado)
            or re.search(r"\b(?:poner|poné|pone|dejar|dejá|deja|aumentar|aumentá|subir|subí)\s+(?:a\s+)?(?:\d+|un|una|uno|dos|tres|cuatro|cinco)\b", mensaje_normalizado)
        )
        solicita_modificar_anterior = (
            not es_negacion_modificacion
            and any(p in mensaje_normalizado for p in ("modificar", "modificá", "modificame", "modificacion", "modificación", "editar", "cambiar", "cambiá", "cambiame"))
            and any(ref in mensaje_normalizado for ref in ("presupuesto", "anterior", "#", "propuesta"))
            and not es_solicitud_historial
        )
        solicita_cambio_cantidad = (
            not es_negacion_modificacion
            and patron_cambio_cantidad
            and not es_solicitud_historial
        )
        from .services import obtener_seleccion_informativa
        tiene_seleccion_activa = bool(obtener_seleccion_informativa(self.conversacion.id))
        es_solicitud_modificacion = (not es_negacion_modificacion) and (
            ((tiene_propuesta_activa or tiene_seleccion_activa) and not es_solicitud_historial and (any(p in mensaje_normalizado for p in palabras_modificacion) or patron_cambio_cantidad))
            or solicita_modificar_anterior
            or solicita_cambio_cantidad
            or any(p in mensaje_normalizado for p in ("sacar", "sacame", "sacá", "quitar", "quitame", "quitá", "eliminar", "eliminame", "eliminá", "borrar", "borrame"))
        )

        # Flujo B: descarga de presupuesto histórico cuando el correo ya está verificado
        if correo_verificado and not tiene_propuesta_activa and not tiene_seleccion_activa:
            pend_hist = dict(self.conversacion.datos_presupuesto_pendiente or {})
            esperando_sel_hist = bool(pend_hist.get("esperando_seleccion_pdf_historial"))
            es_cmd_descarga_hist = bool(
                re.search(
                    r"\b(?:descargar|descargarlo|descarga|descargame|descarg[aá]|pdf|bajar)\b",
                    mensaje_normalizado,
                )
            )
            m_pres_hist = re.search(
                r"(?:presupuesto\s*(?:#|n[uú]mero|nro\.?)?\s*|#\s*|n[uú]mero\s+)(\d+)\b",
                mensaje_normalizado,
            )
            es_primero_hist = bool(re.search(r"\b(?:el\s+primero|primero)\b", mensaje_normalizado))
            es_segundo_hist = bool(re.search(r"\b(?:el\s+segundo|segundo)\b", mensaje_normalizado))
            if esperando_sel_hist or es_cmd_descarga_hist or m_pres_hist or es_primero_hist or es_segundo_hist:
                from .models import VerificacionEmailPresupuesto, Presupuesto
                from .services import obtener_pdf_presupuesto
                verif_hist = (
                    VerificacionEmailPresupuesto.objects.filter(
                        session_key=self.conversacion.session_key,
                        verificado=True,
                        fecha_expiracion__gt=timezone.now(),
                    )
                    .order_by("-fecha_expiracion")
                    .first()
                )
                if verif_hist:
                    presupuestos_hist = list(
                        Presupuesto.objects.filter(email_cliente__iexact=verif_hist.email).order_by("-id")
                    )
                    if not presupuestos_hist:
                        return "No encontré presupuestos asociados a tu correo."
                    target_id = None
                    if m_pres_hist:
                        target_id = int(m_pres_hist.group(1))
                    elif es_primero_hist:
                        target_id = presupuestos_hist[0].id
                    elif es_segundo_hist and len(presupuestos_hist) >= 2:
                        target_id = presupuestos_hist[1].id
                    elif esperando_sel_hist and re.fullmatch(r"\d+", mensaje_normalizado.strip()):
                        target_id = int(mensaje_normalizado.strip())
                    elif len(presupuestos_hist) == 1 and es_cmd_descarga_hist:
                        target_id = presupuestos_hist[0].id

                    if target_id is not None:
                        try:
                            res_pdf = obtener_pdf_presupuesto(self.conversacion.id, target_id)
                            pend_hist.pop("esperando_seleccion_pdf_historial", None)
                            self.conversacion.datos_presupuesto_pendiente = pend_hist
                            self.conversacion.save(update_fields=["datos_presupuesto_pendiente"])
                            return (
                                f"Podés descargar tu presupuesto en el siguiente enlace:\n\n"
                                f"{res_pdf['mensaje']}"
                            )
                        except ValidationError as err_pdf:
                            return err_pdf.messages[0] if err_pdf.messages else str(err_pdf)
                    else:
                        pend_hist["esperando_seleccion_pdf_historial"] = True
                        self.conversacion.datos_presupuesto_pendiente = pend_hist
                        self.conversacion.save(update_fields=["datos_presupuesto_pendiente"])
                        ids_str = ", ".join(f"#{p.id}" for p in presupuestos_hist)
                        return f"Tenés varios presupuestos disponibles ({ids_str}). ¿Cuál querés descargar?"

        # Flujo A: descarga del presupuesto actual (sin OTP)
        pendiente_pdf = dict(self.conversacion.datos_presupuesto_pendiente or {})
        if pendiente_pdf.get("esperando_datos_para_pdf"):
            m_email_a = re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", mensaje_cliente)
            if m_email_a:
                email_a = m_email_a.group(0).strip().lower()
                resto_a = mensaje_cliente.replace(m_email_a.group(0), " ")
                resto_a = re.sub(r"(?i)\b(?:mi\s+nombre\s+es|soy|nombre|apellido|correo|email|mail|y)\b[:\s]*", " ", resto_a)
                resto_a = re.sub(r"[,;:\.\-]+", " ", resto_a)
                nombre_a = re.sub(r"\s+", " ", resto_a).strip()
                if len(nombre_a.split()) >= 2:
                    from django.core.validators import validate_email
                    from django.urls import reverse
                    from .models import Presupuesto
                    from .services import (
                        guardar_datos_cliente_presupuesto,
                        confirmar_presupuesto_pendiente,
                        obtener_seleccion_informativa,
                        guardar_presupuesto_pendiente,
                    )
                    try:
                        validate_email(email_a)
                        pres_actual = Presupuesto.objects.filter(conversacion=self.conversacion).order_by("-id").first()
                        if pres_actual and not pendiente_pdf.get("items"):
                            pres_actual.nombre_cliente = nombre_a
                            pres_actual.email_cliente = email_a
                            pres_actual.save(update_fields=["nombre_cliente", "email_cliente"])
                        else:
                            if not pendiente_pdf.get("items"):
                                sel_a = obtener_seleccion_informativa(self.conversacion.id)
                                if sel_a and sel_a.get("items"):
                                    guardar_presupuesto_pendiente(self.conversacion.id, sel_a["items"])
                            guardar_datos_cliente_presupuesto(self.conversacion.id, nombre_a, email_a)
                            pres_actual = confirmar_presupuesto_pendiente(self.conversacion.id)
                        self.conversacion.refresh_from_db()
                        pend_clean = dict(self.conversacion.datos_presupuesto_pendiente or {})
                        pend_clean.pop("esperando_datos_para_pdf", None)
                        self.conversacion.datos_presupuesto_pendiente = pend_clean
                        self.conversacion.save(update_fields=["datos_presupuesto_pendiente"])
                        enlace_a = reverse("agente_ia:descargar_presupuesto_pdf", kwargs={"presupuesto_id": pres_actual.id})
                        return (
                            f"¡Listo! Registré tu presupuesto #{pres_actual.id} a nombre de {nombre_a} ({email_a}).\n\n"
                            f"[Descargar presupuesto #{pres_actual.id} en PDF]({enlace_a})"
                        )
                    except ValidationError as err_a:
                        return err_a.messages[0] if err_a.messages else str(err_a)
                return "Por favor indicame tu nombre, apellido y correo electrónico para preparar el PDF."

        es_descarga_flujo_a = any(
            p in mensaje_normalizado for p in ("descargar", "descarga", "descargame", "descargá", "pdf", "bajar")
        )
        if es_descarga_flujo_a and not es_solicitud_historial and not re.search(r"#\s*\d+", mensaje_cliente):
            from django.urls import reverse
            from .models import Presupuesto
            from .services import obtener_seleccion_informativa
            pres_actual = Presupuesto.objects.filter(conversacion=self.conversacion).order_by("-id").first()
            sel_a = obtener_seleccion_informativa(self.conversacion.id)
            if pres_actual or tiene_propuesta_activa or (sel_a and sel_a.get("items")):
                if pres_actual and pres_actual.nombre_cliente and pres_actual.email_cliente and not tiene_propuesta_activa:
                    enlace_a = reverse("agente_ia:descargar_presupuesto_pdf", kwargs={"presupuesto_id": pres_actual.id})
                    return (
                        f"Podés descargar tu presupuesto #{pres_actual.id} en el siguiente enlace:\n\n"
                        f"[Descargar presupuesto #{pres_actual.id} en PDF]({enlace_a})"
                    )
                pendiente_pdf["esperando_datos_para_pdf"] = True
                self.conversacion.datos_presupuesto_pendiente = pendiente_pdf
                self.conversacion.save(update_fields=["datos_presupuesto_pendiente"])
                return "¡Claro! Para registrar tu presupuesto y preparar el PDF, necesito tu nombre, apellido y correo electrónico."

        es_solicitud_formalizar_presupuesto = bool(
            re.search(
                r"\b(?:armame|preparame|haceme|arm[aá]|prepar[aá]|hac[eé]|quiero)\s+(?:el|un)?\s*presupuesto\b",
                mensaje_normalizado,
            )
        )
        if es_solicitud_formalizar_presupuesto and not es_solicitud_historial:
            from .services import (
                obtener_seleccion_informativa,
                guardar_presupuesto_pendiente,
                _formatear_precio_ar,
            )
            sel_formal = obtener_seleccion_informativa(self.conversacion.id)
            if sel_formal and sel_formal.get("items"):
                from .services import guardar_solicitud_pendiente_talle
                from productos.models import Prenda
                for it_s in sel_formal["items"]:
                    if not it_s.get("talle"):
                        p_obj = Prenda.objects.filter(id=it_s.get("prenda_id"), disponible=True).first()
                        if p_obj:
                            talles_p = [
                                v.talle for v in p_obj.variantes.filter(disponible=True, stock__gt=0).order_by("id")
                                if v.talle != "Único"
                            ]
                            if talles_p:
                                guardar_solicitud_pendiente_talle(
                                    self.conversacion.id,
                                    prenda_id=p_obj.id,
                                    cantidad=it_s.get("cantidad", 1),
                                    accion="seleccionar_talle_para_presupuesto",
                                    talles_disponibles=talles_p,
                                )
                                return (
                                    f"Por favor indicá qué talle necesitás para '{p_obj.nombre}'. "
                                    f"Talles disponibles: {', '.join(talles_p)}."
                                )
                try:
                    res_prep = guardar_presupuesto_pendiente(
                        conversacion_id=self.conversacion.id,
                        items=sel_formal["items"],
                    )
                    lineas_p = ["Preparé tu propuesta de presupuesto con los productos seleccionados:\n"]
                    for it in res_prep.get("productos", []):
                        t_lbl = f" (Talle {it['talle']})" if it.get("talle") and it["talle"] != "Único" else ""
                        lineas_p.append(
                            f"- {it['cantidad']} x {it['nombre']}{t_lbl}: {_formatear_precio_ar(it['subtotal'])}"
                        )
                    lineas_p.append(f"\n**Total: {_formatear_precio_ar(res_prep['total'])}**")
                    lineas_p.append(
                        "\nSi estás de acuerdo, indicame tu nombre, apellido y correo electrónico o respondé **CONFIRMAR PRESUPUESTO** para registrarlo."
                    )
                    return "\n".join(lineas_p)
                except ValidationError as err_prep:
                    return err_prep.messages[0] if err_prep.messages else str(err_prep)

        if not correo_verificado:
            m_codigo_otp = re.search(r"\b(\d{6})\b", mensaje_cliente)
            if m_codigo_otp:
                from .models import VerificacionEmailPresupuesto
                verif_pend = (
                    VerificacionEmailPresupuesto.objects.filter(
                        session_key=self.conversacion.session_key,
                        usado=False,
                        verificado=False,
                    )
                    .order_by("-id")
                    .first()
                )
                if verif_pend:
                    from .services import verificar_codigo_presupuestos, consultar_presupuestos_anteriores
                    try:
                        verificar_codigo_presupuestos(
                            conversacion_id=self.conversacion.id,
                            email=verif_pend.email,
                            codigo=m_codigo_otp.group(1),
                        )
                        res_hist = consultar_presupuestos_anteriores(
                            conversacion_id=self.conversacion.id,
                        )
                        pres_list = res_hist.get("presupuestos") or []
                        if not pres_list:
                            hist_txt = "No se encontraron presupuestos asociados a tu correo electrónico."
                        else:
                            lineas_h = [f"Encontré {len(pres_list)} presupuesto(s) asociado(s) a tu correo:\n"]
                            for pr in pres_list:
                                pid_h = pr.get('presupuesto_id') or pr.get('id') or pr.get('numero') or ''
                                lineas_h.append(f"Presupuesto #{pid_h} - Fecha: {pr.get('fecha', '')} - Total: ${pr.get('total', '')}")
                                for det in pr.get("productos", []):
                                    lineas_h.append(f"- {det['nombre']} x {det['cantidad']} (${det['subtotal']})")
                                lineas_h.append("")
                            lineas_h.append("¿Deseás descargar alguno de estos presupuestos en PDF?")
                            hist_txt = "\n".join(lineas_h)
                        return f"Correo electrónico verificado correctamente.\n\n{hist_txt}"
                    except ValidationError as err_cod:
                        return err_cod.messages[0] if err_cod.messages else str(err_cod)

            m_email_otp = re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", mensaje_cliente)
            es_reenvio_otp = bool(
                re.search(
                    r"\b(?:no\s+(?:me\s+)?lleg[oó]|no\s+recib[ií]|reenviar|reenv[ií]o|mandame\s+otro|otro\s+c[oó]digo)\b",
                    mensaje_normalizado,
                )
            )
            if es_reenvio_otp or (m_email_otp and not tiene_propuesta_activa):
                email_otp = m_email_otp.group(0).strip().lower() if m_email_otp else ""
                if not email_otp and es_reenvio_otp:
                    from .models import VerificacionEmailPresupuesto
                    ult_verif = (
                        VerificacionEmailPresupuesto.objects.filter(
                            session_key=self.conversacion.session_key
                        )
                        .order_by("-id")
                        .first()
                    )
                    if ult_verif:
                        email_otp = ult_verif.email
                if email_otp:
                    from .services import enviar_codigo_verificacion_presupuestos
                    try:
                        res_otp = enviar_codigo_verificacion_presupuestos(
                            conversacion_id=self.conversacion.id,
                            email=email_otp,
                        )
                        return (
                            f"Te enviamos un código de verificación a {res_otp['email']}. "
                            "Cuando lo recibas, ingresalo aquí para verificar tu correo y habilitar la descarga del presupuesto."
                        )
                    except ValidationError as err_otp:
                        return err_otp.messages[0] if err_otp.messages else str(err_otp)

        if es_solicitud_modificacion:
            from .services import interpretar_y_aplicar_modificacion
            res_interp = interpretar_y_aplicar_modificacion(self.conversacion.id, mensaje_cliente)
            if res_interp is not None:
                if res_interp.get("sin_propuesta") or res_interp.get("exito") or res_interp.get("error") or res_interp.get("mensaje"):
                    return res_interp["mensaje"]

        palabras_descarga = (
            "descargar", "descarga", "descargame", "descargá",
            "bajar", "bajame", "bajá", "pdf",
        )
        es_solicitud_descarga = any(
            p in mensaje_normalizado for p in palabras_descarga
        ) and any(
            k in mensaje_normalizado for k in ("presupuesto", "pdf", "presupuestos")
        )

        es_intencion_confirmacion = bool(
            tiene_propuesta_activa
            and (not es_solicitud_modificacion)
            and (not es_solicitud_historial)
            and (not es_solicitud_descarga)
            and (not es_solicitud_propuesta_actual)
            and (
                re.search(
                    r"\b(?:confirma|confirmar|confirm[aá]|confirmo|definitivo|definitiva)\b",
                    mensaje_normalizado,
                )
                or re.fullmatch(
                    r"(?:s[ií]|dale|ok|bueno|de\s+acuerdo|perfecto|listo)[!.,\s]*",
                    mensaje_normalizado.strip(),
                )
            )
        )

        es_consulta_precio_total = bool(
            re.search(
                r"\b(?:cu[aá]nto\s+(?:me\s+)?(?:sale|saldr[ií]a|cuesta|costar[ií]a|es|ser[ií]a)\s+(?:todo|el\s+total|en\s+total)|"
                r"cu[aá]l\s+es\s+el\s+total|total\s+de\s+todo|qu[eé]\s+precio\s+tiene\s+todo|"
                r"cu[aá]nto\s+(?:me\s+)?sale\s+todo|cu[aá]nto\s+es\s+por\s+todo|total\s+de\s+(?:las\s+)?prendas)\b",
                mensaje_normalizado,
            )
        )
        solicita_presupuesto_formal = any(
            p in mensaje_normalizado
            for p in (
                "armar presupuesto", "armame un presupuesto", "armame el presupuesto",
                "hacer un presupuesto", "haceme un presupuesto", "preparar presupuesto",
                "preparame un presupuesto", "guardar presupuesto", "crear presupuesto",
                "armame la propuesta", "armar la propuesta", "armalo", "armamelo", "preparamelo",
                "ok armame", "ok preparame",
            )
        )

        es_solicitud_preparar_presupuesto = bool(
            (not es_solicitud_modificacion)
            and (not es_solicitud_historial)
            and (not es_solicitud_descarga)
            and (not es_intencion_confirmacion)
            and (not es_solicitud_propuesta_actual)
            and not (es_consulta_precio_total and not solicita_presupuesto_formal)
            and (
                any(p in mensaje_normalizado for p in (
                    "presupuesto", "cotizar", "cotizacion", "cotización", "armar presupuesto",
                    "hacer un presupuesto", "preparar presupuesto", "precio por", "cuánto me saldría",
                    "cuanto me saldria", "presupuestar"
                ))
                or (
                    re.search(
                        r"\b(?:quiero|quisiera|necesito|me\s+llevo|llevo|llevar[ií]a|dame|separame|apartame|armame|haceme|preparame|anotame|comprar|compro|cotizame|cotizar|presupuestar)\b.*?"
                        r"(?:\b\d+\b|\b(?:dos|tres|cuatro|cinco|seis|siete|ocho|nueve|diez)\b)\s*"
                        r"(?:de\s+)?(?:camperas?|remeras?|pantalones?|buzos?|camisetas?|prendas?|unidades?|art[ií]culos?|nike|jordan|adidas|topper|ansilta|[a-zA-Z]+)",
                        mensaje_normalizado,
                    )
                    and any(
                        item in mensaje_normalizado
                        for item in (
                            "campera", "camperas", "remera", "remeras", "pantalon", "pantalones",
                            "buzo", "buzos", "camiseta", "camisetas", "prenda", "prendas",
                            "nike", "jordan", "adidas", "topper", "ansilta", "piuquen",
                            "crux", "aconcagua", "pampa", "prissa", "brio", "slalom",
                            "neyun", "nazca", "lef", "aeris",
                        )
                    )
                )
            )
        )

        modificacion_ejecutada = False
        error_modificacion = None
        propuesta_preparada_ejecutada = False
        error_preparar_presupuesto = None

        if es_solicitud_preparar_presupuesto and not tiene_propuesta_activa:
            from .services import obtener_seleccion_informativa, guardar_presupuesto_pendiente, _formatear_precio_ar
            sel_inf = obtener_seleccion_informativa(self.conversacion.id)
            tiene_prendas_nuevas = bool(
                re.search(
                    r"(?:\b\d+\b|\b(?:un|una|uno|dos|tres|cuatro|cinco|seis|siete|ocho|nueve|diez)\b)\s*(?:de\s+)?(?:camperas?|remeras?|pantalones?|buzos?|camisetas?|prendas?|unidades?|art[ií]culos?|[a-zA-Z]+)",
                    mensaje_normalizado,
                )
                and any(
                    item in mensaje_normalizado
                    for item in (
                        "campera", "camperas", "remera", "remeras", "pantalon", "pantalones",
                        "buzo", "buzos", "camiseta", "camisetas", "prenda", "prendas",
                        "nike", "jordan", "adidas", "topper", "ansilta", "piuquen",
                        "crux", "aconcagua", "pampa", "prissa", "brio", "slalom",
                        "neyun", "nazca", "lef", "aeris",
                    )
                )
            )
            if sel_inf and sel_inf.get("items") and not tiene_prendas_nuevas:
                try:
                    res_prop = guardar_presupuesto_pendiente(
                        conversacion_id=self.conversacion.id,
                        items=sel_inf["items"],
                    )
                    lineas_p = ["¡Listo! Preparé tu propuesta formal de presupuesto con los productos de tu selección:\n"]
                    for it in res_prop["productos"]:
                        precio_unit = it.get("precio_unitario") or it.get("precio")
                        talle_lbl = f" (Talle {it['talle']})" if it.get("talle") and it["talle"] != "Único" else ""
                        lineas_p.append(
                            f"- {it['cantidad']} x {it['nombre']}{talle_lbl}: {_formatear_precio_ar(it['subtotal'])} (Precio unitario: {_formatear_precio_ar(precio_unit)})"
                        )
                    total_fmt = _formatear_precio_ar(res_prop["total"])
                    lineas_p.append(f"\n**Total: {total_fmt}**\n")
                    lineas_p.append("Para avanzar con la confirmación de tu presupuesto, por favor indicame tu nombre completo y correo electrónico.")
                    return "\n".join(lineas_p).strip()
                except ValidationError as err:
                    error_preparar_presupuesto = str(err)
        datos_cliente_guardados = False
        historial_consultado = False
        propuesta_actual_consultada = False
        productos_catalogo_turno: List[Dict[str, Any]] = []
        error_falta_talle = False
        mensajes = list(mensajes_contexto)
        herramientas_ejecutadas_set: Set[str] = set()

        es_envio_datos_cliente = bool(
            tiene_propuesta_activa
            and re.search(r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+", mensaje_normalizado)
            and not es_solicitud_historial
            and not es_solicitud_descarga
            and not es_solicitud_propuesta_actual
        )

        for intento in range(self.max_intentos):
            llamada_kwargs: Dict[str, Any] = {
                "model": self.modelo,
                "messages": mensajes,
                "max_tokens": max(self.max_completion_tokens, 1500) if self.proveedor == "ollama" else self.max_completion_tokens,
            }
            if self.proveedor == "ollama":
                llamada_kwargs["reasoning_effort"] = "none"
            if herramientas:
                llamada_kwargs["tools"] = herramientas
                llamada_kwargs["tool_choice"] = "auto"

            respuesta = self.cliente_groq.chat.completions.create(**llamada_kwargs)
            mensaje_modelo = respuesta.choices[0].message

            # Caso 1: El modelo decide responder en texto (sin solicitar herramientas)
            if not mensaje_modelo.tool_calls:
                respuesta_texto = mensaje_modelo.content or (
                    "No pude generar una respuesta. ¿Podés reformular tu consulta?"
                )

                # Salvaguarda: Solicitud de consulta de propuesta actual sin tool call
                if es_solicitud_propuesta_actual and not propuesta_actual_consultada:
                    res_prop = consultar_propuesta_actual(self.conversacion.id)
                    propuesta_actual_consultada = True
                    if res_prop.get("existe_propuesta"):
                        if not any(p["nombre"].lower() in respuesta_texto.lower() for p in res_prop["productos"]) or res_prop["total"] not in respuesta_texto:
                            respuesta_texto = res_prop["mensaje"]
                    else:
                        respuesta_texto = res_prop["mensaje"]

                # Salvaguarda: Solicitud de consulta de historial sin tool call
                if es_solicitud_historial and not historial_consultado:
                    if not correo_verificado:
                        respuesta_texto = (
                            "Para que pueda acceder a la información de sus presupuestos anteriores, "
                            "necesito verificar su identidad por seguridad. ¿Podría indicarme el correo "
                            "electrónico con el que se registró?"
                        )
                    elif intento < 2:
                        mensajes.append(mensaje_modelo)
                        mensajes.append({
                            "role": "user",
                            "content": (
                                "El cliente solicitó consultar sus presupuestos y su correo está verificado. "
                                "Debes ejecutar la herramienta obligatoria 'consultar_presupuestos_anteriores' "
                                "para obtener los datos reales de la base de datos."
                            ),
                        })
                        continue
                    else:
                        try:
                            hist = consultar_presupuestos_anteriores(self.conversacion.id)
                            historial_consultado = True
                            if hist["cantidad"] == 0:
                                respuesta_texto = (
                                    "Tu correo está verificado, pero todavía no encontramos presupuestos anteriores en tu historial."
                                )
                            else:
                                respuesta_texto = (
                                    f"Encontré {hist['cantidad']} presupuesto(s) asociado(s) a tu correo:\n\n"
                                )
                                for p in hist["presupuestos"]:
                                    respuesta_texto += (
                                        f"Presupuesto #{p['numero']} - Fecha: {p['fecha']} - Total: ${p['total']}\n"
                                    )
                                    for prod in p["productos"]:
                                        respuesta_texto += (
                                            f"- {prod['nombre']} x {prod['cantidad']} (${prod['subtotal']})\n"
                                        )
                                    respuesta_texto += "\n"
                        except ValidationError as err:
                            respuesta_texto = str(err)

                # Salvaguarda: Solicitud de descarga de presupuesto en PDF sin tool call
                if es_solicitud_descarga:
                    match_id = re.search(
                        r"(?:presupuesto|presupuestos)\s*(?:nro|número|numero|id)?\s*#?\s*(\d+)",
                        mensaje_normalizado,
                    )
                    if not match_id:
                        match_id = re.search(r"#\s*(\d+)", mensaje_normalizado)
                    if not match_id:
                        match_id = re.search(
                            r"\b(?:el\s+|descargar\s+|bajar\s+)?(\d+)\b",
                            mensaje_normalizado,
                        )

                    if match_id:
                        try:
                            p_id = int(match_id.group(1))
                            res_pdf = obtener_pdf_presupuesto(
                                conversacion_id=self.conversacion.id,
                                presupuesto_id=p_id,
                            )
                            respuesta_texto = (
                                f"Podés descargar tu presupuesto en el siguiente enlace:\n\n"
                                f"{res_pdf['mensaje']}"
                            )
                        except ValidationError as err:
                            respuesta_texto = str(err)
                    else:
                        if not correo_verificado:
                            respuesta_texto = (
                                "Para descargar un presupuesto en PDF primero debés verificar tu correo electrónico."
                            )
                        else:
                            try:
                                hist = consultar_presupuestos_anteriores(self.conversacion.id)
                                if hist["cantidad"] == 0:
                                    respuesta_texto = (
                                        "Tu correo está verificado, pero todavía no encontramos presupuestos anteriores en tu historial."
                                    )
                                else:
                                    respuesta_texto = (
                                        f"Encontré {hist['cantidad']} presupuesto(s) asociado(s) a tu correo:\n\n"
                                    )
                                    for p in hist["presupuestos"]:
                                        respuesta_texto += (
                                            f"Presupuesto #{p['numero']} - Fecha: {p['fecha']} - Total: ${p['total']}\n"
                                        )
                                    respuesta_texto += "\n¿Cuál de estos presupuestos deseás descargar en PDF? Indicame el número de presupuesto."
                            except ValidationError as err:
                                respuesta_texto = str(err)

                # Salvaguarda: Neutralizar enlaces ficticios o alucinados
                if re.search(r"esper(?:ar|á|a)\s+10\s+minutos", respuesta_texto, re.IGNORECASE):
                    respuesta_texto = (
                        "Te enviamos un código de verificación a tu correo electrónico. "
                        "Por favor, ingresá ese código aquí para continuar."
                    )

                respuesta_texto = aplicar_guardrail_enlaces_pdf(respuesta_texto, es_solicitud_descarga)

                # Salvaguarda: Modificación de propuesta pendiente sin tool call
                if es_solicitud_modificacion and not modificacion_ejecutada:
                    from .services import interpretar_y_aplicar_modificacion
                    res_interp = interpretar_y_aplicar_modificacion(self.conversacion.id, mensaje_cliente)
                    if res_interp is not None:
                        if res_interp.get("sin_propuesta"):
                            return res_interp["mensaje"]
                        elif res_interp.get("exito"):
                            modificacion_ejecutada = True
                            return res_interp["mensaje"]
                        elif res_interp.get("error"):
                            error_modificacion = res_interp["error"]
                            return res_interp["mensaje"]

                    nueva_cant = extraer_cambio_cantidad_simple(mensaje_cliente)
                    if nueva_cant is not None and len(items_pendientes) == 1 and intento < 3:
                        try:
                            p_id = items_pendientes[0]["prenda_id"]
                            res_mod = modificar_presupuesto_pendiente(
                                conversacion_id=self.conversacion.id,
                                items=[{"prenda_id": p_id, "cantidad": nueva_cant}],
                            )
                            modificacion_ejecutada = True
                            mensajes.append(mensaje_modelo)
                            mensajes.append({
                                "role": "user",
                                "content": (
                                    f"El sistema ya guardó en la base de datos la modificación solicitada: "
                                    f"{nueva_cant} unidad(es) de la prenda ID {p_id}. "
                                    f"Total actualizado: ${res_mod['total']}. "
                                    f"Confirmá amablemente al cliente que la propuesta fue modificada con estos datos reales "
                                    f"y recordale que para confirmarla definitivamente debe escribir exactamente: CONFIRMAR PRESUPUESTO."
                                ),
                            })
                            continue
                        except ValidationError as err:
                            error_modificacion = str(err)
                    elif intento < 2 and tiene_propuesta_activa:
                        mensajes.append(mensaje_modelo)
                        mensajes.append({
                            "role": "user",
                            "content": (
                                "ERROR: El cliente solicitó modificar la propuesta pendiente, pero no se ejecutó "
                                "la herramienta obligatoria 'modificar_presupuesto'. Debes ejecutar 'modificar_presupuesto' "
                                "con los items actualizados. No respondas en texto hasta haber ejecutado la herramienta."
                            ),
                        })
                        continue

                # Detectar si el agente está preguntando por el talle requerido antes de guardar la propuesta
                pregunta_talle_en_curso = bool(
                    error_falta_talle
                    or re.search(
                        r"\b(?:qu[eé]\s+talle|cu[aá]l\s+talle|talles?\s+disponibles?|indic[aá].*talle|eleg[ií].*talle|seleccion[aá].*talle)\b",
                        respuesta_texto,
                        re.IGNORECASE,
                    )
                )
                if pregunta_talle_en_curso:
                    from .services import obtener_solicitud_pendiente_talle, guardar_solicitud_pendiente_talle
                    if not obtener_solicitud_pendiente_talle(self.conversacion.id) and productos_catalogo_turno:
                        # Identificar prenda candidata si hay 1 o coincide con el mensaje del cliente
                        prenda_cand = None
                        if len(productos_catalogo_turno) == 1:
                            prenda_cand = productos_catalogo_turno[0]
                        else:
                            for pc in productos_catalogo_turno:
                                pal = [w for w in re.split(r"[\s/®\-_]+", pc["nombre"].lower()) if len(w) >= 4]
                                if any(w in mensaje_normalizado for w in pal):
                                    prenda_cand = pc
                                    break
                        if prenda_cand:
                            mapa_num = {"un": 1, "una": 1, "uno": 1, "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5, "seis": 6, "siete": 7, "ocho": 8, "nueve": 9, "diez": 10}
                            m_cant = re.search(r"\b(\d+|un|una|uno|dos|tres|cuatro|cinco|seis|siete|ocho|nueve|diez)\b", mensaje_normalizado)
                            cant_req = int(m_cant.group(1)) if (m_cant and m_cant.group(1).isdigit()) else mapa_num.get(m_cant.group(1), 1) if m_cant else 1
                            guardar_solicitud_pendiente_talle(
                                self.conversacion.id,
                                prenda_id=prenda_cand["id"],
                                cantidad=cant_req,
                                accion="preparar",
                                talles_disponibles=prenda_cand.get("talles_disponibles", []),
                            )

                # Salvaguarda: Solicitud de creación de propuesta sin tool call (o con error previo en preparar_presupuesto)
                if es_solicitud_preparar_presupuesto and not propuesta_preparada_ejecutada and not pregunta_talle_en_curso:
                    if intento < 2 and "preparar_presupuesto" in herramientas_permitidas:
                        if error_preparar_presupuesto:
                            contenido_reintento = (
                                f"ERROR al preparar el presupuesto: {error_preparar_presupuesto}. "
                                "El identificador de prenda utilizado no es válido o la prenda no está disponible en el catálogo. "
                                "Debes PRIMERO ejecutar la herramienta 'consultar_catalogo' con el nombre de la prenda que el cliente solicitó "
                                "para obtener su 'prenda_id' real de la base de datos. "
                                "LUEGO, y solo con el identificador devuelto por el catálogo, invocar 'preparar_presupuesto'. "
                                "NUNCA uses un 'prenda_id' que no hayas obtenido directamente de 'consultar_catalogo' en esta conversación."
                            )
                        else:
                            contenido_reintento = (
                                "ERROR: El cliente solicitó preparar un presupuesto o cotización para prendas específicas con cantidades, "
                                "pero no se ejecutó la herramienta técnica obligatoria 'preparar_presupuesto'. "
                                "Debes PRIMERO ejecutar 'consultar_catalogo' con el nombre de las prendas solicitadas para obtener sus 'prenda_id' reales, "
                                "y LUEGO invocar 'preparar_presupuesto' con esos identificadores reales. "
                                "No respondas en texto ni presentes tablas hasta haber ejecutado la herramienta."
                            )
                        mensajes.append(mensaje_modelo)
                        mensajes.append({
                            "role": "user",
                            "content": contenido_reintento,
                        })
                        continue

                # Salvaguarda: Cliente envió datos de contacto (correo/nombre) con propuesta pendiente esperando datos
                if es_envio_datos_cliente and not datos_cliente_guardados and intento < 2 and "guardar_datos_cliente" in herramientas_permitidas:
                    self.conversacion.refresh_from_db(fields=["datos_presupuesto_pendiente", "nombre_cliente", "email_cliente"])
                    pendiente_actual = self.conversacion.datos_presupuesto_pendiente or {}
                    if pendiente_actual.get("estado") == "esperando_datos_cliente":
                        mensajes.append(mensaje_modelo)
                        mensajes.append({
                            "role": "user",
                            "content": (
                                "ERROR: El cliente proporcionó su correo electrónico y/o nombre teniendo una propuesta pendiente "
                                "en estado 'esperando_datos_cliente', pero no ejecutaste la herramienta obligatoria 'guardar_datos_cliente'. "
                                "Debes invocar 'guardar_datos_cliente' con su nombre y email reales (o pedirle el dato faltante si no indicó ambos). "
                                "No afirmes haber vinculado la propuesta sin haber ejecutado 'guardar_datos_cliente'."
                            ),
                        })
                        continue

                # Salvaguarda de honestidad: no afirmar que existe verificación vigente si no está verificada en BD
                if not correo_verificado:
                    texto_verif_lower = respuesta_texto.lower()
                    if any(
                        frase in texto_verif_lower
                        for frase in (
                            "verificación vigente",
                            "verificacion vigente",
                            "ya está verificado",
                            "ya esta verificado",
                            "no hace falta reenviar",
                        )
                    ):
                        respuesta_texto = (
                            "Tu correo todavía no está verificado en esta sesión. "
                            "Para enviarte el código de verificación e iniciar el proceso, por favor indicame tu correo electrónico "
                            "(tené en cuenta que primero necesitás tener un presupuesto definitivo o confirmar el actual)."
                        )

                # Salvaguarda de honestidad para creación de presupuestos
                if not es_solicitud_historial and not es_solicitud_modificacion:
                    self.conversacion.refresh_from_db(fields=["datos_presupuesto_pendiente", "nombre_cliente", "email_cliente"])
                    pendiente_db = self.conversacion.datos_presupuesto_pendiente or {}
                    estado_pendiente_actual = pendiente_db.get("estado")
                    propuesta_realmente_guardada = propuesta_preparada_ejecutada or (
                        bool(pendiente_db.get("items"))
                        and estado_pendiente_actual in ("esperando_datos_cliente", "esperando_confirmacion")
                        and not es_solicitud_preparar_presupuesto
                    )

                    respuesta_texto = aplicar_guardrail_honestidad_presupuesto(
                        respuesta_texto,
                        propuesta_guardada=propuesta_realmente_guardada,
                        error_preparar=error_preparar_presupuesto,
                        es_solicitud_presupuesto=(es_solicitud_preparar_presupuesto and not pregunta_talle_en_curso),
                        estado_pendiente=estado_pendiente_actual,
                    )

                    if es_intencion_confirmacion and propuesta_realmente_guardada:
                        if estado_pendiente_actual == "esperando_datos_cliente" or not self.conversacion.nombre_cliente.strip() or not self.conversacion.email_cliente.strip():
                            respuesta_texto = (
                                "Tu propuesta de presupuesto ya está guardada, pero antes de confirmarla "
                                "necesitamos registrar tu nombre completo y correo electrónico. "
                                "Por favor, indicame ambos datos para habilitar la confirmación."
                            )
                        elif estado_pendiente_actual == "esperando_confirmacion":
                            respuesta_texto = (
                                "Tu propuesta ya está lista para confirmarse. Recordá que frases como \"sí\" o \"confirmar\" no la confirman automáticamente: "
                                "para convertirla en un presupuesto definitivo tenés que escribir exactamente:\n\n"
                                "CONFIRMAR PRESUPUESTO"
                            )

                # Salvaguarda de honestidad para afirmaciones de modificación no concretadas
                if es_solicitud_modificacion and not modificacion_ejecutada:
                    respuesta_texto = aplicar_guardrail_honestidad_modificacion(
                        respuesta_texto,
                        modificacion_ejecutada=modificacion_ejecutada,
                        error_modificacion=error_modificacion,
                        es_solicitud_modificacion=True,
                        tiene_propuesta_activa=tiene_propuesta_activa,
                    )

                return respuesta_texto

            # Caso 2: El modelo solicita ejecutar una o más herramientas
            mensajes.append(mensaje_modelo)

            for llamada in mensaje_modelo.tool_calls:
                nombre_herramienta = llamada.function.name
                firma_ejecucion = f"{nombre_herramienta}:{llamada.function.arguments}"

                # Evitar ejecución duplicada idéntica en la misma vuelta
                if firma_ejecucion in herramientas_ejecutadas_set:
                    mensajes.append({
                        "role": "tool",
                        "tool_call_id": llamada.id,
                        "content": json.dumps({"aviso": "Herramienta ya ejecutada con los mismos parámetros."}),
                    })
                    continue

                herramientas_ejecutadas_set.add(firma_ejecucion)

                try:
                    argumentos = json.loads(llamada.function.arguments)
                except Exception:
                    argumentos = {}

                resultado, resp_directa, fue_mod = self.ejecutar_herramienta(
                    nombre=nombre_herramienta,
                    argumentos=argumentos,
                    herramientas_permitidas=herramientas_permitidas,
                    correo_verificado=correo_verificado,
                )

                if nombre_herramienta == "consultar_catalogo":
                    if resultado.get("encontrado") and resultado.get("productos"):
                        productos_catalogo_turno = resultado["productos"]

                if nombre_herramienta == "consultar_presupuestos_anteriores":
                    historial_consultado = True

                if nombre_herramienta == "preparar_presupuesto":
                    if "guardado" in resultado and resultado.get("guardado"):
                        propuesta_preparada_ejecutada = True
                    elif "error" in resultado:
                        error_preparar_presupuesto = resultado["error"]
                        err_low = str(error_preparar_presupuesto).lower()
                        if "indicá qué talle necesitás" in err_low or "talles disponibles" in err_low:
                            error_falta_talle = True

                if nombre_herramienta == "guardar_datos_cliente":
                    if resultado.get("guardado"):
                        datos_cliente_guardados = True

                if fue_mod:
                    modificacion_ejecutada = True
                    if "error" in resultado:
                        error_modificacion = resultado["error"]

                # Si la herramienta produce una respuesta directa (ej: PDF o código de verificación)
                if resp_directa is not None:
                    return resp_directa

                mensajes.append({
                    "role": "tool",
                    "tool_call_id": llamada.id,
                    "content": json.dumps(resultado, ensure_ascii=False),
                })

        raise ValidationError("El agente alcanzó el límite de consultas permitido.")

    def conversar(self, mensaje: str) -> str:
        """
        Punto de entrada principal para el flujo de conversación:
        Recibe el mensaje del cliente, orquesta la interacción y devuelve la respuesta final.
        """
        mensaje_limpio = str(mensaje or "").strip()
        self._ultimo_mensaje_usuario = mensaje_limpio
        if not mensaje_limpio:
            raise ValidationError("El mensaje no puede estar vacío.")

        # 1. Guardar mensaje del cliente en base de datos
        Mensaje.objects.create(
            conversacion=self.conversacion,
            tipo="cliente",
            contenido=mensaje_limpio,
        )

        # 2. Recuperar contexto de autorización y propuesta activa
        correo_verificado, ctx_verificacion = self.recuperar_contexto_verificacion()
        tiene_propuesta, ctx_propuesta, items_pendientes = self.recuperar_contexto_propuesta_activa()

        # 2a. Resolver respuestas a una solicitud de talle pendiente (ej: "Una M y otra L", "L")
        from .services import (
            resolver_respuesta_a_solicitud_pendiente,
            resolver_consulta_catalogo_directa,
            obtener_solicitud_pendiente_talle,
        )
        res_solicitud_pend = resolver_respuesta_a_solicitud_pendiente(self.conversacion.id, mensaje_limpio)
        if res_solicitud_pend is not None:
            Mensaje.objects.create(
                conversacion=self.conversacion,
                tipo="agente",
                contenido=res_solicitud_pend["mensaje"],
            )
            return res_solicitud_pend["mensaje"]

        # 2b. Atajo conservador: consultas directas de catálogo resueltas por Django sin Groq
        respuesta_directa_catalogo = resolver_consulta_catalogo_directa(mensaje_limpio, conversacion_id=self.conversacion.id)
        if respuesta_directa_catalogo is not None:
            Mensaje.objects.create(
                conversacion=self.conversacion,
                tipo="agente",
                contenido=respuesta_directa_catalogo,
            )
            return respuesta_directa_catalogo

        # 3. Selección dinámica de Agent Skills pertinentes
        tiene_solicitud_pendiente = bool(obtener_solicitud_pendiente_talle(self.conversacion.id))
        skills_activos = self.selector.seleccionar_skills(
            mensaje=mensaje_limpio,
            tiene_propuesta_activa=tiene_propuesta,
            correo_verificado=correo_verificado,
            tiene_solicitud_pendiente=tiene_solicitud_pendiente,
        )

        # 4. Obtener esquemas de herramientas autorizadas por los skills activos
        herramientas_schemas = self.registry.obtener_herramientas(skills_activos)
        herramientas_permitidas = {
            h["function"]["name"] for h in herramientas_schemas
        }

        # 5. Construir prompt del sistema y cargar historial de conversación
        prompt_sistema = self.construir_prompt_sistema(
            skills=skills_activos,
            contexto_verificacion=ctx_verificacion,
            contexto_propuesta=ctx_propuesta,
        )

        mensajes_completos = [{"role": "system", "content": prompt_sistema}]
        mensajes_completos.extend(self.recuperar_historial_mensajes(limite=6))

        # 6. Ejecutar ciclo de Groq con orquestación, herramientas y salvaguardas
        respuesta_final = self.ejecutar_ciclo(
            mensaje_cliente=mensaje_limpio,
            mensajes_contexto=mensajes_completos,
            herramientas=herramientas_schemas,
            herramientas_permitidas=herramientas_permitidas,
            tiene_propuesta_activa=tiene_propuesta,
            items_pendientes=items_pendientes,
            correo_verificado=correo_verificado,
        )

        # 7. Persistir la respuesta final del agente
        Mensaje.objects.create(
            conversacion=self.conversacion,
            tipo="agente",
            contenido=respuesta_final,
        )

        return respuesta_final

