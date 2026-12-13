#!/usr/bin/env python3
"""Interactive CLI helper to configure a Moodle profile without exposing passwords in chat."""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parents[3]
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from mcp_server.config import list_profiles, resolve_profile, upsert_profile  # noqa: E402
from mcp_server.moodle_client import MoodleAPIError, MoodleClient, obtain_token_with_credentials  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Configurar perfil de Moodle para el plugin de Antigravity.")
    parser.add_argument("--profile", default="default", help="Nombre del perfil (default: default)")
    parser.add_argument("--url", help="URL base de Moodle (ej. https://campus.miuniversidad.edu)")
    parser.add_argument("--token", help="Token de Web Services de Moodle (opcional si usas --username)")
    parser.add_argument("--username", help="Usuario Moodle para solicitar token vía /login/token.php")
    parser.add_argument("--service", default="moodle_mobile_app", help="Nombre del servicio WS (default: moodle_mobile_app)")
    parser.add_argument("--no-default", action="store_true", help="No marcar este perfil como predeterminado")
    parser.add_argument("--list", action="store_true", help="Listar perfiles configurados y salir")
    args = parser.parse_args()

    if args.list:
        info = list_profiles()
        print(f"Archivo de configuración: {info['config_path']}")
        print(f"Variables de entorno activas: {info['env_configured']}")
        for p in info["profiles"]:
            marker = "*" if p["is_default"] else " "
            print(f" {marker} {p['name']}: {p['base_url']} (token: {p['token_preview']})")
        return 0

    base_url = args.url or input("URL base de Moodle (ej. https://campus.universidad.edu): ").strip()
    token = (args.token or "").strip()

    if not token:
        username = args.username or input("Usuario Moodle (deja vacío para pegar token manual): ").strip()
        if username:
            password = getpass.getpass("Contraseña Moodle (no se guardará): ")
            try:
                auth = obtain_token_with_credentials(base_url, username, password, service=args.service)
                token = str(auth["token"])
                print("Token obtenido correctamente desde Moodle.")
            except MoodleAPIError as exc:
                print(f"Error al autenticar: {exc}", file=sys.stderr)
                return 1
        else:
            token = getpass.getpass("Pega tu Web Service Token de Moodle: ").strip()

    if not token:
        print("Error: se requiere un token válido.", file=sys.stderr)
        return 1

    path = upsert_profile(
        name=args.profile,
        base_url=base_url,
        token=token,
        set_default=not args.no_default,
    )
    print(f"Perfil '{args.profile}' guardado en {path} (permisos 0600).")

    try:
        client = MoodleClient(resolve_profile(args.profile))
        site = client.get_site_info(refresh=True)
        print(f"Conexión verificada: {site.get('sitename')} | Usuario: {site.get('fullname')} (id={site.get('userid')})")
        print(f"Funciones WS habilitadas: {len(site.get('functions', []))}")
    except MoodleAPIError as exc:
        print(f"Advertencia: perfil guardado, pero falló la verificación: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
