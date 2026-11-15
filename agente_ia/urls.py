from django.urls import path

from . import views


app_name = "agente_ia"

urlpatterns = [
    path(
        "iniciar/",
        views.iniciar_chat,
        name="iniciar_chat",
    ),
    path(
        "enviar/",
        views.enviar_mensaje,
        name="enviar_mensaje",
    ),
    path(
        "cerrar/",
        views.cerrar_chat,
        name="cerrar_chat",
    ),

    path(    
        "presupuestos/<int:presupuesto_id>/pdf/",
        views.descargar_presupuesto_pdf,
        name="descargar_presupuesto_pdf",
    ),
]