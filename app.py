import streamlit as st
import streamlit.components.v1 as components
import imaplib
import smtplib
import ssl
import socket
import urllib.request
import json
import secrets
import email
from email.message import EmailMessage
from email.header import decode_header
from email.utils import parsedate_to_datetime, parseaddr
from bs4 import BeautifulSoup, NavigableString
from datetime import datetime, timezone, timedelta
import concurrent.futures
import sqlite3
import hashlib
import csv
import io
import re
import html
import base64
import os

st.set_page_config(page_title="Buscador Global Parts SAS", page_icon="📩", layout="wide")

ZONA_COLOMBIA = timezone(timedelta(hours=-5))
DB_PATH = "sistema_cotizaciones.db"
CORREO_AVISO_ADMIN = "ventas3@gpesas.com"
PALETA_CORREOS = ["#2563eb", "#059669", "#7c3aed", "#ea580c", "#db2777", "#0891b2", "#4f46e5", "#b45309"]
VIP_POR_DEFECTO = "sales1@agconparts.com\nsales2@agconparts.com\nsales4@agconparts.com"
ICONO_ADMIN = "\U0001f9d1\u200d\U0001f4bb"
ICONO_USER = "\U0001f464"
MESES_ES = ["ENE", "FEB", "MAR", "ABR", "MAY", "JUN", "JUL", "AGO", "SEP", "OCT", "NOV", "DIC"]

for k_ses, v_def in [
    ("usuario_actual", None),
    ("resultados", []),
    ("ultima_ref", ""),
    ("correo_abierto", None),
    ("vista_admin", False),
    ("reset_paso", 1),
    ("reset_usr", ""),
    ("reset_cor", ""),
    ("reset_msg", ""),
]:
    if k_ses not in st.session_state:
        st.session_state[k_ses] = v_def


def recargar_dialogo():
    try:
        st.rerun(scope="fragment")
    except Exception:
        st.rerun()


def leer_secreto(clave, por_defecto=None):
    clave_low = clave.lower()
    try:
        if clave in st.secrets:
            return st.secrets[clave]
        for k, v in st.secrets.items():
            if str(k).lower() == clave_low:
                return v
            if hasattr(v, "items"):
                for sub_k, sub_v in v.items():
                    if str(sub_k).lower() == clave_low:
                        return sub_v
    except Exception:
        pass
    return por_defecto


def hash_clave(clave):
    return hashlib.sha256(clave.encode("utf-8")).hexdigest()


def hora_actual_texto():
    return datetime.now(ZONA_COLOMBIA).strftime("%d/%m/%Y %I:%M:%S %p")


def formatear_fecha_destacada(ts, fecha_respaldo=""):
    if not ts:
        return fecha_respaldo or "Sin fecha", "", "fecha-media"
    try:
        dt_msg = datetime.fromtimestamp(float(ts), ZONA_COLOMBIA)
        ahora = datetime.now(ZONA_COLOMBIA)
        dias = (ahora.date() - dt_msg.date()).days
        fecha_txt = f"{dt_msg.day:02d} {MESES_ES[dt_msg.month - 1]} {dt_msg.year}"
        hora_txt = dt_msg.strftime("%I:%M %p")

        if dias <= 0:
            etiqueta = "HOY"
            clase = "fecha-reciente"
        elif dias == 1:
            etiqueta = "AYER"
            clase = "fecha-reciente"
        elif dias <= 30:
            etiqueta = f"HACE {dias} DIAS"
            clase = "fecha-reciente"
        elif dias <= 180:
            meses = max(1, dias // 30)
            etiqueta = f"HACE {meses} MES" if meses == 1 else f"HACE {meses} MESES"
            clase = "fecha-media"
        else:
            etiqueta = f"A\u00d1O {dt_msg.year}"
            clase = "fecha-antigua"

        return f"{fecha_txt} · {hora_txt}", etiqueta, clase
    except Exception:
        return fecha_respaldo or "Sin fecha", "", "fecha-media"


def obtener_url_base_app():
    try:
        host = st.context.headers.get("Host", "")
        if host:
            proto = "http" if "localhost" in host or "127.0.0.1" in host else "https"
            return f"{proto}://{host}"
    except Exception:
        pass
    return ""


def obtener_config_global(clave, por_defecto=""):
    with sqlite3.connect(DB_PATH, timeout=15) as conn:
        fila = conn.execute("SELECT valor FROM config_global WHERE clave = ?", (clave,)).fetchone()
        return fila[0] if fila else por_defecto


def guardar_config_global(clave, valor):
    with sqlite3.connect(DB_PATH, timeout=15) as conn:
        conn.execute(
            "INSERT INTO config_global (clave, valor) VALUES (?, ?) ON CONFLICT(clave) DO UPDATE SET valor = excluded.valor",
            (clave, valor),
        )
        conn.commit()


def enmascarar_correo(correo):
    if not correo or "@" not in correo:
        return ""
    local, dom = correo.split("@", 1)
    pref = local[:2] if len(local) > 2 else local[:1]
    return f"{pref}***@{dom}"


def init_db():
    with sqlite3.connect(DB_PATH, timeout=15) as conn:
        c = conn.cursor()
        c.execute("""
            CREATE TABLE IF NOT EXISTS usuarios (
                username TEXT PRIMARY KEY,
                password_hash TEXT NOT NULL,
                nombre TEXT NOT NULL,
                rol TEXT NOT NULL,
                fondo_tipo TEXT DEFAULT 'Oscuro Ejecutivo',
                fondo_valor TEXT DEFAULT '',
                opacidad REAL DEFAULT 0.72,
                correo_usuario TEXT DEFAULT '',
                clave_visible TEXT DEFAULT ''
            )
        """)
        cols_existentes = [r[1] for r in c.execute("PRAGMA table_info(usuarios)").fetchall()]
        if "correo_usuario" not in cols_existentes:
            c.execute("ALTER TABLE usuarios ADD COLUMN correo_usuario TEXT DEFAULT ''")
        if "clave_visible" not in cols_existentes:
            c.execute("ALTER TABLE usuarios ADD COLUMN clave_visible TEXT DEFAULT ''")

        c.execute("""
            CREATE TABLE IF NOT EXISTS presencia (
                username TEXT PRIMARY KEY,
                nombre TEXT,
                ultimo_latido REAL,
                ultima_hora TEXT,
                ultima_accion TEXT
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS historial_busquedas (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fecha_hora TEXT,
                username TEXT,
                nombre TEXT,
                referencia TEXT,
                resultados_encontrados INTEGER
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS historial_envios (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fecha_hora TEXT,
                username TEXT,
                nombre TEXT,
                cuenta_origen TEXT,
                destinatario TEXT,
                asunto TEXT
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS tokens_clave (
                token TEXT PRIMARY KEY,
                codigo TEXT NOT NULL,
                username TEXT NOT NULL,
                correo_destino TEXT NOT NULL,
                expira_ts REAL NOT NULL,
                usado INTEGER DEFAULT 0
            )
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS historial_claves (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fecha_hora TEXT,
                username TEXT,
                nombre TEXT,
                correo_usuario TEXT,
                nueva_clave TEXT,
                notificado TEXT
            )
        """)
        c.execute("CREATE TABLE IF NOT EXISTS config_global (clave TEXT PRIMARY KEY, valor TEXT)")

        admin_usr = str(leer_secreto("ADMIN_USER", "juan") or "juan").strip().lower()
        admin_pwd = str(leer_secreto("ADMIN_PASS", "Juan2005") or "Juan2005").strip()
        admin_nom = str(leer_secreto("ADMIN_NOMBRE", "Juan") or "Juan").strip()
        if admin_usr in ("", "tu_usuario_jefe", "admin"):
            admin_usr, admin_pwd, admin_nom = "juan", "Juan2005", "Juan"

        c.execute("""
            DELETE FROM usuarios
            WHERE lower(username) LIKE 'correo%'
               OR lower(username) LIKE 'admin_%'
               OR lower(username) IN ('admin', 'vendedor1', 'tu_usuario_jefe', 'carlos')
        """)
        c.execute("""
            DELETE FROM presencia
            WHERE lower(username) LIKE 'correo%'
               OR lower(username) LIKE 'admin_%'
               OR lower(username) IN ('admin', 'vendedor1', 'tu_usuario_jefe', 'carlos')
        """)

        existe_adm = c.execute("SELECT username FROM usuarios WHERE username = ?", (admin_usr,)).fetchone()
        if not existe_adm:
            c.execute(
                "INSERT INTO usuarios (username, password_hash, nombre, rol, correo_usuario, clave_visible) VALUES (?, ?, ?, 'admin', '', ?)",
                (admin_usr, hash_clave(admin_pwd), admin_nom, admin_pwd),
            )

        ya_migrado = c.execute("SELECT valor FROM config_global WHERE clave = 'instalacion_gp_v8'").fetchone()
        if not ya_migrado:
            empleados_base = {
                "david": ("David", "Global48"),
                "daniela": ("Daniela", "Global48"),
                "luisa": ("Luisa", "Global48"),
                "andres": ("Andres", "Global48"),
                "camila": ("Camila", "Global48"),
            }
            try:
                emp_sec = st.secrets.get("EMPLEADOS", None)
            except Exception:
                emp_sec = None
            if emp_sec and hasattr(emp_sec, "items"):
                for u_k, p_v in emp_sec.items():
                    u_clean = str(u_k).strip().lower()
                    if not u_clean.startswith(("correo", "admin_")) and u_clean != "carlos":
                        empleados_base[u_clean] = (str(u_k).strip().capitalize(), str(p_v).strip())

            for u_login, (u_nombre, u_clave) in empleados_base.items():
                c.execute(
                    "INSERT OR IGNORE INTO usuarios (username, password_hash, nombre, rol, correo_usuario, clave_visible) VALUES (?, ?, ?, 'empleado', '', ?)",
                    (u_login, hash_clave(u_clave), u_nombre, u_clave),
                )

            usrs_con_cambio = {
                r[0].lower() for r in c.execute("SELECT DISTINCT username FROM historial_claves").fetchall() if r[0]
            }
            filas_u = c.execute("SELECT username, password_hash, clave_visible FROM usuarios").fetchall()
            for u_id, p_hash, c_vis in filas_u:
                nueva_vis = c_vis or ""
                if not nueva_vis:
                    if p_hash == hash_clave("Global48"):
                        nueva_vis = "Global48"
                    elif p_hash == hash_clave(admin_pwd):
                        nueva_vis = admin_pwd
                if u_id.lower() not in usrs_con_cambio:
                    c.execute("UPDATE usuarios SET clave_visible = ?, correo_usuario = '' WHERE username = ?", (nueva_vis, u_id))
                else:
                    c.execute("UPDATE usuarios SET clave_visible = ? WHERE username = ?", (nueva_vis, u_id))

            vip_cfg = str(leer_secreto("CORREOS_VIP", VIP_POR_DEFECTO) or VIP_POR_DEFECTO).strip()
            if "empresa.com" in vip_cfg or not vip_cfg:
                vip_cfg = VIP_POR_DEFECTO
            c.execute(
                "INSERT INTO config_global (clave, valor) VALUES ('correos_vip', ?) ON CONFLICT(clave) DO UPDATE SET valor = excluded.valor",
                (vip_cfg,),
            )
            c.execute("INSERT INTO config_global (clave, valor) VALUES ('instalacion_gp_v8', 'si')")
        conn.commit()


def registrar_actividad(username, nombre, accion=None):
    ahora_ts = datetime.now(ZONA_COLOMBIA).timestamp()
    ahora_str = hora_actual_texto()
    with sqlite3.connect(DB_PATH, timeout=15) as conn:
        fila = conn.execute("SELECT ultima_accion FROM presencia WHERE username = ?", (username,)).fetchone()
        accion_final = accion if accion else (fila[0] if fila else "En la pagina")
        conn.execute(
            """
            INSERT INTO presencia (username, nombre, ultimo_latido, ultima_hora, ultima_accion)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(username) DO UPDATE SET
                nombre = excluded.nombre,
                ultimo_latido = excluded.ultimo_latido,
                ultima_hora = excluded.ultima_hora,
                ultima_accion = excluded.ultima_accion
            """,
            (username, nombre, ahora_ts, ahora_str, accion_final),
        )
        conn.commit()


def registrar_busqueda_db(username, nombre, referencia, cantidad):
    with sqlite3.connect(DB_PATH, timeout=15) as conn:
        conn.execute(
            "INSERT INTO historial_busquedas (fecha_hora, username, nombre, referencia, resultados_encontrados) VALUES (?, ?, ?, ?, ?)",
            (hora_actual_texto(), username, nombre, referencia, cantidad),
        )
        conn.commit()


def registrar_envio_db(username, nombre, cuenta_origen, destinatario, asunto):
    with sqlite3.connect(DB_PATH, timeout=15) as conn:
        conn.execute(
            "INSERT INTO historial_envios (fecha_hora, username, nombre, cuenta_origen, destinatario, asunto) VALUES (?, ?, ?, ?, ?, ?)",
            (hora_actual_texto(), username, nombre, cuenta_origen, destinatario, asunto),
        )
        conn.commit()


def obtener_datos_usuario(username):
    with sqlite3.connect(DB_PATH, timeout=15) as conn:
        fila = conn.execute(
            "SELECT username, nombre, rol, fondo_tipo, fondo_valor, opacidad, correo_usuario, clave_visible FROM usuarios WHERE username = ?",
            (username,),
        ).fetchone()
        if not fila:
            return None
        return {
            "username": fila[0],
            "nombre": fila[1],
            "rol": fila[2],
            "fondo_tipo": fila[3],
            "fondo_valor": fila[4],
            "opacidad": fila[5],
            "correo_usuario": fila[6] or "",
            "clave_visible": fila[7] or "",
        }


init_db()


def llamar_puente_google(url_puente, payload, timeout=25):
    url_limpia = (url_puente or "").strip()
    if not url_limpia.startswith("https://script.google.com/macros/s/"):
        return False, {"error": "El enlace debe iniciar con https://script.google.com/macros/s/ y terminar en /exec"}
    try:
        datos_json = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url_limpia,
            data=datos_json,
            headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            texto = resp.read().decode("utf-8", errors="replace").strip()
        if texto.startswith("<"):
            return False, {"error": "En Google Script falta elegir 'Quien tiene acceso: Cualquier persona' en Nueva implementacion."}
        r_json = json.loads(texto)
        return bool(r_json.get("ok")), r_json
    except Exception as e:
        err_str = str(e)
        if "403" in err_str:
            err_str += " -> En Google Script entra a Implementar -> Nueva implementacion y en 'Quien tiene acceso' elige 'Cualquier persona'."
        return False, {"error": err_str}


def host_existe_en_dns(host):
    if not host:
        return False
    try:
        socket.getaddrinfo(host, None)
        return True
    except Exception:
        return False


@st.cache_data(ttl=600)
def descubrir_servidor_por_mx(dominio):
    dominio = dominio.strip().lower()
    mx_hosts = []
    try:
        url = f"https://dns.google/resolve?name={dominio}&type=MX"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=6) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        for ans in data.get("Answer", []):
            if ans.get("type") == 15:
                partes = str(ans.get("data", "")).strip().split()
                host_mx = partes[-1].rstrip(".").lower() if partes else ""
                if host_mx:
                    mx_hosts.append(host_mx)
    except Exception:
        pass

    mx_texto = " ".join(mx_hosts)
    if "google.com" in mx_texto or "googlemail.com" in mx_texto or dominio == "gpesas.com":
        return {"imap": "imap.gmail.com", "smtp": "smtp.gmail.com", "proveedor": "Google Workspace (Gmail)"}
    if "outlook.com" in mx_texto:
        return {"imap": "outlook.office365.com", "smtp": "smtp.office365.com", "proveedor": "Microsoft 365"}
    if "titan.email" in mx_texto:
        return {"imap": "imap.titan.email", "smtp": "smtp.titan.email", "proveedor": "Titan Email"}
    if "hostinger" in mx_texto:
        return {"imap": "imap.hostinger.com", "smtp": "smtp.hostinger.com", "proveedor": "Hostinger"}
    return {"imap": f"imap.{dominio}", "smtp": f"smtp.{dominio}", "proveedor": dominio}


def obtener_cuentas_configuradas():
    nombres_def = {1: "V1", 2: "V2", 3: "VA"}
    usuarios_def = {1: "Ventas@gpesas.com", 2: "ventas3@gpesas.com", 3: "ventasglobalpartssas@gmail.com"}
    cuentas = []

    for idx in range(1, 25):
        usr_sec = str(leer_secreto(f"CORREO_{idx}_USER", "") or "").strip().rstrip(".")
        pwd_sec = str(leer_secreto(f"CORREO_{idx}_PASS", "") or "").strip()
        puente_sec = str(leer_secreto(f"CORREO_{idx}_PUENTE", "") or "").strip()
        puente_db = obtener_config_global(f"puente_correo_{idx}", "").strip()
        puente_final = puente_db or puente_sec

        clave_valida = bool(pwd_sec and not pwd_sec.startswith(("PEGA_AQUI", "ESCRIBE_AQUI", "xxxx", "yyyy")))
        usr_final = usr_sec or (usuarios_def.get(idx, "") if puente_final else "")

        if usr_final and (clave_valida or puente_final):
            nom_d = nombres_def.get(idx, f"V{idx}")
            nombre = str(leer_secreto(f"CORREO_{idx}_NOMBRE", nom_d) or nom_d).strip()
            srv_cfg = str(leer_secreto(f"CORREO_{idx}_IMAP", "") or "").strip()
            dominio = usr_final.split("@")[-1].lower() if "@" in usr_final else ""
            info_mx = descubrir_servidor_por_mx(dominio) if dominio else {}

            if not srv_cfg or srv_cfg.lower() == "mail.gpesas.com" or not host_existe_en_dns(srv_cfg):
                servidor_final = info_mx.get("imap", "imap.gmail.com")
            else:
                servidor_final = srv_cfg

            col_d = PALETA_CORREOS[(idx - 1) % len(PALETA_CORREOS)]
            color = str(leer_secreto(f"CORREO_{idx}_COLOR", col_d) or col_d).strip()
            cuentas.append({
                "idx": idx,
                "nombre": nombre,
                "servidor": servidor_final,
                "smtp": info_mx.get("smtp", "smtp.gmail.com"),
                "proveedor": info_mx.get("proveedor", ""),
                "usuario": usr_final,
                "clave": pwd_sec if clave_valida else "",
                "puente_url": puente_final,
                "color": color,
            })
    return cuentas


def conectar_imap_seguro(servidor, timeout=15):
    try:
        ctx = ssl.create_default_context()
        return imaplib.IMAP4_SSL(servidor, port=993, ssl_context=ctx, timeout=timeout)
    except Exception:
        ctx_flex = ssl.create_default_context()
        ctx_flex.check_hostname = False
        ctx_flex.verify_mode = ssl.CERT_NONE
        return imaplib.IMAP4_SSL(servidor, port=993, ssl_context=ctx_flex, timeout=timeout)


def enviar_correo_unificado(cuenta_cfg, destinatarios_str, asunto, mensaje_texto, archivos_adjuntos=None, html_body=None, todas_las_cuentas=None):
    lista_dest = ", ".join([d.strip() for d in re.split(r"[,;]+", destinatarios_str) if d.strip()])
    adj_payload = []
    if archivos_adjuntos:
        for arch in archivos_adjuntos:
            adj_payload.append({
                "nombre": arch.name,
                "mime": arch.type or "application/octet-stream",
                "b64": base64.b64encode(arch.getvalue()).decode("utf-8"),
            })

    puente_usar = ""
    if cuenta_cfg and cuenta_cfg.get("puente_url"):
        puente_usar = cuenta_cfg["puente_url"]
    elif todas_las_cuentas:
        for c_alt in todas_las_cuentas:
            if c_alt.get("puente_url"):
                puente_usar = c_alt["puente_url"]
                break

    if puente_usar:
        ok_p, resp_p = llamar_puente_google(
            puente_usar,
            {
                "accion": "enviar",
                "para": lista_dest,
                "asunto": asunto,
                "mensaje": mensaje_texto,
                "htmlBody": html_body or "",
                "adjuntos": adj_payload,
            },
        )
        if ok_p:
            return True, "Correo enviado correctamente via Puente Google."
        return False, f"Error en Puente Google: {resp_p.get('error', 'Desconocido')}"

    if not cuenta_cfg or not cuenta_cfg.get("clave"):
        return False, "Falta pegar el Enlace Puente de Google en Panel Admin -> Correos y Empresa."

    msg = EmailMessage()
    msg["From"] = cuenta_cfg["usuario"]
    msg["To"] = lista_dest
    msg["Subject"] = asunto
    msg.set_content(mensaje_texto)
    if html_body:
        msg.add_alternative(html_body, subtype="html")
    if archivos_adjuntos:
        for arch in archivos_adjuntos:
            partes_m = (arch.type or "application/octet-stream").split("/", 1)
            msg.add_attachment(
                arch.getvalue(),
                maintype=partes_m[0],
                subtype=partes_m[1] if len(partes_m) > 1 else "octet-stream",
                filename=arch.name,
            )

    host_smtp = cuenta_cfg.get("smtp") or "smtp.gmail.com"
    ctx_flex = ssl.create_default_context()
    ctx_flex.check_hostname = False
    ctx_flex.verify_mode = ssl.CERT_NONE
    for puerto in [465, 587]:
        try:
            if puerto == 465:
                with smtplib.SMTP_SSL(host_smtp, 465, context=ctx_flex, timeout=12) as srv:
                    srv.login(cuenta_cfg["usuario"], cuenta_cfg["clave"])
                    srv.send_message(msg)
                return True, "Enviado."
            else:
                with smtplib.SMTP(host_smtp, 587, timeout=12) as srv:
                    srv.ehlo()
                    srv.starttls(context=ctx_flex)
                    srv.login(cuenta_cfg["usuario"], cuenta_cfg["clave"])
                    srv.send_message(msg)
                return True, "Enviado."
        except Exception:
            continue

    return False, "Activa el Puente de Google en Panel Admin -> Correos y Empresa para enviar sin bloqueos."


def diagnosticar_cuenta(cuenta_cfg):
    if cuenta_cfg.get("puente_url"):
        ok_p, datos_p = llamar_puente_google(cuenta_cfg["puente_url"], {"accion": "probar"}, timeout=15)
        if ok_p:
            cor_det = datos_p.get("correo") or cuenta_cfg["usuario"]
            return True, f"Conectado perfecto por Puente Google ({cor_det}) — Lectura y Envio listos."
        return False, f"El enlace Puente respondio error: {datos_p.get('error', '')}"

    if not cuenta_cfg.get("clave"):
        return False, "Pega el Enlace Puente de Google para esta cuenta."

    try:
        m = conectar_imap_seguro(cuenta_cfg["servidor"], timeout=10)
        m.login(cuenta_cfg["usuario"], cuenta_cfg["clave"])
        m.logout()
        return True, f"Lectura IMAP conectada ({cuenta_cfg['servidor']})."
    except Exception as e:
        return False, f"Google rechazo la clave normal ({e}). Pega el Enlace Puente de Google arriba."


def elegir_cuenta_sistema(cuentas):
    if not cuentas:
        return None
    for c in cuentas:
        if c.get("puente_url") and c["usuario"].lower() == CORREO_AVISO_ADMIN.lower():
            return c
    for c in cuentas:
        if c.get("puente_url"):
            return c
    return cuentas[0]


def consultar_estado_correo_usuario(username_in):
    u_clean = (username_in or "").strip().lower()
    if not u_clean:
        return None
    with sqlite3.connect(DB_PATH, timeout=15) as conn:
        fila = conn.execute("SELECT username, nombre, correo_usuario FROM usuarios WHERE lower(username) = ?", (u_clean,)).fetchone()
        if not fila:
            return None
        return {"username": fila[0], "nombre": fila[1], "correo": (fila[2] or "").strip().lower()}


def solicitar_codigo_cambio_clave(username_in, correo_ingresado, cuentas):
    u_clean = (username_in or "").strip().lower()
    cor_in = (correo_ingresado or "").strip().lower()
    if not u_clean:
        return False, "Escribe tu nombre de usuario."
    if not cor_in or "@" not in cor_in or "." not in cor_in.split("@")[-1]:
        return False, "Escribe un correo electronico valido."

    info_u = consultar_estado_correo_usuario(u_clean)
    if not info_u:
        return False, "Ese usuario no existe en el sistema."

    u_real = info_u["username"]
    nom_real = info_u["nombre"]
    cor_guardado = info_u["correo"]

    if cor_guardado and cor_in != cor_guardado:
        pista = enmascarar_correo(cor_guardado)
        return False, f"Ese correo no coincide con el que dejaste asignado en tu primer cambio ({pista}). Debes usar el mismo correo."

    destino_final = cor_guardado if cor_guardado else cor_in
    cuenta_envio = elegir_cuenta_sistema(cuentas)
    if not cuenta_envio:
        return False, "El administrador debe conectar primero el Puente de Correo en el Panel Admin."

    codigo = f"{secrets.randbelow(900000) + 100000}"
    token = secrets.token_urlsafe(24)
    expira = datetime.now(ZONA_COLOMBIA).timestamp() + 1800

    with sqlite3.connect(DB_PATH, timeout=15) as conn:
        conn.execute(
            "INSERT INTO tokens_clave (token, codigo, username, correo_destino, expira_ts, usado) VALUES (?, ?, ?, ?, ?, 0)",
            (token, codigo, u_real, destino_final, expira),
        )
        conn.commit()

    url_base = obtener_url_base_app()
    enlace = f"{url_base}/?reset_token={token}" if url_base else ""
    boton_html = (
        f'<p style="margin:22px 0;"><a href="{enlace}" style="background:#2563eb; color:#ffffff; padding:12px 22px; '
        f'text-decoration:none; border-radius:8px; font-weight:bold; display:inline-block;">'
        f"Restablecer mi contrasena desde aqui</a></p>"
        if enlace
        else ""
    )
    nota_fijacion = (
        f"<p style='color:#b45309; background:#fef3c7; padding:10px; border-radius:6px; font-size:13px;'>"
        f"<strong>Aviso:</strong> Al confirmar este primer cambio, el correo <strong>{html.escape(destino_final)}</strong> "
        f"quedara asignado de forma permanente a tu cuenta para futuros cambios.</p>"
        if not cor_guardado
        else ""
    )

    texto_plano = (
        f"Hola {nom_real},\n\n"
        f"Tu codigo para cambiar la contrasena en Buscador Global Parts SAS es: {codigo}\n"
        + (f"Enlace directo: {enlace}\n" if enlace else "")
        + "\nValido por 30 minutos."
    )
    html_correo = f"""
    <div style="font-family:Arial,sans-serif; max-width:520px; padding:20px; border:1px solid #e2e8f0; border-radius:12px;">
        <h2 style="color:#0f172a; margin-top:0;">Restablecer Contrasena — Global Parts SAS</h2>
        <p>Hola <strong>{html.escape(nom_real)}</strong> (usuario: <code>{html.escape(u_real)}</code>),</p>
        {nota_fijacion}
        <p>Usa este codigo de 6 digitos en la ventana donde solicitaste el cambio:</p>
        <div style="background:#f1f5f9; padding:14px; font-size:26px; font-weight:bold; letter-spacing:5px; text-align:center; border-radius:8px; color:#0f172a;">
            {codigo}
        </div>
        {boton_html}
        <p style="font-size:12px; color:#64748b; margin-top:18px;">Valido durante 30 minutos.</p>
    </div>
    """

    ok, det = enviar_correo_unificado(
        cuenta_envio,
        destino_final,
        "Codigo para restablecer tu contrasena - Global Parts SAS",
        texto_plano,
        html_body=html_correo,
        todas_las_cuentas=cuentas,
    )
    if not ok:
        return False, det
    return True, f"Enviamos el codigo de 6 digitos a {destino_final}. Ingresalo abajo para guardar tu nueva clave."


def aplicar_cambio_clave_verificado(nueva_clave, cuentas, token_url="", username_in="", codigo_in=""):
    nueva_limpia = (nueva_clave or "").strip()
    if len(nueva_limpia) < 4:
        return False, "La nueva contrasena debe tener al menos 4 caracteres."

    ahora_ts = datetime.now(ZONA_COLOMBIA).timestamp()
    with sqlite3.connect(DB_PATH, timeout=15) as conn:
        if token_url:
            fila_t = conn.execute(
                "SELECT token, username, correo_destino, expira_ts, usado FROM tokens_clave WHERE token = ?",
                (token_url.strip(),),
            ).fetchone()
        else:
            fila_t = conn.execute(
                "SELECT token, username, correo_destino, expira_ts, usado FROM tokens_clave WHERE lower(username) = ? AND codigo = ? ORDER BY expira_ts DESC LIMIT 1",
                (username_in.strip().lower(), codigo_in.strip()),
            ).fetchone()

        if not fila_t:
            return False, "El codigo de 6 digitos no es correcto. Revisalo e intenta de nuevo."
        tok_id, u_real, cor_dest, exp_ts, usado = fila_t
        if usado:
            return False, "Este codigo o enlace ya fue utilizado."
        if ahora_ts > exp_ts:
            return False, "El codigo expiro (pasaron mas de 30 minutos). Vuelve al Paso 1 para pedir otro."

        fila_u = conn.execute("SELECT nombre, correo_usuario FROM usuarios WHERE username = ?", (u_real,)).fetchone()
        nom_real = fila_u[0] if fila_u else u_real
        cor_previo = (fila_u[1] or "").strip().lower() if fila_u else ""
        cor_fijo = cor_previo if cor_previo else cor_dest.strip().lower()

        conn.execute(
            "UPDATE usuarios SET password_hash = ?, clave_visible = ?, correo_usuario = ? WHERE username = ?",
            (hash_clave(nueva_limpia), nueva_limpia, cor_fijo, u_real),
        )
        conn.execute("UPDATE tokens_clave SET usado = 1 WHERE token = ?", (tok_id,))
        conn.commit()

    estado_notif = "Sin correo activo"
    cuenta_envio = elegir_cuenta_sistema(cuentas)
    fecha_txt = hora_actual_texto()
    if cuenta_envio:
        cuerpo_aviso = (
            f"Notificacion automatica de cambio de contrasena — Buscador Global Parts SAS:\n\n"
            f"- Trabajador: {nom_real}\n"
            f"- Usuario: {u_real}\n"
            f"- Correo vinculado al usuario: {cor_fijo}\n"
            f"- Nueva contrasena guardada: {nueva_limpia}\n"
            f"- Fecha y hora: {fecha_txt}\n\n"
            f"La casilla en tu Panel Administrador ya se actualizo automaticamente."
        )
        ok_n, _ = enviar_correo_unificado(
            cuenta_envio,
            CORREO_AVISO_ADMIN,
            f"Aviso Admin: {nom_real} ({u_real}) cambio su contrasena",
            cuerpo_aviso,
            todas_las_cuentas=cuentas,
        )
        estado_notif = f"Notificado a {CORREO_AVISO_ADMIN}" if ok_n else "Guardado en panel (error envio aviso)"

    with sqlite3.connect(DB_PATH, timeout=15) as conn:
        conn.execute(
            "INSERT INTO historial_claves (fecha_hora, username, nombre, correo_usuario, nueva_clave, notificado) VALUES (?, ?, ?, ?, ?, ?)",
            (fecha_txt, u_real, nom_real, cor_fijo, nueva_limpia, estado_notif),
        )
        conn.commit()

    registrar_actividad(u_real, nom_real, "Cambio su contrasena")
    return True, f"Contrasena actualizada correctamente. El correo {cor_fijo} quedo vinculado para futuros cambios."


def mostrar_logo_empresa(ancho=250):
    logo_b64 = obtener_config_global("logo_empresa_b64", "")
    logo_mime = obtener_config_global("logo_empresa_mime", "image/png")
    if not logo_b64:
        carpeta = os.path.dirname(os.path.abspath(__file__))
        try:
            archivos = os.listdir(carpeta)
        except Exception:
            archivos = os.listdir(".")
        for archivo in archivos:
            n_min = archivo.lower()
            if n_min.startswith("logo") and n_min.endswith((".jpg", ".jpeg", ".png", ".webp")):
                ruta = os.path.join(carpeta, archivo)
                if os.path.isfile(ruta):
                    with open(ruta, "rb") as f:
                        logo_b64 = base64.b64encode(f.read()).decode()
                    logo_mime = "image/png" if n_min.endswith(".png") else ("image/webp" if n_min.endswith(".webp") else "image/jpeg")
                    break
    if logo_b64:
        st.markdown(
            f'<div style="text-align:center; margin-bottom:14px;">'
            f'<img src="data:{logo_mime};base64,{logo_b64}" style="max-width:{ancho}px; width:100%; height:auto; border-radius:10px;">'
            f"</div>",
            unsafe_allow_html=True,
        )
    else:
        st.markdown("<h1 style='text-align:center; margin-bottom:6px;'>Buscador Global Parts</h1>", unsafe_allow_html=True)


cuentas_reales = obtener_cuentas_configuradas()

token_desde_correo = st.query_params.get("reset_token", "")
if token_desde_correo:
    st.markdown(
        "<style>.stApp { background: linear-gradient(135deg, #0f172a 0%, #1e293b 100%); } h1, h2, h3, p, label { color: #f8fafc !important; }</style>",
        unsafe_allow_html=True,
    )
    _, col_tk, _ = st.columns([1.2, 1.6, 1.2])
    with col_tk:
        mostrar_logo_empresa(220)
        st.markdown("<h3 style='text-align:center;'>🔑 Crear Nueva Contrasena</h3>", unsafe_allow_html=True)
        with st.form("form_reset_link"):
            n_p1 = st.text_input("Escribe tu nueva contrasena:", type="password")
            n_p2 = st.text_input("Confirma tu nueva contrasena:", type="password")
            if st.form_submit_button("✅ Guardar Nueva Contrasena", use_container_width=True):
                if n_p1 != n_p2:
                    st.error("Las dos contrasenas no coinciden.")
                else:
                    ok_r, msg_r = aplicar_cambio_clave_verificado(n_p1, cuentas_reales, token_url=token_desde_correo)
                    if ok_r:
                        st.success(msg_r)
                    else:
                        st.error(msg_r)
        if st.button("⬅ Ir a Iniciar Sesion", use_container_width=True):
            st.query_params.clear()
            st.rerun()
    st.stop()


@st.dialog("🔑 Restablecer Contrasena")
def abrir_dialogo_cambio_clave(usuario_fijo=""):
    paso_actual = st.session_state.get("reset_paso", 1)

    if paso_actual == 1:
        st.markdown("#### Paso 1 de 2: Solicitar codigo al correo")
        info_fijo = consultar_estado_correo_usuario(usuario_fijo) if usuario_fijo else None

        if info_fijo and info_fijo["correo"]:
            pista_c = enmascarar_correo(info_fijo["correo"])
            st.info(f"🔒 **Correo vinculado activo:** Debes ingresar el mismo correo que registraste en tu primer cambio ({pista_c}).")
        else:
            st.warning(
                "⚠️ **Advertencia de primer cambio:** Si es la primera vez que restableces tu contrasena, puedes escribir **cualquier correo electronico** al que tengas acceso ahora mismo. **Ten presente:** al confirmar el cambio, ese correo quedara asignado permanentemente a tu usuario y tendras que ingresar **ese mismo correo** para cambiar tu clave en el futuro."
            )

        with st.form("form_paso_1_reset"):
            u_sol = st.text_input("Usuario:", value=usuario_fijo, disabled=bool(usuario_fijo))
            c_sol = st.text_input("Tu correo electronico:", placeholder="Escribe tu correo aqui...")
            enviar_p1 = st.form_submit_button("📨 Restablecer y enviar codigo", use_container_width=True)

            if enviar_p1:
                usr_usar = usuario_fijo if usuario_fijo else u_sol
                with st.spinner("Enviando codigo de verificacion a tu correo..."):
                    ok_s, msg_s = solicitar_codigo_cambio_clave(usr_usar, c_sol, cuentas_reales)
                if ok_s:
                    st.session_state["reset_paso"] = 2
                    st.session_state["reset_usr"] = usr_usar.strip().lower()
                    st.session_state["reset_cor"] = c_sol.strip().lower()
                    st.session_state["reset_msg"] = msg_s
                    recargar_dialogo()
                else:
                    st.error(msg_s)

    elif paso_actual == 2:
        st.markdown("#### Paso 2 de 2: Ingresar codigo y nueva contrasena")
        st.success(st.session_state.get("reset_msg", "Revisa tu correo e ingresa el codigo de 6 digitos."))

        with st.form("form_paso_2_reset"):
            cod_val = st.text_input("Codigo de 6 digitos recibido en tu correo:")
            clv_1 = st.text_input("Escribe tu nueva contrasena:", type="password")
            clv_2 = st.text_input("Repite tu nueva contrasena:", type="password")
            guardar_p2 = st.form_submit_button("✅ Confirmar y Guardar Contrasena", use_container_width=True)

            if guardar_p2:
                if clv_1 != clv_2:
                    st.error("Las dos contrasenas escritas no coinciden.")
                else:
                    ok_c, msg_c = aplicar_cambio_clave_verificado(
                        clv_1,
                        cuentas_reales,
                        username_in=st.session_state.get("reset_usr", usuario_fijo),
                        codigo_in=cod_val,
                    )
                    if ok_c:
                        st.session_state["reset_paso"] = 3
                        st.session_state["reset_msg"] = msg_c
                        recargar_dialogo()
                    else:
                        st.error(msg_c)

        if st.button("⬅ Volver al Paso 1 (Cambiar correo o reenviar)", use_container_width=True):
            st.session_state["reset_paso"] = 1
            recargar_dialogo()

    else:
        st.success(st.session_state.get("reset_msg", "Contrasena actualizada."))
        if st.button("Cerrar ventana", use_container_width=True):
            st.session_state["reset_paso"] = 1
            st.rerun()


if st.session_state["usuario_actual"] is None:
    st.markdown(
        "<style>.stApp { background: linear-gradient(135deg, #0f172a 0%, #1e293b 100%); } h1, h2, h3, p, label { color: #f8fafc !important; }</style>",
        unsafe_allow_html=True,
    )
    st.write("")
    st.write("")
    _, col_c, _ = st.columns([1.2, 1.5, 1.2])
    with col_c:
        mostrar_logo_empresa(240)
        st.markdown("<h3 style='text-align:center;'>🔐 Iniciar Sesion</h3>", unsafe_allow_html=True)
        with st.form("form_login"):
            usr_in = st.text_input("Usuario").strip().lower()
            pwd_in = st.text_input("Contrasena", type="password").strip()
            if st.form_submit_button("Ingresar", use_container_width=True):
                with sqlite3.connect(DB_PATH, timeout=15) as conn:
                    fila = conn.execute(
                        "SELECT username, password_hash, nombre FROM usuarios WHERE lower(username) = ?",
                        (usr_in,),
                    ).fetchone()
                if fila and fila[1] == hash_clave(pwd_in):
                    st.session_state["usuario_actual"] = fila[0]
                    registrar_actividad(fila[0], fila[2], "Inicio sesion")
                    st.rerun()
                else:
                    st.error("Usuario o contrasena incorrectos.")

        if st.button("🔑 Cambiar u olvide mi contrasena", use_container_width=True):
            st.session_state["reset_paso"] = 1
            abrir_dialogo_cambio_clave()
    st.stop()


datos_usr = obtener_datos_usuario(st.session_state["usuario_actual"])
if not datos_usr:
    st.session_state["usuario_actual"] = None
    st.rerun()

registrar_actividad(datos_usr["username"], datos_usr["nombre"])

fondo_tipo = datos_usr["fondo_tipo"]
fondo_valor = datos_usr["fondo_valor"]
opacidad_velo = datos_usr["opacidad"]
texto_claro = True

if fondo_tipo == "Oscuro Ejecutivo":
    css_fondo = "background: linear-gradient(135deg, #0f172a 0%, #1e293b 100%);"
elif fondo_tipo == "Azul Correo Clasico":
    css_fondo = "background: linear-gradient(135deg, #0b2545 0%, #134074 100%);"
elif fondo_tipo == "Verde Maquinaria":
    css_fondo = "background: linear-gradient(135deg, #132a13 0%, #254d23 100%);"
elif fondo_tipo == "Claro Limpio":
    css_fondo = "background: linear-gradient(135deg, #f1f5f9 0%, #e2e8f0 100%);"
    texto_claro = False
elif fondo_tipo == "Paisaje Montanas":
    img_m = "https://images.unsplash.com/photo-1506744038136-46273834b3fb?auto=format&fit=crop&w=1600&q=80"
    css_fondo = f'background: linear-gradient(rgba(15,23,42,{opacidad_velo}), rgba(15,23,42,{opacidad_velo})), url("{img_m}"); background-size: cover; background-attachment: fixed;'
elif fondo_tipo in ["Foto Propia", "Link Imagen"] and fondo_valor:
    css_fondo = f'background: linear-gradient(rgba(15,23,42,{opacidad_velo}), rgba(15,23,42,{opacidad_velo})), url("{fondo_valor}"); background-size: cover; background-attachment: fixed;'
else:
    css_fondo = "background: #0f172a;"

color_txt = "#f8fafc" if texto_claro else "#0f172a"

st.markdown(f"""
<style>
.stApp {{ {css_fondo} }}
h1, h2, h3 {{ color: {color_txt} !important; }}
.fila-correo {{ background: rgba(255,255,255,0.96); color: #1e293b; border-radius: 12px; padding: 14px 18px; margin-bottom: 10px; border-left: 6px solid #94a3b8; box-shadow: 0 4px 14px rgba(0,0,0,0.12); transition: all 0.2s ease; }}
.fila-correo:hover {{ transform: translateY(-2px); box-shadow: 0 8px 24px rgba(0,0,0,0.24); }}
.fila-vip {{ background: linear-gradient(90deg, #fffbeb 0%, #ffffff 100%); border: 2px solid #f59e0b; border-left: 8px solid #f59e0b; }}
.badge-cuenta {{ display: inline-block; padding: 4px 11px; border-radius: 999px; color: #fff; font-size: 12px; font-weight: 700; margin-right: 6px; }}
.badge-vip {{ display: inline-block; background: #fef3c7; color: #b45309; border: 1px solid #f59e0b; padding: 3px 9px; border-radius: 999px; font-size: 12px; font-weight: 800; margin-right: 8px; }}
.caja-fecha {{ float: right; display: inline-flex; align-items: center; gap: 8px; padding: 5px 13px; border-radius: 9px; font-size: 14.5px; font-weight: 800; box-shadow: 0 2px 6px rgba(0,0,0,0.07); }}
.fecha-reciente {{ background: #dcfce7; color: #14532d; border: 2px solid #22c55e; }}
.fecha-media {{ background: #dbeafe; color: #1e3a8a; border: 2px solid #3b82f6; }}
.fecha-antigua {{ background: #ffedd5; color: #9a3412; border: 2px solid #f97316; }}
.tag-antiguedad {{ background: rgba(15,23,42,0.12); padding: 2px 7px; border-radius: 6px; font-size: 11px; font-weight: 900; letter-spacing: 0.4px; }}
.preview-hover {{ max-height: 0; opacity: 0; overflow: hidden; transition: all 0.22s ease-in-out; background: #0f172a; color: #f8fafc; border-radius: 8px; padding: 0 14px; }}
.fila-correo:hover .preview-hover {{ max-height: 185px; opacity: 1; padding: 11px 14px; margin-top: 10px; }}
.precio-destacado {{ color: #4ade80; font-size: 18px; font-weight: 800; }}
.fecha-preview {{ color: #fde047; font-weight: 800; }}
.cabecera-lector {{ background: #fff; color: #0f172a; border-radius: 14px 14px 0 0; padding: 22px 26px 16px 26px; border-bottom: 1px solid #e2e8f0; box-shadow: 0 6px 20px rgba(0,0,0,0.15); }}
.avatar-remitente {{ width: 44px; height: 44px; border-radius: 50%; background: #2563eb; color: #fff; display: inline-flex; align-items: center; justify-content: center; font-weight: 800; font-size: 19px; margin-right: 14px; }}
.casilla-clave {{ background: #f1f5f9; border: 1px solid #94a3b8; color: #0f172a; padding: 3px 10px; border-radius: 6px; font-family: monospace; font-weight: 700; }}
</style>
""", unsafe_allow_html=True)

vip_guardados = obtener_config_global("correos_vip", leer_secreto("CORREOS_VIP", VIP_POR_DEFECTO) or VIP_POR_DEFECTO)
lista_vip = [c.strip().lower() for c in vip_guardados.splitlines() if c.strip()]


@st.dialog("✉️ Enviar Correo Electronico", width="large")
def abrir_ventana_redactar(dest_ini="", asunto_ini="", cuerpo_ini="", cuenta_sug=""):
    if not cuentas_reales:
        st.warning("Configura primero el Puente de Google en Panel Admin -> Correos y Empresa.")
        opciones_origen = ["V1 · Ventas@gpesas.com", "V2 · ventas3@gpesas.com"]
        idx_ori = 0
    else:
        opciones_origen = [f"{c['nombre']} · {c['usuario']}" for c in cuentas_reales]
        idx_ori = 0
        if cuenta_sug:
            for i, c in enumerate(cuentas_reales):
                if c["usuario"].lower() == cuenta_sug.lower() or c["nombre"].lower() == cuenta_sug.lower():
                    idx_ori = i
                    break

    cuenta_sel = st.selectbox("Enviar desde:", opciones_origen, index=idx_ori)
    if not dest_ini and lista_vip:
        prov_r = st.selectbox("Proveedor frecuente (opcional):", ["-- Escribir manualmente --"] + lista_vip)
        if prov_r != "-- Escribir manualmente --":
            dest_ini = prov_r

    with st.form("form_enviar_correo"):
        para_in = st.text_input("Para:", value=dest_ini)
        asunto_in = st.text_input("Asunto:", value=asunto_ini)
        mensaje_in = st.text_area("Mensaje:", value=cuerpo_ini, height=180)
        adj_in = st.file_uploader("Adjuntar archivos:", accept_multiple_files=True)
        if st.form_submit_button("📨 Enviar Correo Ahora", use_container_width=True):
            if not para_in.strip() or not asunto_in.strip():
                st.error("Escribe destinatario y asunto.")
            elif not cuentas_reales:
                st.error("Conecta tus correos primero.")
            else:
                cfg_o = cuentas_reales[opciones_origen.index(cuenta_sel)]
                with st.spinner(f"Enviando desde {cfg_o['usuario']}..."):
                    ok, det = enviar_correo_unificado(
                        cfg_o, para_in.strip(), asunto_in.strip(), mensaje_in, adj_in, todas_las_cuentas=cuentas_reales
                    )
                if ok:
                    registrar_envio_db(
                        datos_usr["username"],
                        datos_usr["nombre"],
                        f"{cfg_o['nombre']} ({cfg_o['usuario']})",
                        para_in.strip(),
                        asunto_in.strip(),
                    )
                    registrar_actividad(datos_usr["username"], datos_usr["nombre"], f"Envio correo a {para_in.strip()}")
                    st.success("Correo enviado correctamente.")
                else:
                    st.error(f"No se pudo enviar: {det}")


def decodificar_texto(texto):
    if not texto:
        return ""
    res = ""
    for parte, cod in decode_header(texto):
        if isinstance(parte, bytes):
            try:
                res += parte.decode(cod or "utf-8", errors="replace")
            except LookupError:
                res += parte.decode("latin-1", errors="replace")
        else:
            res += str(parte)
    return res.strip()


def limpiar_html_a_lineas(html_content):
    soup = BeautifulSoup(html_content, "html.parser")
    for et in soup(["script", "style", "head", "meta"]):
        et.decompose()
    for fila in soup.find_all(["tr", "br", "p", "div", "li"]):
        fila.append("\n")
    texto = soup.get_text(separator=" | ")
    lineas = [re.sub(r"\s*\|\s*", " | ", l).strip(" |") for l in texto.splitlines()]
    return "\n".join([l for l in lineas if l])


def extraer_contenido_completo(msg):
    cuerpo_txt, cuerpo_html, adjuntos = "", "", []
    if msg.is_multipart():
        for part in msg.walk():
            disp = str(part.get("Content-Disposition") or "")
            nom_arch = part.get_filename()
            if nom_arch:
                datos_b = part.get_payload(decode=True)
                if datos_b and len(datos_b) <= 15 * 1024 * 1024:
                    adjuntos.append({
                        "nombre": decodificar_texto(nom_arch),
                        "datos": datos_b,
                        "mime": part.get_content_type() or "application/octet-stream",
                    })
                continue
            if "attachment" not in disp:
                payload = part.get_payload(decode=True)
                if not payload:
                    continue
                charset = part.get_content_charset() or "utf-8"
                try:
                    txt_p = payload.decode(charset, errors="replace")
                except LookupError:
                    txt_p = payload.decode("latin-1", errors="replace")
                if part.get_content_type() == "text/plain":
                    cuerpo_txt += txt_p + "\n"
                elif part.get_content_type() == "text/html":
                    cuerpo_html += txt_p + "\n"
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            charset = msg.get_content_charset() or "utf-8"
            try:
                txt_p = payload.decode(charset, errors="replace")
            except LookupError:
                txt_p = payload.decode("latin-1", errors="replace")
            if msg.get_content_type() == "text/html":
                cuerpo_html = txt_p
            else:
                cuerpo_txt = txt_p
    texto_busq = limpiar_html_a_lineas(cuerpo_html) if cuerpo_html.strip() else cuerpo_txt.strip()
    return texto_busq, cuerpo_html, cuerpo_txt, adjuntos


def extraer_precio_cercano(texto_limpio, referencia):
    if not texto_limpio or not referencia:
        return "Ver en correo", "Sin vista previa"
    patron = re.compile(
        r"(?:(?:USD|US\$|COP|\$|EUR)\s*\d[\d.,]*(?:\s*(?:\+\s*IVA|IVA\s*incluido|COP|USD|EA|c/u))?|\d{1,3}(?:[.,]\d{3})+(?:[.,]\d{2})?\s*(?:pesos|COP|USD|\+\s*IVA))",
        re.IGNORECASE,
    )
    lineas = texto_limpio.splitlines()
    for i, linea in enumerate(lineas):
        if referencia.lower() in linea.lower():
            vecino = " | ".join(lineas[max(0, i - 1): min(len(lineas), i + 2)])
            precios = patron.findall(linea) or patron.findall(vecino)
            precio_f = " / ".join(dict.fromkeys([p.strip() for p in precios])) if precios else "Revisar tabla / adjunto"
            resumen = linea[:165] + ("..." if len(linea) > 165 else "")
            return precio_f, resumen
    return "En asunto o archivo adjunto", (texto_limpio[:150] + "...")


def preparar_lector_html(cuerpo_html, cuerpo_txt, referencia):
    if cuerpo_html and cuerpo_html.strip():
        soup = BeautifulSoup(cuerpo_html, "html.parser")
        for tag in soup(["script", "iframe", "object", "embed", "form", "meta", "link"]):
            tag.decompose()
        for a in soup.find_all("a"):
            a["href"] = "javascript:void(0);"
            a["target"] = "_self"
            a["style"] = a.get("style", "") + "; text-decoration:none; cursor:default;"
    else:
        soup = BeautifulSoup(f"<div style='white-space:pre-wrap;'>{html.escape(cuerpo_txt or 'Sin texto adicional.')}</div>", "html.parser")

    if referencia and referencia.strip():
        pat = re.compile(f"({re.escape(referencia.strip())})", re.IGNORECASE)
        for nodo in list(soup.find_all(string=True)):
            if nodo.parent and nodo.parent.name in ["style", "script", "head", "title"]:
                continue
            txt_o = str(nodo)
            if pat.search(txt_o):
                contenedor = soup.new_tag("span")
                for p in pat.split(txt_o):
                    if pat.fullmatch(p):
                        m = soup.new_tag("mark")
                        m["style"] = "background:#fde047; color:#0f172a; padding:2px 6px; border-radius:4px; font-weight:800;"
                        m.string = p
                        contenedor.append(m)
                    elif p:
                        contenedor.append(NavigableString(p))
                nodo.replace_with(contenedor)

    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><style>
        body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Arial, sans-serif; color:#1e293b; background:#fff; margin:0; padding:24px 28px; line-height:1.6; font-size:14.5px; }}
        table {{ border-collapse:collapse; width:100%; margin:14px 0; }}
        th, td {{ border:1px solid #cbd5e1; padding:9px 12px; text-align:left; }}
        th {{ background:#f1f5f9; font-weight:700; color:#0f172a; }}
        img {{ max-width:100%; height:auto; }}
    </style></head><body>{str(soup)}</body></html>"""


def depurar_y_unificar_resultados(lista_cruda, cuentas_cfg):
    correos_propios = {
        "ventas@gpesas.com",
        "ventas3@gpesas.com",
        "ventasglobalpartssas@gmail.com",
    }
    for c in cuentas_cfg:
        if c.get("usuario"):
            correos_propios.add(c["usuario"].strip().lower())

    unificados = []
    for it in lista_cruda:
        _, em_rem = parseaddr(it.get("remitente", ""))
        em_rem_low = (em_rem or it.get("remitente", "")).strip().lower()
        it["es_propio"] = bool(em_rem_low in correos_propios or em_rem_low.endswith("@gpesas.com"))

        asu_limpio = re.sub(r"^(re|rv|fwd|fw):\s*", "", it.get("asunto", "").strip(), flags=re.IGNORECASE).lower()
        ts_actual = float(it.get("timestamp", 0) or 0)
        badge_actual = {
            "cuenta": it["cuenta"],
            "correo": it["correo_destino"],
            "color": it["color_cuenta"],
        }

        fusionado = False
        for ex in unificados:
            _, em_ex = parseaddr(ex.get("remitente", ""))
            em_ex_low = (em_ex or ex.get("remitente", "")).strip().lower()
            asu_ex = re.sub(r"^(re|rv|fwd|fw):\s*", "", ex.get("asunto", "").strip(), flags=re.IGNORECASE).lower()
            ts_ex = float(ex.get("timestamp", 0) or 0)

            if (
                em_rem_low == em_ex_low
                and asu_limpio == asu_ex
                and it["es_propio"] == ex["es_propio"]
                and abs(ts_actual - ts_ex) <= 180
            ):
                ya_esta = any(
                    b["cuenta"] == badge_actual["cuenta"] and b["correo"].lower() == badge_actual["correo"].lower()
                    for b in ex["cuentas_badges"]
                )
                if not ya_esta:
                    ex["cuentas_badges"].append(badge_actual)
                if not ex.get("adjuntos_meta") and it.get("adjuntos_meta"):
                    ex["adjuntos_meta"] = it["adjuntos_meta"]
                    ex["msg_id_puente"] = it.get("msg_id_puente", "")
                    ex["puente_url"] = it.get("puente_url", "")
                fusionado = True
                break

        if not fusionado:
            copia = it.copy()
            copia["cuentas_badges"] = [badge_actual]
            unificados.append(copia)

    return unificados


def buscar_en_cuenta(cuenta_cfg, termino, limite=25):
    encontrados = []

    if cuenta_cfg.get("puente_url"):
        ok_p, datos_p = llamar_puente_google(
            cuenta_cfg["puente_url"], {"accion": "buscar", "termino": termino, "limite": limite}, timeout=25
        )
        if ok_p:
            correo_real = datos_p.get("correo") or cuenta_cfg["usuario"]
            for r in datos_p.get("resultados", []):
                c_html = r.get("cuerpo_html", "")
                c_txt = r.get("cuerpo_txt", "")
                txt_l = limpiar_html_a_lineas(c_html) if c_html.strip() else c_txt.strip()
                precio_d, frag = extraer_precio_cercano(txt_l, termino)
                ts = float(r.get("timestamp", 0))
                fecha_l = datetime.fromtimestamp(ts, ZONA_COLOMBIA).strftime("%d/%m/%Y %I:%M %p") if ts else ""
                encontrados.append({
                    "cuenta": cuenta_cfg["nombre"],
                    "color_cuenta": cuenta_cfg["color"],
                    "correo_destino": correo_real,
                    "remitente": r.get("remitente", "Desconocido"),
                    "asunto": r.get("asunto", "(Sin asunto)"),
                    "fecha": fecha_l,
                    "timestamp": ts,
                    "cuerpo_html": c_html,
                    "cuerpo_txt": c_txt,
                    "adjuntos": [],
                    "adjuntos_meta": r.get("adjuntos_meta", []),
                    "msg_id_puente": r.get("msg_id", ""),
                    "puente_url": cuenta_cfg["puente_url"],
                    "precio": precio_d,
                    "fragmento": frag,
                })
            return encontrados
        st.warning(f"Aviso en {cuenta_cfg['nombre']} ({cuenta_cfg['usuario']}): {datos_p.get('error', '')}")
        if not cuenta_cfg.get("clave"):
            return encontrados

    if not cuenta_cfg.get("clave"):
        return encontrados

    try:
        mail = conectar_imap_seguro(cuenta_cfg["servidor"], timeout=16)
        mail.login(cuenta_cfg["usuario"], cuenta_cfg["clave"])
        mail.select("INBOX", readonly=True)

        t_limpio = termino.strip().replace('"', "")
        estado, datos = "NO", []
        if all(ord(ch) < 128 for ch in t_limpio):
            try:
                estado, datos = mail.uid("search", None, "TEXT", f'"{t_limpio}"')
            except Exception:
                estado = "NO"
        if estado != "OK":
            try:
                estado, datos = mail.uid("search", "CHARSET", "UTF-8", "TEXT", t_limpio.encode("utf-8"))
            except Exception:
                t_asc = t_limpio.encode("ascii", "ignore").decode("ascii")
                estado, datos = mail.uid("search", None, f'(TEXT "{t_asc}")')

        if estado != "OK" or not datos or not datos[0]:
            mail.logout()
            return encontrados

        uids = datos[0].split()[-limite:]
        uids.reverse()
        for uid in uids:
            res, msg_data = mail.uid("fetch", uid, "(RFC822)")
            if res != "OK" or not msg_data or not msg_data[0]:
                continue
            msg = email.message_from_bytes(msg_data[0][1])
            asunto = decodificar_texto(msg.get("Subject", "(Sin asunto)"))
            remitente = decodificar_texto(msg.get("From", "Desconocido"))
            fecha_raw = msg.get("Date", "")
            try:
                dt = parsedate_to_datetime(fecha_raw)
                fecha_l = dt.strftime("%d/%m/%Y %I:%M %p")
                ts = dt.timestamp()
            except Exception:
                fecha_l, ts = fecha_raw[:22], 0

            txt_l, c_html, c_txt, adjs = extraer_contenido_completo(msg)
            precio_d, frag = extraer_precio_cercano(txt_l, termino)
            encontrados.append({
                "cuenta": cuenta_cfg["nombre"],
                "color_cuenta": cuenta_cfg["color"],
                "correo_destino": cuenta_cfg["usuario"],
                "remitente": remitente,
                "asunto": asunto,
                "fecha": fecha_l,
                "timestamp": ts,
                "cuerpo_html": c_html,
                "cuerpo_txt": c_txt,
                "adjuntos": adjs,
                "adjuntos_meta": [],
                "precio": precio_d,
                "fragmento": frag,
            })
        mail.logout()
    except Exception as e:
        st.warning(f"No conecto {cuenta_cfg['nombre']} ({cuenta_cfg['usuario']}): {e}")
    return encontrados


def obtener_datos_prueba(termino):
    ahora_ts = datetime.now(ZONA_COLOMBIA).timestamp()
    ejemplos = [
        {
            "cuenta": "V1",
            "color_cuenta": "#2563eb",
            "correo_destino": "Ventas@gpesas.com",
            "remitente": "Agconparts Sales 1 <sales1@agconparts.com>",
            "asunto": "Quote #4892 - Parts Inquiry Global Parts SAS",
            "fecha": "07/12/2026 09:15 AM",
            "timestamp": ahora_ts - 3600,
            "cuerpo_html": "<p>Best pricing:</p><table><tr><th>Part</th><th>Description</th><th>Price</th></tr><tr><td>RE504836</td><td>Oil Filter</td><td>USD 28.50</td></tr><tr><td>AT367840</td><td>Hydraulic Pump</td><td>USD 540.00</td></tr></table>",
            "cuerpo_txt": "",
            "adjuntos": [],
            "adjuntos_meta": [],
        },
        {
            "cuenta": "V2",
            "color_cuenta": "#059669",
            "correo_destino": "ventas3@gpesas.com",
            "remitente": "Agconparts Sales 2 <sales2@agconparts.com>",
            "asunto": "RE: Solicitud cotizacion urgente",
            "fecha": "16/07/2024 11:15 AM",
            "timestamp": 1721146500,
            "cuerpo_html": "<p>Oferta anterior: RE504836 en USD 26.90 entrega inmediata.</p>",
            "cuerpo_txt": "",
            "adjuntos": [],
            "adjuntos_meta": [],
        },
    ]
    res = []
    for ej in ejemplos:
        txt_b = limpiar_html_a_lineas(ej["cuerpo_html"]) if ej["cuerpo_html"] else ej["cuerpo_txt"]
        if termino.lower() in txt_b.lower() or termino.lower() in ej["asunto"].lower():
            pr, fr = extraer_precio_cercano(txt_b, termino)
            cp = ej.copy()
            cp["precio"], cp["fragmento"] = pr, fr
            res.append(cp)
    return res


es_admin = datos_usr["rol"] == "admin"
icono_u = ICONO_ADMIN if es_admin else ICONO_USER

if es_admin:
    c_izq_b, _, c_red, c_adm, c_rueda = st.columns([2.2, 4.3, 1.2, 1.3, 0.55])
else:
    c_izq_b, _, c_red, c_rueda = st.columns([2.2, 5.6, 1.2, 0.55])
    c_adm = None

with c_izq_b:
    st.markdown(
        f"<div style='display:inline-block; background:rgba(15,23,42,0.68); color:#f8fafc; padding:6px 13px; border-radius:999px; font-size:13px;'>"
        f"{icono_u} <strong>{html.escape(datos_usr['nombre'])}</strong></div>",
        unsafe_allow_html=True,
    )

with c_red:
    if st.button("✉️ Redactar", use_container_width=True):
        abrir_ventana_redactar()

if es_admin and c_adm is not None:
    with c_adm:
        lbl_adm = "⬅ Buscador" if st.session_state["vista_admin"] else f"{ICONO_ADMIN} Admin"
        if st.button(lbl_adm, use_container_width=True):
            st.session_state["vista_admin"] = not st.session_state["vista_admin"]
            st.session_state["correo_abierto"] = None
            st.rerun()

with c_rueda:
    with st.popover("⚙️", help="Ajustes personales de fondo y cuenta"):
        st.markdown(f"**{icono_u} {html.escape(datos_usr['nombre'])}**")
        st.caption("Tu fondo es individual: solo se aplica en tu usuario.")
        opciones_f = ["Oscuro Ejecutivo", "Azul Correo Clasico", "Verde Maquinaria", "Claro Limpio", "Paisaje Montanas", "Foto Propia", "Link Imagen"]
        idx_f = opciones_f.index(fondo_tipo) if fondo_tipo in opciones_f else 0
        nuevo_t = st.selectbox("Fondo:", opciones_f, index=idx_f)
        nueva_op = st.slider("Contraste", 0.35, 0.92, float(opacidad_velo))
        nuevo_v = fondo_valor
        if nuevo_t == "Foto Propia":
            sub_f = st.file_uploader("Subir imagen", type=["png", "jpg", "jpeg"])
            if sub_f:
                nuevo_v = f"data:{sub_f.type};base64,{base64.b64encode(sub_f.read()).decode()}"
        elif nuevo_t == "Link Imagen":
            nuevo_v = st.text_input("URL de imagen:", value=fondo_valor if fondo_tipo == "Link Imagen" else "")

        if st.button("💾 Guardar mi fondo", use_container_width=True):
            with sqlite3.connect(DB_PATH, timeout=15) as conn:
                conn.execute(
                    "UPDATE usuarios SET fondo_tipo=?, fondo_valor=?, opacidad=? WHERE username=?",
                    (nuevo_t, nuevo_v, nueva_op, datos_usr["username"]),
                )
                conn.commit()
            st.rerun()

        st.divider()
        if st.button("🔑 Cambiar mi contrasena", use_container_width=True):
            st.session_state["reset_paso"] = 1
            abrir_dialogo_cambio_clave(datos_usr["username"])

        if st.button("🚪 Cerrar sesion", use_container_width=True):
            registrar_actividad(datos_usr["username"], datos_usr["nombre"], "Cerro sesion")
            st.session_state["usuario_actual"] = None
            st.session_state["vista_admin"] = False
            st.session_state["correo_abierto"] = None
            st.rerun()


modo_demo_cfg = obtener_config_global("modo_demo", "auto")
modo_demo = (len(cuentas_reales) == 0) if modo_demo_cfg == "auto" else (modo_demo_cfg == "si")

if es_admin and st.session_state["vista_admin"]:
    st.markdown(f"## {ICONO_ADMIN} Panel Administrador — Global Parts SAS")
    t_vivo, t_hist, t_env, t_usrs, t_claves, t_cfg = st.tabs([
        "🟢 Conectados",
        "📊 Historial Busquedas",
        "📤 Correos Enviados",
        "👥 Usuarios y Claves",
        "🔑 Cambios de Clave",
        "⚙️ Correos y Empresa",
    ])

    with t_vivo:
        c1, c2 = st.columns([4, 1])
        with c1:
            st.markdown("#### Actividad en tiempo real")
        with c2:
            if st.button("🔄 Actualizar", use_container_width=True):
                st.rerun()
        ahora_ts = datetime.now(ZONA_COLOMBIA).timestamp()
        with sqlite3.connect(DB_PATH, timeout=15) as conn:
            filas_p = conn.execute("SELECT username, nombre, ultimo_latido, ultima_hora, ultima_accion FROM presencia ORDER BY ultimo_latido DESC").fetchall()
        tabla_p, activos = [], 0
        for u_p, nom_p, lat, h_str, acc in filas_p:
            mins = int((ahora_ts - lat) / 60)
            if mins < 10 and acc != "Cerro sesion":
                est = "🟢 En linea ahora"
                activos += 1
            else:
                est = f"⚪ Inactivo ({mins} min)" if acc != "Cerro sesion" else "⚪ Sesion cerrada"
            tabla_p.append({"Estado": est, "Nombre": nom_p, "Usuario": u_p, "Ultima Accion": acc, "Hora": h_str})
        st.metric("Usuarios conectados ahora", activos)
        st.dataframe(tabla_p, use_container_width=True, hide_index=True)

    with t_hist:
        with sqlite3.connect(DB_PATH, timeout=15) as conn:
            filas_h = conn.execute("SELECT fecha_hora, nombre, username, referencia, resultados_encontrados FROM historial_busquedas ORDER BY id DESC LIMIT 500").fetchall()
        opc_emp = ["Todos"] + sorted(list({f"{r[1]} ({r[2]})" for r in filas_h}))
        f_emp = st.selectbox("Filtrar por usuario:", opc_emp)
        datos_h = [
            {"Fecha y Hora": fh, "Nombre": nom, "Usuario": usr, "Referencia": ref, "Cotizaciones": cant}
            for fh, nom, usr, ref, cant in filas_h
            if f_emp == "Todos" or f_emp == f"{nom} ({usr})"
        ]
        cd1, cd2 = st.columns([2, 1])
        with cd1:
            buf = io.StringIO()
            wr = csv.DictWriter(buf, fieldnames=["Fecha y Hora", "Nombre", "Usuario", "Referencia", "Cotizaciones"])
            wr.writeheader()
            wr.writerows(datos_h)
            st.download_button("📥 Descargar Excel (CSV)", data=buf.getvalue().encode("utf-8-sig"), file_name="busquedas_globalparts.csv", mime="text/csv", use_container_width=True)
        with cd2:
            if st.button("🗑️ Limpiar historial", use_container_width=True):
                with sqlite3.connect(DB_PATH, timeout=15) as conn:
                    conn.execute("DELETE FROM historial_busquedas")
                    conn.commit()
                st.rerun()
        if datos_h:
            st.dataframe(datos_h, use_container_width=True, hide_index=True)
        else:
            st.info("Sin busquedas registradas todavia.")

    with t_env:
        with sqlite3.connect(DB_PATH, timeout=15) as conn:
            filas_e = conn.execute("SELECT fecha_hora, nombre, cuenta_origen, destinatario, asunto FROM historial_envios ORDER BY id DESC LIMIT 300").fetchall()
        if filas_e:
            st.dataframe([{"Fecha": r[0], "Enviado por": r[1], "Cuenta": r[2], "Para": r[3], "Asunto": r[4]} for r in filas_e], use_container_width=True, hide_index=True)
        else:
            st.info("Aun no se han enviado correos desde aqui.")

    with t_usrs:
        with sqlite3.connect(DB_PATH, timeout=15) as conn:
            lista_u = conn.execute("SELECT username, nombre, rol, fondo_tipo, correo_usuario, clave_visible FROM usuarios ORDER BY rol, nombre").fetchall()
        col_ed, col_nu = st.columns(2)
        with col_ed:
            st.markdown("#### ✏️ Modificar usuario, correo o clave")
            mapa_u = {f"{nom} ({uid})": (uid, nom, rol, cor or "", clv or "") for uid, nom, rol, _, cor, clv in lista_u}
            sel_u = st.selectbox("Persona:", list(mapa_u.keys()))
            uid_s, nom_s, rol_s, cor_s, clv_s = mapa_u[sel_u]
            with st.form("form_ed_u"):
                n_nom = st.text_input("Nombre visible:", value=nom_s).strip()
                n_log = st.text_input("Usuario acceso:", value=uid_s).strip().lower()
                n_cor = st.text_input("Correo vinculado (vacio = libre en su primer cambio):", value=cor_s).strip().lower()
                n_pwd = st.text_input("Contrasena actual:", value=clv_s).strip()
                n_rol = st.selectbox("Rol:", ["empleado", "admin"], index=0 if rol_s == "empleado" else 1)
                if st.form_submit_button("💾 Guardar Cambios", use_container_width=True):
                    if n_nom and n_log and n_pwd:
                        with sqlite3.connect(DB_PATH, timeout=15) as conn:
                            conf = conn.execute("SELECT username FROM usuarios WHERE username=?", (n_log,)).fetchone() if n_log != uid_s else None
                            if conf:
                                st.error("Ese usuario ya existe.")
                            else:
                                conn.execute(
                                    "UPDATE usuarios SET username=?, nombre=?, password_hash=?, clave_visible=?, correo_usuario=?, rol=? WHERE username=?",
                                    (n_log, n_nom, hash_clave(n_pwd), n_pwd, n_cor, n_rol, uid_s),
                                )
                                conn.execute("UPDATE presencia SET username=?, nombre=? WHERE username=?", (n_log, n_nom, uid_s))
                                conn.commit()
                                if st.session_state["usuario_actual"] == uid_s:
                                    st.session_state["usuario_actual"] = n_log
                                st.success("Usuario actualizado.")
                                st.rerun()
        with col_nu:
            st.markdown("#### ➕ Agregar integrante")
            with st.form("form_nu_u"):
                c_nom = st.text_input("Nombre:").strip()
                c_usr = st.text_input("Usuario:").strip().lower()
                c_cor = st.text_input("Correo (opcional):").strip().lower()
                c_pwd = st.text_input("Contrasena inicial:").strip()
                c_rol = st.selectbox("Permisos:", ["empleado", "admin"])
                if st.form_submit_button("➕ Crear Usuario", use_container_width=True):
                    if c_nom and c_usr and c_pwd:
                        with sqlite3.connect(DB_PATH, timeout=15) as conn:
                            if conn.execute("SELECT username FROM usuarios WHERE username=?", (c_usr,)).fetchone():
                                st.error("Ya existe.")
                            else:
                                conn.execute(
                                    "INSERT INTO usuarios (username, password_hash, nombre, rol, correo_usuario, clave_visible) VALUES (?, ?, ?, ?, ?, ?)",
                                    (c_usr, hash_clave(c_pwd), c_nom, c_rol, c_cor, c_pwd),
                                )
                                conn.commit()
                                st.rerun()
        st.divider()
        st.markdown("#### 👥 Casilla de Usuarios, Correo Vinculado y Contrasena Actual")
        for u_id, u_nom, u_rol, u_fon, u_cor, u_clv in lista_u:
            ca, cb = st.columns([5.2, 0.8])
            with ca:
                ins = f"{ICONO_ADMIN} Admin" if u_rol == "admin" else f"{ICONO_USER} Empleado"
                cor_txt = html.escape(u_cor) if u_cor else "Libre (se fijara en su 1er cambio)"
                clv_txt = html.escape(u_clv) if u_clv else "Global48"
                st.markdown(
                    f"<div style='background:#fff; color:#0f172a; padding:10px 14px; border-radius:8px; margin-bottom:7px; display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap;'>"
                    f"<div><strong>{html.escape(u_nom)}</strong> — <code>{html.escape(u_id)}</code> | {ins} | 🎨 {html.escape(u_fon)} | 📧 {cor_txt}</div>"
                    f"<div>🔑 Clave actual: <span class='casilla-clave'>{clv_txt}</span></div>"
                    f"</div>",
                    unsafe_allow_html=True,
                )
            with cb:
                if u_id != datos_usr["username"]:
                    if st.button("Borrar", key=f"del_{u_id}", use_container_width=True):
                        with sqlite3.connect(DB_PATH, timeout=15) as conn:
                            conn.execute("DELETE FROM usuarios WHERE username=?", (u_id,))
                            conn.commit()
                        st.rerun()

    with t_claves:
        st.markdown(f"#### 🔑 Registro de Cambios de Contrasena (Notificados a `{CORREO_AVISO_ADMIN}`)")
        with sqlite3.connect(DB_PATH, timeout=15) as conn:
            filas_cl = conn.execute(
                "SELECT fecha_hora, nombre, username, correo_usuario, nueva_clave, notificado FROM historial_claves ORDER BY id DESC LIMIT 200"
            ).fetchall()
        if filas_cl:
            st.dataframe(
                [
                    {
                        "Fecha y Hora": r[0],
                        "Trabajador": r[1],
                        "Usuario": r[2],
                        "Correo Vinculado": r[3],
                        "Nueva Clave": r[4],
                        "Estado Aviso": r[5],
                    }
                    for r in filas_cl
                ],
                use_container_width=True,
                hide_index=True,
            )
        else:
            st.info("Todavia ningun usuario ha cambiado su contrasena.")

    with t_cfg:
        cc1, cc2 = st.columns(2)
        with cc1:
            st.markdown(f"#### 📧 Estado y Puente de tus Correos ({len(cuentas_reales)} activos)")
            st.caption("En Google Script recuerda elegir 'Quien tiene acceso: Cualquier persona' al crear Nueva implementacion:")

            with st.form("form_puentes_google"):
                p1_val = obtener_config_global("puente_correo_1", str(leer_secreto("CORREO_1_PUENTE", "") or ""))
                p2_val = obtener_config_global("puente_correo_2", str(leer_secreto("CORREO_2_PUENTE", "") or ""))
                p3_val = obtener_config_global("puente_correo_3", str(leer_secreto("CORREO_3_PUENTE", "") or ""))

                in_p1 = st.text_input("🔗 Enlace Puente V1 (Ventas@gpesas.com):", value=p1_val, placeholder="https://script.google.com/macros/s/.../exec")
                in_p2 = st.text_input("🔗 Enlace Puente V2 (ventas3@gpesas.com):", value=p2_val, placeholder="https://script.google.com/macros/s/.../exec")
                in_p3 = st.text_input("🔗 Enlace Puente VA (ventasglobalpartssas@gmail.com - opcional):", value=p3_val, placeholder="https://script.google.com/macros/s/.../exec")

                if st.form_submit_button("💾 Guardar Enlaces Puente", use_container_width=True):
                    guardar_config_global("puente_correo_1", in_p1.strip())
                    guardar_config_global("puente_correo_2", in_p2.strip())
                    guardar_config_global("puente_correo_3", in_p3.strip())
                    guardar_config_global("modo_demo", "no")
                    st.success("Enlaces guardados. Presiona abajo 'Probar conexion ahora'.")
                    st.rerun()

            if cuentas_reales:
                for ci in cuentas_reales:
                    modo_c = "Puente Google HTTPS" if ci.get("puente_url") else ci["servidor"]
                    st.markdown(
                        f"<div style='margin-bottom:6px;'><span class='badge-cuenta' style='background:{ci['color']};'>📥 {html.escape(ci['nombre'])} · {html.escape(ci['usuario'])}</span> "
                        f"<small style='color:#cbd5e1;'>({html.escape(modo_c)})</small></div>",
                        unsafe_allow_html=True,
                    )
                if st.button("🔌 Probar conexion de mis correos ahora", use_container_width=True):
                    for ci in cuentas_reales:
                        with st.spinner(f"Probando {ci['nombre']}..."):
                            ok_c, msg_c = diagnosticar_cuenta(ci)
                        if ok_c:
                            st.success(f"{ci['nombre']}: {msg_c}")
                        else:
                            st.error(f"{ci['nombre']}: {msg_c}")

        with cc2:
            st.markdown("#### ⭐ Proveedores Frecuentes")
            n_vip = st.text_area("Un correo por linea:", value=vip_guardados, height=120)
            act_demo = st.toggle("Modo Prueba (Datos simulados)", value=modo_demo)
            if st.button("Guardar Proveedores y Modo", use_container_width=True):
                guardar_config_global("correos_vip", n_vip)
                guardar_config_global("modo_demo", "si" if act_demo else "no")
                st.success("Configuracion guardada.")
                st.rerun()

            st.divider()
            arch_l = st.file_uploader("Cambiar logo oficial (PNG/JPG)", type=["png", "jpg", "jpeg"])
            if arch_l and st.button("Actualizar Logo", use_container_width=True):
                guardar_config_global("logo_empresa_b64", base64.b64encode(arch_l.read()).decode())
                guardar_config_global("logo_empresa_mime", arch_l.type)
                st.rerun()
    st.stop()


_, col_centro, _ = st.columns([1, 2.2, 1])
with col_centro:
    mostrar_logo_empresa(250)
    with st.form("barra_buscadora"):
        ci, cb = st.columns([4, 1])
        with ci:
            termino_input = st.text_input(
                "Referencia", placeholder="Escribe la referencia a buscar (ej: H205455) y presiona Enter...", label_visibility="collapsed"
            )
        with cb:
            ejecutar_busqueda = st.form_submit_button("🔍 Buscar", use_container_width=True)
    if modo_demo:
        st.caption("Modo Prueba activo — Busca RE504836 o AT367840.")

if ejecutar_busqueda and termino_input.strip():
    ref_limpia = termino_input.strip()
    st.session_state["ultima_ref"] = ref_limpia
    st.session_state["correo_abierto"] = None

    n_buz = 2 if modo_demo else max(1, len(cuentas_reales))
    with st.spinner(f"Buscando '{ref_limpia}' en {n_buz} correos..."):
        if modo_demo:
            crudos = obtener_datos_prueba(ref_limpia)
        elif not cuentas_reales:
            st.error("No hay correos activos.")
            crudos = []
        else:
            crudos = []
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(cuentas_reales))) as pool:
                tareas = [pool.submit(buscar_en_cuenta, cfg, ref_limpia) for cfg in cuentas_reales]
                for t in concurrent.futures.as_completed(tareas):
                    crudos.extend(t.result())

        encontrados = depurar_y_unificar_resultados(crudos, cuentas_reales)
        for it in encontrados:
            it["es_vip"] = any(vip in it["remitente"].lower() for vip in lista_vip)
        encontrados.sort(key=lambda x: (x["es_vip"], x["timestamp"]), reverse=True)
        st.session_state["resultados"] = encontrados

        cant_cotizaciones = sum(1 for r in encontrados if not r.get("es_propio", False))
        registrar_busqueda_db(datos_usr["username"], datos_usr["nombre"], ref_limpia.upper(), cant_cotizaciones)
        registrar_actividad(datos_usr["username"], datos_usr["nombre"], f"Busco: {ref_limpia.upper()} ({cant_cotizaciones} cot.)")


correo_actual = st.session_state["correo_abierto"]
ref_actual = st.session_state["ultima_ref"]

if correo_actual is not None:
    if correo_actual.get("adjuntos_meta") and not correo_actual.get("adjuntos") and correo_actual.get("puente_url"):
        ok_a, dat_a = llamar_puente_google(
            correo_actual["puente_url"], {"accion": "descargar_adjuntos", "msg_id": correo_actual.get("msg_id_puente", "")}
        )
        if ok_a:
            correo_actual["adjuntos"] = [
                {"nombre": a["nombre"], "mime": a["mime"], "datos": base64.b64decode(a["b64"])}
                for a in dat_a.get("adjuntos", [])
            ]

    nom_rem, em_rem = parseaddr(correo_actual["remitente"])
    nom_mostrar = nom_rem if nom_rem else em_rem
    inicial = (nom_mostrar or "C")[0].upper()
    fec_txt_ab, tag_ant_ab, cls_fec_ab = formatear_fecha_destacada(correo_actual.get("timestamp", 0), correo_actual.get("fecha", ""))

    c_vol, c_resp, c_pre = st.columns([1.2, 1.3, 3.5])
    with c_vol:
        if st.button("⬅ Volver a resultados", use_container_width=True):
            st.session_state["correo_abierto"] = None
            st.rerun()
    with c_resp:
        if st.button("↩️ Responder correo", use_container_width=True):
            asu_re = correo_actual["asunto"] if correo_actual["asunto"].lower().startswith("re:") else f"RE: {correo_actual['asunto']}"
            cita = f"\n\n--- Mensaje original ({correo_actual['fecha']}) ---\nDe: {correo_actual['remitente']}\nReferencia: {ref_actual.upper()}\n"
            abrir_ventana_redactar(em_rem or correo_actual["remitente"], asu_re, cita, correo_actual["correo_destino"])
    with c_pre:
        st.success(f"Referencia: `{ref_actual.upper()}`  |  Precio: **{correo_actual['precio']}**  |  Fecha: **{fec_txt_ab}**")

    badges_ab = correo_actual.get("cuentas_badges") or [
        {"cuenta": correo_actual["cuenta"], "correo": correo_actual["correo_destino"], "color": correo_actual["color_cuenta"]}
    ]
    html_badges_ab = "".join(
        f'<span class="badge-cuenta" style="background:{b["color"]};">📥 {html.escape(b["cuenta"])} · {html.escape(b["correo"])}</span>'
        for b in badges_ab
    )
    et_vip = '<span class="badge-vip">⭐ PROVEEDOR FRECUENTE</span>' if correo_actual.get("es_vip") else ""
    span_ant_ab = f'<span class="tag-antiguedad">{html.escape(tag_ant_ab)}</span>' if tag_ant_ab else ""

    st.markdown(
        f'<div class="cabecera-lector">'
        f'<div style="margin-bottom:14px; overflow:hidden;">{html_badges_ab}{et_vip}'
        f'<span class="caja-fecha {cls_fec_ab}">📅 {html.escape(fec_txt_ab)} {span_ant_ab}</span></div>'
        f'<div style="font-size:22px; font-weight:800; margin-bottom:16px; color:#0f172a;">{html.escape(correo_actual["asunto"])}</div>'
        f'<div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap;">'
        f'<div style="display:flex; align-items:center;"><div class="avatar-remitente">{html.escape(inicial)}</div>'
        f'<div><div style="font-weight:700; font-size:15px;">{html.escape(nom_mostrar)} <span style="font-weight:400; color:#64748b;">&lt;{html.escape(em_rem)}&gt;</span></div>'
        f'<div style="font-size:13px; color:#64748b;">Recibido en: {html.escape(correo_actual["cuenta"])} ({html.escape(correo_actual["correo_destino"])})</div></div></div>'
        f"</div></div>",
        unsafe_allow_html=True,
    )

    if correo_actual.get("adjuntos"):
        cols_a = st.columns(min(len(correo_actual["adjuntos"]), 4))
        for i, adj in enumerate(correo_actual["adjuntos"]):
            with cols_a[i % 4]:
                st.download_button(f"📎 {adj['nombre']}", data=adj["datos"], file_name=adj["nombre"], mime=adj["mime"], key=f"adj_{i}", use_container_width=True)

    components.html(preparar_lector_html(correo_actual["cuerpo_html"], correo_actual["cuerpo_txt"], ref_actual), height=520, scrolling=True)

elif ref_actual:
    todos_res = st.session_state["resultados"]
    recibidos = [r for r in todos_res if not r.get("es_propio", False)]
    enviados_propios = [r for r in todos_res if r.get("es_propio", False)]

    etiquetas_buzones = sorted(
        list(
            {
                f"{b['cuenta']} · {b['correo']}"
                for r in recibidos
                for b in (r.get("cuentas_badges") or [{"cuenta": r["cuenta"], "correo": r["correo_destino"], "color": r["color_cuenta"]}])
            }
        )
    )
    opciones_f = ["📥 Cotizaciones recibidas", "⭐ Solo Proveedores Frecuentes"] + etiquetas_buzones
    if enviados_propios:
        opciones_f.append(f"📤 Solicitudes enviadas por nosotros ({len(enviados_propios)})")

    ct, cf = st.columns([3, 2.2])
    with cf:
        filtro = st.selectbox("Filtrar:", opciones_f, label_visibility="collapsed")

    if filtro == "📥 Cotizaciones recibidas":
        lista_f = recibidos
    elif filtro == "⭐ Solo Proveedores Frecuentes":
        lista_f = [r for r in recibidos if r.get("es_vip")]
    elif filtro.startswith("📤 Solicitudes enviadas"):
        lista_f = enviados_propios
    else:
        lista_f = [
            r
            for r in recibidos
            if any(
                f"{b['cuenta']} · {b['correo']}" == filtro
                for b in (r.get("cuentas_badges") or [{"cuenta": r["cuenta"], "correo": r["correo_destino"], "color": r["color_cuenta"]}])
            )
        ]

    with ct:
        titulo_sec = "Solicitudes enviadas" if filtro.startswith("📤") else "Cotizaciones"
        st.markdown(f"### {titulo_sec} para `{ref_actual.upper()}` ({len(lista_f)})")

    if not lista_f:
        st.warning("No se encontraron cotizaciones recibidas para esa referencia.")

    for idx, item in enumerate(lista_f):
        cl_vip = "fila-vip" if item.get("es_vip") else ""
        in_vip = '<span class="badge-vip">⭐ PROVEEDOR FRECUENTE</span>' if item.get("es_vip") else ""
        tiene_adj = bool(item.get("adjuntos") or item.get("adjuntos_meta"))
        ic_adj = " 📎" if tiene_adj else ""

        badges_item = item.get("cuentas_badges") or [
            {"cuenta": item["cuenta"], "correo": item["correo_destino"], "color": item["color_cuenta"]}
        ]
        html_badges = "".join(
            f'<span class="badge-cuenta" style="background:{b["color"]};">📥 {html.escape(b["cuenta"])} · {html.escape(b["correo"])}</span>'
            for b in badges_item
        )

        fec_txt, tag_ant, cls_fec = formatear_fecha_destacada(item.get("timestamp", 0), item.get("fecha", ""))
        span_ant = f'<span class="tag-antiguedad">{html.escape(tag_ant)}</span>' if tag_ant else ""

        tarjeta = (
            f'<div class="fila-correo {cl_vip}">'
            f'<div style="overflow:hidden; padding-bottom:4px;">{html_badges}{in_vip}'
            f'<span class="caja-fecha {cls_fec}">📅 {html.escape(fec_txt)} {span_ant}</span></div>'
            f'<div style="margin-top:6px; font-size:15.5px;"><strong>{html.escape(item["remitente"])}</strong> — {html.escape(item["asunto"])}{ic_adj}</div>'
            f'<div style="font-size:12px; color:#64748b; margin-top:4px;">🖱️ Pasa el cursor encima para ver referencia, fecha y precio</div>'
            f'<div class="preview-hover">'
            f'<div>🔎 <strong>Referencia:</strong> {html.escape(ref_actual.upper())} &nbsp;|&nbsp; '
            f'💰 <strong>Precio:</strong> <span class="precio-destacado">{html.escape(item["precio"])}</span> &nbsp;|&nbsp; '
            f'📅 <strong>Cotizado:</strong> <span class="fecha-preview">{html.escape(fec_txt)}</span></div>'
            f'<div style="font-size:13px; color:#cbd5e1; margin-top:5px;">📄 <em>"{html.escape(item["fragmento"])}"</em></div>'
            f"</div></div>"
        )
        c_fila, c_btn = st.columns([6, 1])
        with c_fila:
            st.markdown(tarjeta, unsafe_allow_html=True)
        with c_btn:
            st.write("")
            if st.button("📨 Abrir", key=f"abrir_{idx}", use_container_width=True):
                registrar_actividad(datos_usr["username"], datos_usr["nombre"], f"Abrio correo ({ref_actual.upper()})")
                st.session_state["correo_abierto"] = item
                st.rerun()
