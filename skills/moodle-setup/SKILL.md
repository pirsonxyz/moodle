---
name: moodle-setup
description: >-
  Configura y verifica la conexión con una o varias instancias de Moodle (URL, token de Web Services o login seguro en terminal) y diagnostica qué APIs están habilitadas. Úsala cuando el usuario quiera conectar su Moodle por primera vez, añadir otra universidad/perfil o resolver errores de permisos/token.
---

# Configuración y Diagnóstico de Moodle

Usa esta skill cuando el usuario necesite conectar su cuenta de Moodle, cambiar entre perfiles (ej. `grado`, `posgrado`, `laboratorio`) o verificar qué funciones Web Service tiene habilitadas su campus.

## Pasos

1. **Revisar estado actual**:
   - Llama a `moodle_list_profiles` para ver si ya hay perfiles configurados o variables de entorno (`MOODLE_URL`, `MOODLE_TOKEN`).
   - Si ya existe un perfil, ejecuta `moodle_test_connection` para comprobar conectividad y obtener la matriz de capacidades (`core`, `assignments`, `calendar`, `grades`, `quizzes`, `forums`, `completion`, `notifications`).

2. **Cómo obtener el token en Moodle (instrucciones para el usuario)**:
   - Opción A (desde la web de Moodle): *Perfil / Preferencias -> Claves de seguridad (Security keys)* -> copiar el token de **Moodle mobile web service** (si está habilitado en el sitio).
   - Opción B (terminal segura, recomendada si usa usuario/contraseña): indicar al usuario que ejecute en su terminal el script incluido [setup_profile.py](./scripts/setup_profile.py) para no exponer su contraseña en el chat:
     ```bash
     python3 ~/.gemini/config/plugins/moodle/skills/moodle-setup/scripts/setup_profile.py --profile default
     ```
   - Opción C (directo si el usuario ya pega un token): llamar a `moodle_configure_profile` con `profile_name`, `base_url` y `token`.

3. **Diagnóstico de capacidades**:
   - Tras `moodle_test_connection`, si alguna función aparece como `false` en `capabilities` (por ejemplo `mod_assign_save_submission` o `gradereport_user_get_grade_items`), explícale al usuario qué módulo no está expuesto por el administrador de su Moodle y qué funciones sí están disponibles.
