document.addEventListener("DOMContentLoaded", function () {
    const boton = document.getElementById("boton-chat");
    const ventana = document.getElementById("ventana-chat");
    const cerrar = document.getElementById("cerrar-chat");
    const finalizar = document.getElementById("finalizar-chat");
    const mensajes = document.getElementById("chat-mensajes");
    const formulario = document.getElementById("formulario-chat");
    const entrada = document.getElementById("entrada-chat");
    const enviar = document.getElementById("enviar-chat");

    if (!boton || !ventana || !formulario) {
        return;
    }

    let conversacionId = null;
    let conversacionIdentificador = null;
    let iniciando = false;

    function agregarMensaje(texto, tipo) {
        const elemento = document.createElement("div");
        elemento.className = "chat-mensaje chat-" + tipo;

        // Normalizar posibles barras invertidas del Markdown.
        const contenido = String(texto).replace(
            /\\([[\]()])/g,
            "$1"
        );

        // Detectar enlaces Markdown de descarga de presupuestos.
        const patron = /\[([^\]]+)\]\((\/chat\/presupuestos\/\d+\/pdf\/)\)/g;

        let posicion = 0;
        let coincidencia;

        while ((coincidencia = patron.exec(contenido)) !== null) {

            // Agregar el texto anterior al enlace.
            elemento.appendChild(
                document.createTextNode(
                    contenido.substring(posicion, coincidencia.index)
                )
            );

            // Crear un enlace seguro.
            const enlace = document.createElement("a");
            enlace.textContent = coincidencia[1];
            enlace.href = coincidencia[2];

            elemento.appendChild(enlace);

            posicion = patron.lastIndex;
        }

        // Agregar el texto restante.
        elemento.appendChild(
            document.createTextNode(
                contenido.substring(posicion)
            )
        );

        mensajes.appendChild(elemento);
        mensajes.scrollTop = mensajes.scrollHeight;
    }

    async function iniciarChat() {
        if (conversacionId || iniciando) return;

        iniciando = true;

        try {
            const respuesta = await fetch("/chat/iniciar/");

            if (!respuesta.ok) {
                throw new Error("No se pudo iniciar el chat.");
            }

            const datos = await respuesta.json();
            conversacionId = datos.conversacion_id;
            conversacionIdentificador = datos.identificador;

            mensajes.innerHTML = "";

            const historial = datos.historial || datos.mensajes || [];

            if (historial.length > 0) {
                historial.forEach(function (mensaje) {
                    agregarMensaje(
                        mensaje.contenido,
                        mensaje.tipo
                    );
                });
            } else if (datos.mensaje) {
                agregarMensaje(datos.mensaje, "agente");
            }

        } catch (error) {
            agregarMensaje(
                "No pudimos conectar con el asistente. Intentá nuevamente.",
                "agente"
            );
        } finally {
            iniciando = false;
        }
    }

    // Si el chat estaba abierto antes de recargar o navegar, restaurar su estado
    if (sessionStorage.getItem("chat_abierto") === "true") {
        ventana.classList.add("abierto");
        iniciarChat();
    }

    boton.addEventListener("click", async function () {
        ventana.classList.add("abierto");
        sessionStorage.setItem("chat_abierto", "true");
        await iniciarChat();
        entrada.focus();
    });

    cerrar.addEventListener("click", function () {
        ventana.classList.remove("abierto");
        sessionStorage.setItem("chat_abierto", "false");
    });

    if (finalizar) {
        finalizar.addEventListener("click", async function () {
            try {
                const csrfInput = formulario.querySelector("[name=csrfmiddlewaretoken]");
                const token = csrfInput ? csrfInput.value : "";
                await fetch("/chat/cerrar/", {
                    method: "POST",
                    headers: {
                        "Content-Type": "application/json",
                        "X-CSRFToken": token
                    }
                });

                conversacionId = null;
                conversacionIdentificador = null;
                mensajes.innerHTML = "";
                await iniciarChat();
            } catch (error) {
                console.error("Error al finalizar conversación:", error);
            }
        });
    }

    formulario.addEventListener("submit", async function (evento) {
        evento.preventDefault();

        const mensaje = entrada.value.trim();

        if (!mensaje || !conversacionId) return;

        agregarMensaje(mensaje, "cliente");
        entrada.value = "";
        enviar.disabled = true;

        try {
            const respuesta = await fetch("/chat/enviar/", {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    "X-CSRFToken": formulario.querySelector(
                        "[name=csrfmiddlewaretoken]"
                    ).value
                },
                body: JSON.stringify({
                    mensaje: mensaje,
                    conversacion_id: conversacionId,
                    identificador: conversacionIdentificador
                })
            });

            const datos = await respuesta.json();

            if (!respuesta.ok) {
                throw new Error(
                    datos.error || "No se pudo enviar el mensaje."
                );
            }

            agregarMensaje(datos.respuesta, "agente");

            if (datos.conversacion_cerrada) {
                conversacionId = null;
                conversacionIdentificador = null;
                sessionStorage.removeItem("chat_abierto");
            }

        } catch (error) {
            agregarMensaje(
                error.message || "Ocurrió un error. Intentá nuevamente.",
                "agente"
            );
        } finally {
            enviar.disabled = false;
            entrada.focus();
        }
    });
});
