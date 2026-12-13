---
name: moodle-calendar-sync
description: >-
  Consulta eventos del calendario de Moodle y exporta entregas, cuestionarios y eventos académicos a archivos .ics (RFC 5545 con alarmas VALARM), Markdown o CSV. Úsala cuando el usuario pida ver su calendario académico, exportar fechas a Google Calendar / Apple Calendar / Outlook o crear un cronograma.
---

# Calendario Académico y Exportación (.ics / Markdown / CSV)

## Pasos

1. **Definir rango y curso**:
   - Determina la ventana de fechas (`days_ahead`, por defecto 60 días, o `start_date` / `end_date` en ISO-8601) y si se filtra por `course_id` o incluye todos los cursos.

2. **Previsualizar eventos**:
   - Llama a `moodle_get_calendar_events` para mostrar un resumen ordenado cronológicamente (fecha, curso, tipo, título).

3. **Exportar calendario**:
   - Llama a `moodle_export_calendar`:
     - Para importar en Google Calendar, Apple Calendar, Outlook o Thunderbird, usa `format: "ics"` y configura `reminders_minutes` (por defecto `[1440, 120]`, es decir 24h y 2h antes; personaliza si el usuario pide otros recordatorios como `[4320, 1440, 60]`).
     - Para reportes o tablas de estudio, usa `format: "markdown"` o `format: "csv"`.
     - Guarda el archivo en una ruta limpia dentro del workspace activo (o en `/home/pirson/.gemini/antigravity/scratch/` si no hay workspace activo) usando `output_path`.

4. **Entrega al usuario**:
   - Devuelve el enlace clicable `file://` al archivo generado e indica brevemente cómo importarlo (ej. en Google Calendar: *Configuración -> Importar y exportar -> Seleccionar archivo .ics*).
