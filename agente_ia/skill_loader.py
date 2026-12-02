"""
Cargador y selector dinámico de Agent Skills para el agente de IA.
Lee y analiza los archivos SKILL.md de la carpeta agente_ia/skills/
y selecciona los skills pertinentes según la intención del cliente y el contexto.
"""

import os
import re
from dataclasses import dataclass, field
from typing import Dict, List, Set, Optional, Any
from pathlib import Path


@dataclass
class Skill:
    name: str
    description: str
    version: str = "1.0.0"
    tools: List[str] = field(default_factory=list)
    intents: List[str] = field(default_factory=list)
    content: str = ""

    def get_prompt_instructions(self) -> str:
        """
        Devuelve el contenido markdown del skill sin el frontmatter.
        """
        return self.content.strip()


# Declaración de esquemas JSON de las 9 herramientas de Django disponibles para Groq
HERRAMIENTAS_ESQUEMAS: Dict[str, Dict[str, Any]] = {
    "consultar_catalogo": {
        "type": "function",
        "function": {
            "name": "consultar_catalogo",
            "description": "Busca prendas reales disponibles en la tienda, incluyendo sus talles, colores y stock por variante.",
            "parameters": {
                "type": "object",
                "properties": {
                    "termino": {
                        "type": "string",
                        "description": "Nombre o categoría de la prenda (ej: 'campera', 'remera aeris').",
                    },
                    "talle": {
                        "type": "string",
                        "description": "Talle específico consultado (ej: 'S', 'M', 'L', 'XL'). Opcional.",
                    },
                    "color": {
                        "type": "string",
                        "description": "Color específico consultado (ej: 'Azul', 'Negro'). Opcional.",
                    },
                },
                "required": ["termino"],
                "additionalProperties": False,
            },
        },
    },
    "preparar_presupuesto": {
        "type": "function",
        "function": {
            "name": "preparar_presupuesto",
            "description": (
                "Prepara una propuesta de presupuesto pendiente cuando el cliente "
                "solicita un presupuesto. Primero consulta el catálogo y utiliza "
                "los identificadores reales de las prendas y sus talles o variantes."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "items": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "prenda_id": {"type": "integer", "description": "ID numérico de la prenda."},
                                "cantidad": {"type": "integer", "description": "Cantidad de unidades."},
                                "talle": {"type": "string", "description": "Talle elegido (ej: S, M, L, XL)."},
                                "color": {"type": "string", "description": "Color de la variante si aplica."},
                                "variante_id": {"type": "integer", "description": "ID de la variante específica si se conoce."},
                            },
                            "required": ["prenda_id", "cantidad"],
                            "additionalProperties": False,
                        },
                    },
                    "observaciones": {"type": "string"},
                },
                "required": ["items"],
                "additionalProperties": False,
            },
        },
    },
    "modificar_presupuesto": {
        "type": "function",
        "function": {
            "name": "modificar_presupuesto",
            "description": (
                "Modifica una propuesta de presupuesto que ya está pendiente. "
                "Permite cambiar cantidades, cambiar talle (nuevo_talle), agregar o "
                "quitar variantes o productos sin afectar al resto."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "items": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "prenda_id": {"type": "integer", "description": "ID numérico de la prenda."},
                                "cantidad": {"type": "integer", "description": "Nueva cantidad o 0 para quitar."},
                                "talle": {"type": "string", "description": "Talle actual del item a modificar."},
                                "nuevo_talle": {"type": "string", "description": "Nuevo talle al que se desea cambiar."},
                                "variante_id": {"type": "integer", "description": "ID de la variante."},
                                "accion": {"type": "string", "description": "Acción ('quitar' para eliminar)."},
                            },
                            "required": ["prenda_id"],
                            "additionalProperties": False,
                        },
                    },
                    "observaciones": {"type": "string"},
                },
                "required": ["items"],
                "additionalProperties": False,
            },
        },
    },
    "guardar_datos_cliente": {
        "type": "function",
        "function": {
            "name": "guardar_datos_cliente",
            "description": (
                "Guarda el nombre y el correo electrónico del cliente cuando ya "
                "fueron proporcionados durante la conversación y existe una propuesta "
                "de presupuesto pendiente."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "nombre": {"type": "string"},
                    "email": {"type": "string"},
                },
                "required": ["nombre", "email"],
                "additionalProperties": False,
            },
        },
    },
    "consultar_presupuestos_anteriores": {
        "type": "function",
        "function": {
            "name": "consultar_presupuestos_anteriores",
            "description": (
                "Consulta todos los presupuestos anteriores asociados al correo "
                "electrónico verificado del cliente. Se utiliza cuando el cliente "
                "solicita consultar o ver su historial de presupuestos, o cuando "
                "desea modificar un presupuesto anterior pero todavía no indicó qué "
                "número de presupuesto desea modificar."
            ),
            "parameters": {
                "type": "object",
                "properties": {},
                "required": [],
                "additionalProperties": False,
            },
        },
    },
    "preparar_modificacion_presupuesto_anterior": {
        "type": "function",
        "function": {
            "name": "preparar_modificacion_presupuesto_anterior",
            "description": (
                "Prepara una nueva propuesta basada en un presupuesto anterior "
                "del cliente cuando solicita modificarlo o cuando indica/selecciona "
                "el número o ID de presupuesto a modificar. Recibe el ID numérico "
                "real (entero) del presupuesto en la base de datos. Verifica que "
                "el correo esté verificado y que el presupuesto pertenezca a ese "
                "correo. Prepara la propuesta con precios y stock actuales. No "
                "modifica el presupuesto original, no crea una compra ni descuenta stock."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "presupuesto_id": {
                        "type": "integer",
                        "description": "ID numérico real del presupuesto anterior en la base de datos.",
                    },
                },
                "required": ["presupuesto_id"],
                "additionalProperties": False,
            },
        },
    },
    "solicitar_codigo_verificacion": {
        "type": "function",
        "function": {
            "name": "solicitar_codigo_verificacion",
            "description": (
                "Solicita un código de verificación por correo cuando el cliente "
                "quiere consultar sus presupuestos anteriores y todavía no verificó "
                "su identidad. Solo enviará un código si el correo está asociado a "
                "al menos un presupuesto existente en la tienda."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "email": {
                        "type": "string",
                        "description": "Correo electrónico del cliente.",
                    },
                },
                "required": ["email"],
                "additionalProperties": False,
            },
        },
    },
    "verificar_codigo_verificacion": {
        "type": "function",
        "function": {
            "name": "verificar_codigo_verificacion",
            "description": (
                "Verifica el código de seis dígitos que el cliente recibió por "
                "correo. Se utiliza después de que el cliente proporciona el código."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "email": {"type": "string"},
                    "codigo": {"type": "string"},
                },
                "required": ["email", "codigo"],
                "additionalProperties": False,
            },
        },
    },
    "obtener_pdf_presupuesto": {
        "type": "function",
        "function": {
            "name": "obtener_pdf_presupuesto",
            "description": (
                "Obtiene el enlace de descarga en PDF de un presupuesto anterior "
                "del cliente. Utiliza esta herramienta cuando el cliente solicite "
                "descargar, obtener o ver un presupuesto en PDF. Debe utilizar el "
                "ID numérico real del presupuesto, obtenido previamente del historial "
                "de presupuestos. No inventes ni supongas identificadores."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "presupuesto_id": {
                        "type": "integer",
                        "description": "ID numérico real del presupuesto.",
                    },
                },
                "required": ["presupuesto_id"],
                "additionalProperties": False,
            },
        },
    },
    "consultar_propuesta_actual": {
        "type": "function",
        "function": {
            "name": "consultar_propuesta_actual",
            "description": (
                "Consulta y muestra la propuesta de presupuesto que se está armando "
                "actualmente en la conversación activa. Devuelve los productos, cantidades, "
                "precios unitarios, subtotales y el total actual. No requiere verificación "
                "de correo electrónico."
            ),
            "parameters": {
                "type": "object",
                "properties": {},
                "required": [],
                "additionalProperties": False,
            },
        },
    },
}


def parsear_skill_md(ruta_archivo: Path) -> Optional[Skill]:
    """
    Parsea un archivo SKILL.md extrayendo el frontmatter YAML y el cuerpo markdown
    sin dependencias de librerías externas.
    """
    if not ruta_archivo.is_file():
        return None

    try:
        texto = ruta_archivo.read_text(encoding="utf-8")
    except Exception:
        return None

    partes = re.split(r"^---\s*$", texto, flags=re.MULTILINE)
    if len(partes) < 3:
        # No contiene frontmatter delimitado por ---
        return Skill(
            name=ruta_archivo.parent.name,
            description="Skill sin metadata",
            content=texto,
        )

    frontmatter_raw = partes[1]
    cuerpo = "---".join(partes[2:]).strip()

    datos: Dict[str, Any] = {"tools": [], "intents": []}
    lista_actual = None

    for linea in frontmatter_raw.splitlines():
        linea_str = linea.strip()
        if not linea_str or linea_str.startswith("#"):
            continue

        if linea_str.startswith("-") and lista_actual:
            item = linea_str.lstrip("-").strip()
            datos[lista_actual].append(item)
            continue

        if ":" in linea_str:
            clave, valor = linea_str.split(":", 1)
            clave = clave.strip()
            valor = valor.strip()
            if not valor:
                lista_actual = clave
                if clave not in datos:
                    datos[clave] = []
            else:
                lista_actual = None
                datos[clave] = valor

    return Skill(
        name=datos.get("name", ruta_archivo.parent.name),
        description=datos.get("description", ""),
        version=datos.get("version", "1.0.0"),
        tools=datos.get("tools", []),
        intents=datos.get("intents", []),
        content=cuerpo,
    )


class SkillRegistry:
    """
    Registro y caché de skills disponibles en el sistema.
    """
    def __init__(self, skills_dir: Optional[Path] = None):
        if skills_dir is None:
            skills_dir = Path(__file__).resolve().parent / "skills"
        self.skills_dir = skills_dir
        self._skills: Dict[str, Skill] = {}
        self.recargar()

    def recargar(self):
        """Descubre y carga todos los SKILL.md presentes en skills_dir."""
        self._skills.clear()
        if not self.skills_dir.exists():
            return

        for subdir in self.skills_dir.iterdir():
            if subdir.is_dir():
                skill_file = subdir / "SKILL.md"
                if skill_file.exists():
                    skill = parsear_skill_md(skill_file)
                    if skill:
                        self._skills[skill.name] = skill

    def obtener_skill(self, nombre: str) -> Optional[Skill]:
        return self._skills.get(nombre)

    def listar_skills(self) -> List[Skill]:
        return list(self._skills.values())

    def obtener_herramientas(self, skills: List[Skill]) -> List[Dict[str, Any]]:
        """
        Retorna la lista de declaraciones de herramientas requeridas por los skills provistos.
        Evita duplicados preservando el orden.
        """
        nombres_herramientas: Set[str] = set()
        for s in skills:
            for t in s.tools:
                nombres_herramientas.add(t)

        herramientas: List[Dict[str, Any]] = []
        for nombre in nombres_herramientas:
            if nombre in HERRAMIENTAS_ESQUEMAS:
                herramientas.append(HERRAMIENTAS_ESQUEMAS[nombre])

        return herramientas


# Instancia global del registro de skills
registro_skills = SkillRegistry()


class SkillSelector:
    """
    Selector híbrido de skills basado en análisis de intenciones del mensaje,
    palabras clave y estado contextual de la conversación en Django.
    """
    def __init__(self, registry: Optional[SkillRegistry] = None):
        self.registry = registry or registro_skills

    def seleccionar_skills(
        self,
        mensaje: str,
        tiene_propuesta_activa: bool = False,
        correo_verificado: bool = False,
        presupuesto_original_id: Optional[int] = None,
        tiene_solicitud_pendiente: bool = False,
    ) -> List[Skill]:
        """
        Determina qué skills deben activarse para la interacción actual.
        Puede seleccionar más de un skill (ej: catalogo + gestion-presupuestos).
        """
        msg_norm = mensaje.lower().strip()
        skills_seleccionados: Dict[str, Skill] = {}

        # Detección de negación explícita de modificación (ej. "no quiero modificar, solo quiero ver mi presupuesto")
        es_negacion_modificacion = bool(
            re.search(
                r"\b(?:no\s+(?:quiero|deseo|voy\s+a)\s+(?:modificar|modificiar|cambiar|editar)|"
                r"no\s+(?:modificar|modificiar|cambiar|editar)|"
                r"sin\s+(?:modificar|modificiar|cambiar|editar)|"
                r"no\s+es\s+(?:para\s+)?(?:modificar|cambiar)|"
                r"tampoco\s+(?:quiero\s+)?(?:modificar|cambiar))\b",
                msg_norm,
            )
        )

        # Detección de referencia explícita a la propuesta actual / en curso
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
            re.search(p, msg_norm) for p in patrones_propuesta_actual
        )

        es_referencia_historial = (
            any(ph in msg_norm for ph in ("anterior", "anteriores", "previo", "previos", "pasado", "pasados", "historial", "que hice", "mes pasado", "semana pasada"))
            or "mis presupuestos" in msg_norm
        )

        es_negacion_historial = bool(
            re.search(r"\bno\s+(?:quiero|deseo|busco)\s+(?:los\s+)?(?:presupuestos?\s+)?(?:anteriores?|previos?|historial)\b", msg_norm)
            or re.search(r"\bno\s+(?:los\s+)?(?:anteriores?|previos?)\b", msg_norm)
        )

        es_consulta_propuesta_actual = (
            (es_referencia_actual or (
                tiene_propuesta_activa
                and any(w in msg_norm for w in ("mostra", "mostrame", "mostrar", "ver", "revisar", "consultar", "cuanto", "cuánto", "total", "llevamos"))
                and any(w in msg_norm for w in ("presupuesto", "propuesta", "llevamos", "total", "productos"))
                and not es_referencia_historial
            ))
            and not (es_referencia_historial and not es_negacion_historial)
        )

        # Detección de intención de visualización / consulta de historial de presupuestos
        patrones_consulta_historial = [
            r"\b(?:mostra|mostrame|mostranos|mostrar|ver|consultar|revisar|buscar|visualizar|listar)\b.*\b(?:presupuesto|presupuestos|historial)\b",
            r"\b(?:quiero|deseo|quisiera|podr[ií]a|podr[ií]as|puedo)\b.*\b(?:ver|consultar|revisar|buscar|mostrar)\b.*\b(?:presupuesto|presupuestos|historial)\b",
            r"\b(?:qu[eé]|cu[aá]les)\b.*\bpresupuestos?\b.*\b(?:tengo|hay|hice|existen|registrad[oa]s?)\b",
            r"\bpresupuestos?\b.*\b(?:que\s+hice|del\s+mes\s+pasado|de\s+la\s+semana\s+pasada|anteriores?|previos?|pasados?)\b",
            r"\b(?:mis?\s+presupuestos?\s+(?:anteriores?|previos?|pasados?))\b",
            r"\bhistorial\b",
        ]
        es_intencion_consulta_historial = (
            any(re.search(p, msg_norm) for p in patrones_consulta_historial)
            and not es_consulta_propuesta_actual
            and not es_negacion_historial
        )
        if es_negacion_modificacion and any(w in msg_norm for w in ("ver", "presupuesto", "historial", "mostrar")) and not es_consulta_propuesta_actual and not es_negacion_historial:
            es_intencion_consulta_historial = True

        # 1. Detección de modificación de propuesta o presupuesto anterior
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
            re.search(r"\bde\s+\d+\s+a\s+\d+\b", msg_norm)
            or re.search(r"\b(?:cambiar|cambiá|cambia|pasar|pasá|pasa|modificar|modificá|modifica|ajustar|ajustá|ajusta|aumentar|aumentá|subir|subí|reducir|reducí)\b.*\b(?:cantidad|unidades?|talle|color|\d+|camperas|remeras|pantalones|buzos)\b", msg_norm)
            or re.search(r"\b(?:poner|poné|pone|dejar|dejá|deja|aumentar|aumentá|subir|subí)\s+(?:a\s+)?(?:\d+|un|una|uno|dos|tres|cuatro|cinco)\b", msg_norm)
        )
        patron_modificacion_explicita = bool(
            re.search(
                r"\b(?:modificar|modificame|modificá|modifica|cambiar|cambiame|cambiá|cambia|editar|editame|actualizar|corregir|ajustar)\b.*?\b(?:propuesta|presupuesto|pedido|cotizaci[oó]n|cantidad|producto|prenda|talle|color)\b|"
                r"\b(?:sacar|sacame|sacá|saca|quitar|quitame|quitá|quita|eliminar|eliminá|elimina|borrar)\b.*?\b(?:producto|prenda|remera|campera|pantal[oó]n|buzo|camiseta|talle|unidad|unidades|\d+|uno|un|una)\b|"
                r"\b(?:dej[aá]|dejar|pon[eé]|poner)\b.*?\b(?:solamente|solo|unidad|unidades|\d+|talle)\b|"
                r"\b(?:agreg[aá]|agregar|sum[aá]|sumar)\b.*?\b(?:producto|prenda|remera|campera|pantal[oó]n|buzo|camiseta|otro|otra|m[aá]s|\d+|uno|una|talle)\b|"
                r"\bcambi[aá](?:r)?\s+(?:la\s+)?(?:cantidad|el\s+talle|el\s+color)\b|"
                r"\b(?:puedo|podr[ií]a|quisiera|quiero)\s+modificar\b",
                msg_norm,
            )
        )
        solicita_modificar_anterior = (
            not es_negacion_modificacion
            and any(p in msg_norm for p in ("modificar", "modificacion", "modificación", "editar", "cambiar"))
            and any(ref in msg_norm for ref in ("presupuesto", "anterior", "#", "propuesta"))
            and not es_intencion_consulta_historial
        )
        solicita_cambio_cantidad = (
            not es_negacion_modificacion
            and patron_cambio_cantidad
            and not es_intencion_consulta_historial
        )
        es_modificacion = (not es_negacion_modificacion) and (
            (tiene_propuesta_activa and not es_intencion_consulta_historial and (any(p in msg_norm for p in palabras_modificacion) or patron_cambio_cantidad))
            or solicita_modificar_anterior
            or solicita_cambio_cantidad
            or patron_modificacion_explicita
        )

        if es_modificacion:
            s_mod = self.registry.obtener_skill("modificacion-presupuestos")
            if s_mod:
                skills_seleccionados[s_mod.name] = s_mod
            # Al modificar, si el cliente desea agregar prendas nuevas, puede requerirse consultar catálogo
            s_cat = self.registry.obtener_skill("catalogo-productos")
            if s_cat:
                skills_seleccionados[s_cat.name] = s_cat

        # 2. Detección de consulta de historial o descarga de PDF
        palabras_historial = (
            "historial", "presupuestos anteriores", "mis presupuestos", "presupuesto anterior",
            "ver anteriores", "consultar anteriores", "anteriores", "previos",
        )
        palabras_pdf = ("pdf", "descargar", "descarga", "bajar")
        es_historial = (
            (es_intencion_consulta_historial or (any(ph in msg_norm for ph in palabras_historial) and not es_consulta_propuesta_actual))
            and not es_modificacion
            and not es_consulta_propuesta_actual
            and not es_negacion_historial
        )
        es_pdf = any(pp in msg_norm for pp in palabras_pdf) and any(ref in msg_norm for ref in ("presupuesto", "pdf", "#"))
        es_datos_cliente = tiene_propuesta_activa and (
            "@" in msg_norm or "me llamo" in msg_norm or "mi nombre" in msg_norm or "mi correo" in msg_norm
        )
        es_correo = bool(
            (not tiene_propuesta_activa or not es_datos_cliente) and (
                re.search(r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+", msg_norm)
                or "@" in msg_norm
                or "mi correo" in msg_norm
                or "mi email" in msg_norm
                or "mi mail" in msg_norm
                or ("correo" in msg_norm and any(w in msg_norm for w in ("reenviar", "lleg", "verific", "código", "codigo")))
            )
        )
        es_codigo = bool(
            re.search(r"\b\d{6}\b", msg_norm)
            or "código" in msg_norm or "codigo" in msg_norm
            or "reenviar" in msg_norm
        )

        if es_historial or es_pdf or es_codigo or es_correo:
            s_hist = self.registry.obtener_skill("historial-presupuestos")
            if s_hist:
                skills_seleccionados[s_hist.name] = s_hist

        # Si el cliente solicita ver/consultar la propuesta actual
        if es_consulta_propuesta_actual:
            s_gest = self.registry.obtener_skill("gestion-presupuestos")
            if s_gest:
                skills_seleccionados[s_gest.name] = s_gest
            if tiene_propuesta_activa:
                s_mod = self.registry.obtener_skill("modificacion-presupuestos")
                if s_mod:
                    skills_seleccionados[s_mod.name] = s_mod

        # 3. Detección de armado o cotización de presupuestos nuevos
        palabras_presupuesto = (
            "presupuesto", "cotizar", "cotizacion", "cotización", "armar presupuesto",
            "armame un presupuesto", "armame el presupuesto", "hacer un presupuesto",
            "haceme un presupuesto", "preparar presupuesto", "preparame un presupuesto",
            "armame la propuesta", "armar la propuesta", "armalo", "armamelo", "preparamelo",
            "precio por", "cuánto me saldría", "cuanto me saldria", "presupuestar",
        )

        # Reconocer solicitudes directas de productos y cantidades (ej: "quiero 2 camperas...", "necesito 3 remeras", "me llevo 2 buzos")
        patron_solicitud_cantidades = bool(
            re.search(
                r"\b(?:quiero|quisiera|necesito|me\s+llevo|llevo|llevar[ií]a|dame|separame|apartame|armame|haceme|preparame|anotame|comprar|compro|cotizame|cotizar|presupuestar)\b.*?"
                r"(?:\b\d+\b|\b(?:dos|tres|cuatro|cinco|seis|siete|ocho|nueve|diez)\b)\s*"
                r"(?:de\s+)?(?:camperas?|remeras?|pantalones?|buzos?|camisetas?|prendas?|unidades?|art[ií]culos?|nike|jordan|adidas|topper|ansilta|[a-zA-Z]+)",
                msg_norm,
            )
            and any(
                item in msg_norm
                for item in (
                    "campera", "camperas", "remera", "remeras", "pantalon", "pantalones",
                    "buzo", "buzos", "camiseta", "camisetas", "prenda", "prendas",
                    "nike", "jordan", "adidas", "topper", "ansilta", "piuquen",
                    "crux", "aconcagua", "pampa", "prissa", "brio", "slalom",
                    "neyun", "nazca", "lef", "aeris",
                )
            )
        )

        es_gestion_presupuesto = (
            (any(pp in msg_norm for pp in palabras_presupuesto) or patron_solicitud_cantidades)
            and not es_modificacion
            and not es_historial
            and not es_pdf
        )

        # Si el cliente proporciona datos personales (nombre o correo) con propuesta pendiente
        es_datos_cliente = tiene_propuesta_activa and (
            "@" in msg_norm or "me llamo" in msg_norm or "mi nombre" in msg_norm or "mi correo" in msg_norm
        )

        if es_gestion_presupuesto or es_datos_cliente or tiene_solicitud_pendiente:
            s_gest = self.registry.obtener_skill("gestion-presupuestos")
            if s_gest:
                skills_seleccionados[s_gest.name] = s_gest
            s_cat = self.registry.obtener_skill("catalogo-productos")
            if s_cat:
                skills_seleccionados[s_cat.name] = s_cat
            if tiene_propuesta_activa and tiene_solicitud_pendiente:
                s_mod = self.registry.obtener_skill("modificacion-presupuestos")
                if s_mod:
                    skills_seleccionados[s_mod.name] = s_mod

        # 4. Detección de consulta de catálogo / prendas / precios
        palabras_catalogo = (
            "catalogo", "catálogo", "prenda", "prendas", "ropa", "precio", "precios",
            "stock", "disponible", "disponibilidad", "remera", "remeras", "campera",
            "camperas", "pantalon", "pantalones", "buzo", "buzos", "talle", "talles",
            "color", "colores", "modelos", "que tenes", "qué tenés", "que tienen",
        )
        if any(pc in msg_norm for pc in palabras_catalogo) and "catalogo-productos" not in skills_seleccionados:
            s_cat = self.registry.obtener_skill("catalogo-productos")
            if s_cat:
                skills_seleccionados[s_cat.name] = s_cat

        # 5. Detección de atención al cliente / dudas generales / pagos / envíos / saludos
        palabras_atencion = (
            "hola", "buen dia", "buenos dias", "buenas tardes", "buenas noches",
            "pago", "pagos", "mercado pago", "tarjeta", "tarjetas", "efectivo",
            "envio", "envios", "envíos", "entrega", "retirar", "local", "horarios",
            "como compro", "cómo compro", "checkout", "carrito", "ayuda", "gracias",
        )
        if any(pa in msg_norm for pa in palabras_atencion):
            s_aten = self.registry.obtener_skill("atencion-cliente")
            if s_aten:
                skills_seleccionados[s_aten.name] = s_aten

        # Fallback: si no se detectó ningún skill específico, proveer atención al cliente y catálogo
        if not skills_seleccionados:
            s_aten = self.registry.obtener_skill("atencion-cliente")
            if s_aten:
                skills_seleccionados[s_aten.name] = s_aten
            s_cat = self.registry.obtener_skill("catalogo-productos")
            if s_cat:
                skills_seleccionados[s_cat.name] = s_cat

        return list(skills_seleccionados.values())
