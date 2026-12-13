# Reglas del Plugin Moodle

- **Seguridad de credenciales**: Nunca imprimas, registres ni pegues tokens (`MOODLE_TOKEN`), contraseñas ni el contenido crudo de `~/.config/moodle-antigravity/config.json` en respuestas o archivos del proyecto. Si el usuario necesita autenticarse con contraseña, recomienda ejecutar el script `setup_profile.py` en terminal usando `getpass` para evitar escribir contraseñas en el historial del chat.
- **Confirmación obligatoria en acciones irreversibles o públicas**:
  - Antes de finalizar una entrega (`moodle_submit_assignment` con `finalize=true` + `confirm_submit=true`, o `moodle_finalize_submission`), ejecuta primero `dry_run=true` o revisa los archivos adjuntos, muestra al usuario un resumen claro (curso, tarea, archivos, tamaño, fecha límite) y pide confirmación explícita.
  - Antes de publicar en un foro (`moodle_post_forum_reply` con `confirm_post=true`), muestra el asunto, el hilo destino y el mensaje completo para confirmar con el usuario.
- **Claridad de fechas y enlaces**:
  - Las fechas devueltas por el servidor MCP están en UTC ISO-8601; indica claramente la zona horaria o convierte a la hora local del usuario cuando presentes calendarios o vencimientos.
  - Cuando descargues recursos del curso o exportes calendarios (`.ics`, `.md`, `.csv`), proporciona enlaces clicables `file://` a los archivos generados.
- **Integridad académica**: Ayuda al estudiante a organizar entregas, validar formatos, revisar rúbricas, compilar documentos, simular calificaciones y planificar el estudio, sin suplantar evaluaciones ni falsificar autoría.
