# Moodle Academic Suite — Plugin para Antigravity

Plugin completo de Moodle para Antigravity que integra un servidor MCP en Python puro (sin dependencias externas), skills especializadas, reglas de seguridad académica y un subagente dedicado.

## Funcionalidades principales

- **Gestión y subida de tareas**:
  - Listar asignaciones pendientes o pasadas con estado (`new`, `draft`, `submitted`, `graded`).
  - Leer consignas completas, adjuntos del profesor y retroalimentación/nota.
  - Validación previa (`dry_run`) de extensiones, cantidad de archivos y límite de bytes.
  - Subida de uno o varios archivos a `/webservice/upload.php` y envío como borrador o definitivo (`confirm_submit=true`).
- **Calendario y exportación**:
  - Consulta de eventos de calendario, entregas y cuestionarios en rangos de fechas.
  - Exportación a **`.ics` (RFC 5545)** con alarmas `VALARM` configurables (compatible con Google Calendar, Apple Calendar, Outlook y Thunderbird), además de **Markdown**, **CSV** y **JSON**.
- **Productividad académica adicional**:
  - **Radar de vencimientos (`moodle_upcoming_deadlines`)**: clasifica entregas y cuestionarios pendientes por urgencia (`OVERDUE`, `TODAY`, `NEXT_3_DAYS`, `THIS_WEEK`, `UPCOMING`).
  - **Libro de calificaciones y simulador (`moodle_get_grades`, `moodle_simulate_grade`)**: calcula promedio ponderado y qué nota necesitas en lo restante para alcanzar tu meta.
  - **Sincronización y búsqueda de materiales (`moodle_search_course_materials`, `moodle_download_resource`)**: busca y descarga apuntes y PDFs organizados por sección.
  - **Cuestionarios y progreso (`moodle_list_quizzes`, `moodle_get_course_completion`)**.
  - **Foros, anuncios, notificaciones y mensajes (`moodle_list_forums_and_announcements`, `moodle_get_forum_discussion`, `moodle_post_forum_reply`, `moodle_get_notifications_and_messages`)**.
  - **Multi-perfil**: soporta múltiples campus/universidades guardados con permisos `0600` en `~/.config/moodle-antigravity/config.json`.

## Configuración inicial

### Opción 1: Script seguro en terminal (recomendado si usas usuario y contraseña)

```bash
python3 ~/.gemini/config/plugins/moodle/skills/moodle-setup/scripts/setup_profile.py --profile default
```

### Opción 2: Token directo desde el chat

Pide a Antigravity: *"Configura mi perfil de Moodle con URL `https://tu-campus.edu` y token `TU_TOKEN`"* (usa `moodle_configure_profile`).

### Opción 3: Variables de entorno

Define `MOODLE_URL` y `MOODLE_TOKEN` en tu entorno o en `mcp_config.json`.
