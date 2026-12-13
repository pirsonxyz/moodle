---
name: moodle-assignments
description: >-
  Flujo completo para consultar asignaciones/tareas de Moodle, revisar enunciados y restricciones, validar archivos locales con dry-run, subir borradores y confirmar entregas finales. Úsala siempre que el usuario pida ver tareas pendientes, revisar requisitos o subir una tarea a Moodle.
---

# Gestión y Subida de Tareas en Moodle

## Pasos

1. **Listar y localizar la tarea**:
   - Si el usuario no indicó el curso o ID, llama a `moodle_list_assignments` (usa `pending_only: true` si busca lo pendiente).
   - Una vez identificada la tarea, llama a `moodle_get_assignment_details` con `assignment_id` para leer el enunciado completo (`intro`), adjuntos del profesor (`intro_attachments`), fecha límite (`due_date`), fecha de cierre (`cutoff_date`), si requiere botón final de envío (`requires_submit_button`) y restricciones (`max_files`, `max_bytes`, `allowed_filetypes_raw`, `onlinetext_enabled`).

2. **Preparar y validar antes de subir**:
   - Verifica que los archivos locales existan y estén compilados o completos (por ejemplo, si el usuario tiene un proyecto LaTeX/Markdown/código, revisa que el entregable final sea el solicitado).
   - Si el usuario quiere comprobar si cumple la consigna, puedes delegar la revisión comparativa al subagente `moodle-academic-assistant` pasándole el enunciado y las rutas de los archivos locales.
   - Ejecuta **siempre primero** `moodle_submit_assignment` con `dry_run: true` para validar extensiones, cantidad de archivos y límite de peso sin modificar Moodle.

3. **Subir como borrador o entregar definitivamente**:
   - **Solo guardar borrador**: llama a `moodle_submit_assignment` con `finalize: false` (sube los archivos a `upload.php` y ejecuta `mod_assign_save_submission`).
   - **Entrega definitiva (`finalize: true`)**:
     - Muestra al usuario un resumen claro: curso, nombre de la tarea, fecha límite, archivos exactos a subir (con peso) o texto en línea, y advierte si bloqueará la entrega para calificación.
     - Solo tras confirmación explícita del usuario, llama a `moodle_submit_assignment` con `finalize: true` y `confirm_submit: true` (o `moodle_finalize_submission` si el borrador ya estaba guardado).

4. **Verificar entrega**:
   - Vuelve a llamar a `moodle_get_assignment_details` para confirmar que `submission_status` y `submitted_files` reflejan la entrega actualizada.
