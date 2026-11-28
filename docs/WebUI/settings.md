# Ajustes de la WebUI

Una página vertical utiliza el scroll principal. Escritorio muestra etiqueta a
la izquierda y controles/ayuda a la derecha; móvil usa una columna. Se conservan
colores morado/amarillo, logos de integraciones y atribución TVDB vía Sonarr.

La barra superior contiene ajustes avanzados, estado de cambios y **Guardar
cambios**. Los accesos a General, Sonarr, Radarr, qBittorrent, IA e Imágenes
mueven a la sección, sin formularios ni scrolls anidados.

## Persistencia

`static/js/views/settings.js` conserva en RAM el último estado confirmado de cada
bloque. No utiliza storage del navegador ni serializa secretos fuera del envío
local autenticado. Editar controles o switches no autoguarda; revertir al valor
confirmado elimina su marca de pendiente.

Guardar solo envía bloques modificados, secuencialmente a sus endpoints locales.
Cada acuse actualiza su bloque; un fallo conserva sus campos y permite reintentar
solo pendientes. El resumen informa guardados y errores por sección. No hay
transacción global entre endpoints. Se preservan cuotas de 0 y se rechazan límites
negativos/decimales. Respuestas tardías no borran cambios posteriores.

IA OFF permite identificación/checker deterministas. Activarla muestra aviso de
consumo, pero solo se persiste al guardar. Los perfiles son orientativos y no
prometen cuotas ni disponibilidad de modelos. Los límites siguen siendo editables.

## Límites de IA

La sección **Límites y consumo de IA** permanece visible sin activar Avanzados,
también con Ollama. El laboratorio IA incluye un acceso directo a esta sección.
Sus tres controles aceptan enteros de 0 a 2147483647:

- **RPM**: peticiones por ventana de 60 segundos.
- **TPM**: presupuesto estimado de tokens en esa ventana, con reserva conservadora
  de entrada y salida; no representa el consumo facturado por el proveedor.
- **RPD**: peticiones por día UTC, renovadas a las 00:00 UTC.

0 desactiva ese límite local. La reserva atómica de `services/ai/runtime.py` se
aplica a Ollama, OpenAI y Gemini antes de cualquier inferencia del adaptador
compartido, incluidas pruebas con prompt. Una petición que falla tras reservar
también consume presupuesto; una petición bloqueada por cuota no llama al proveedor.
Las restricciones del proveedor siguen siendo independientes.

Los límites existentes de Ollama pasan a aplicarse; no se restablecen a cero
automáticamente. Para uso local sin restricciones, guardar 0 en los tres campos.

Consumo muestra contadores estimados y la pausa local cuando el presupuesto está
agotado, con su fecha de renovación. Las lecturas normalizan ventanas vencidas sin
escribir DB. Con TPM una petición concreta puede no caber aunque el contador aún
no alcance el máximo. **Actualizar consumo** solo consulta estado local; no llama
a IA ni sobrescribe cuotas editadas. **Reiniciar contadores** requiere confirmación,
conserva límites y actualiza el consumo visible. No hay sondeo automático continuo.

## Acciones separadas

Probar Sonarr/qB utiliza el formulario sin guardar ni iniciar descargas. Registrar
indexador en Arr requiere conexión y URL interna guardadas; queda bloqueado con
cambios relevantes pendientes. Regenerar clave es independiente y se bloquea si
hay cambios pendientes. Editar prompt o reiniciar contadores conserva su acción
explícita propia; no forma parte del guardado de conexiones.

`POST /api/ui/system/radarr` guarda únicamente su conexión, sin registrar.
Una clave enmascarada solo puede reutilizarse en el mismo destino.
Los endpoints y opciones de registro Sonarr conservan su comportamiento.

## Código y pruebas

Plantilla `templates/views/config.html`, estilos `static/css/settings.css`,
controlador de guardado `static/js/views/settings.js`, acciones y perfiles
`static/js/views/config.js`.

`test_settings_polish.py` y `tests/fixtures/settings_form.cjs` cubren guardados
parciales, reintento selectivo, cuotas de 0, máscaras y respuestas concurrentes;
también comprueban controles visibles para todos los proveedores y la validación
del rango. `test_identity_runtime_m5.py` cubre bloqueo antes de HTTP, atomicidad,
renovación de ventanas/días y la proyección de estado sin escrituras;
`test_frontend_sonarr_contract.py` conserva separación de probar/registrar.
La revisión visual final en navegador debe cubrir escritorio, móvil, navegación
por teclado y legibilidad de los mensajes.
