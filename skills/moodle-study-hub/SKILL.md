---
name: moodle-study-hub
description: >-
  Centro de productividad académica en Moodle: radar de vencimientos urgentes, simulador de notas ("qué necesito sacar"), descarga organizada de apuntes, resumen de foros/anuncios, cuestionarios y notificaciones. Úsala cuando el usuario pida un resumen general de su semana, calcular notas, bajar materiales o revisar avisos de profesores.
---

# Centro Académico Moodle (Radar, Notas, Materiales y Foros)

Usa esta skill para sacar el máximo provecho más allá de tareas y calendarios.

## Flujos disponibles

1. **Radar de vencimientos y resumen semanal**:
   - Llama a `moodle_upcoming_deadlines` (`days_ahead: 14`) para clasificar entregas y cuestionarios por urgencia (`OVERDUE`, `TODAY`, `NEXT_3_DAYS`, `THIS_WEEK`, `UPCOMING`).
   - Complementa con `moodle_get_notifications_and_messages` y `moodle_list_forums_and_announcements` para detectar cambios de última hora publicados por profesores.
   - Si el usuario quiere recibir este resumen automáticamente cada mañana o semana, sugiérele usar el comando `/schedule`.

2. **Simulador de calificaciones ("¿Qué nota necesito?")**:
   - Llama a `moodle_get_grades` (sin `course_id` para vista global o con `course_id` para detalle).
   - Llama a `moodle_simulate_grade` con `course_id` y `target_percentage` (ej. `70` o `85`) para calcular el promedio ponderado actual y el puntaje exacto requerido en las evaluaciones faltantes.

3. **Sincronización y búsqueda de materiales**:
   - Para buscar un tema o PDF puntual en todos los cursos, usa `moodle_search_course_materials`.
   - Para descargar apuntes/diapositivas ordenados por sección, usa `moodle_download_resource` indicando `course_id` y `destination_dir`.

4. **Cuestionarios y progreso del curso**:
   - Usa `moodle_list_quizzes` para ver ventanas de apertura/cierre e intentos restantes.
   - Usa `moodle_get_course_completion` para revisar el porcentaje de actividades completadas en un curso.
