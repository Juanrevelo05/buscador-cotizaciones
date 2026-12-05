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

for k_ses, v_def in [
    ("usuario_actual", None),
    ("resultados", []),
    ("ultima_ref", ""),
    ("correo_abierto", None),
    ("vista_admin", False),
]:
    if k_ses not in st.session_state:
        st.session_state[k_ses] = v_def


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

        existe_adm = c.execute("SELECT username, clave_visible FROM usuarios WHERE username = ?", (admin_usr,)).fetchone()
        if not existe_adm:
            c.execute(
                "INSERT INTO usuarios (username, password_hash, nombre, rol, correo_usuario, clave_visible) VALUES (?, ?, ?, 'admin', ?, ?)",
                (admin_usr, hash_clave(admin_pwd), admin_nom, CORREO_AVISO_ADMIN, admin_pwd),
            )

        ya_migrado = c.execute("SELECT valor FROM config_global WHERE clave = 'instalacion_gp_v7'").fetchone()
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
                    "INSERT OR IGNORE INTO usuarios (username, password_hash, nombre, rol, clave_visible) VALUES (?, ?, ?, 'empleado', ?)",
                    (u_login, hash_clave(u_clave), u_nombre, u_clave),
                )

            # Rellenar casilla de clave_visible si estaba en blanco de versiones previas
            filas_u = c.execute("SELECT username, password_hash, clave_visible, correo_usuario, rol FROM usuarios").fetchall()
            for u_id, p_hash, c_vis, cor_u, rol_u in filas_u:
                nueva_vis = c_vis or ""
                if not nueva_vis:
                    if p_hash == hash_clave("Global48"):
                        nueva_vis = "Global48"
                    elif p_hash == hash_clave(admin_pwd):
                        nueva_vis = admin_pwd
                nuevo_cor = cor_u or (CORREO_AVISO_ADMIN if rol_u == "admin" else "")
                c.execute("UPDATE usuarios SET clave_visible = ?, correo_usuario = ? WHERE username = ?", (nueva_vis, nuevo_cor, u_id))

            vip_cfg = str(leer_secreto("CORREOS_VIP", VIP_POR_DEFECTO) or VIP_POR_DEFECTO).strip()
            if "empresa.com" in vip_cfg or not vip_cfg:
                vip_cfg = VIP_POR_DEFECTO
            c.execute(
                "INSERT INTO config_global (clave, valor) VALUES ('correos_vip', ?) ON CONFLICT(clave) DO UPDATE SET valor = excluded.valor",
                (vip_cfg,),
            )
            c.execute("INSERT INTO config_global (clave, valor) VALUES ('instalacion_gp_v7', 'si')")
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


# AUTODETECCION INTELIGENTE DEL SERVIDOR DE CORREO POR DNS (MX)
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
    mx_principal = mx_hosts[0] if mx_hosts else ""

    if "google.com" in mx_texto or "googlemail.com" in mx_texto:
        return {
            "imap": "imap.gmail.com",
            "smtp": "smtp.gmail.com",
            "proveedor": "Google Workspace (Gmail Corporativo)",
            "mx": mx_principal,
            "ayuda": "Google Workspace pide una Contrasena de Aplicacion de 16 letras (entra a ese correo -> myaccount.google.com/apppasswords).",
            "candidatos": ["imap.gmail.com"],
        }
    if "outlook.com" in mx_texto:
        return {
            "imap": "outlook.office365.com",
            "smtp": "smtp.office365.com",
            "proveedor": "Microsoft 365 / Outlook Corporativo",
            "mx": mx_principal,
            "ayuda": "Microsoft 365 requiere tener IMAP habilitado o usar una Contrasena de Aplicacion de cuenta Microsoft.",
            "candidatos": ["outlook.office365.com", "imap-mail.outlook.com"],
        }
    if "titan.email" in mx_texto:
        return {
            "imap": "imap.titan.email",
            "smtp": "smtp.titan.email",
            "proveedor": "Titan Email",
            "mx": mx_principal,
            "ayuda": "Si rechaza la clave, abre tu correo en app.titan.email -> Configuracion -> Habilitar Titan en otras aplicaciones.",
            "candidatos": ["imap.titan.email"],
        }
    if "hostinger" in mx_texto:
        return {
            "imap": "imap.hostinger.com",
            "smtp": "smtp.hostinger.com",
            "proveedor": "Hostinger Mail",
            "mx": mx_principal,
            "ayuda": "",
            "candidatos": ["imap.hostinger.com", "imap.titan.email"],
        }
    if "mi.com.co" in mx_texto:
        return {
            "imap": "imap.mi.com.co",
            "smtp": "smtp.mi.com.co",
            "proveedor": "Mi.com.co",
            "mx": mx_principal,
            "ayuda": "",
            "candidatos": ["imap.mi.com.co"],
        }
    if "zoho" in mx_texto:
        return {
            "imap": "imappro.zoho.com",
            "smtp": "smtppro.zoho.com",
            "proveedor": "Zoho Mail",
            "mx": mx_principal,
            "ayuda": "Si tienes verificacion en 2 pasos en Zoho, crea una Contrasena de Aplicacion en Zoho Accounts.",
            "candidatos": ["imappro.zoho.com", "imap.zoho.com"],
        }
    if "secureserver.net" in mx_texto:
        return {
            "imap": "imap.secureserver.net",
            "smtp": "smtpout.secureserver.net",
            "proveedor": "GoDaddy Mail",
            "mx": mx_principal,
            "ayuda": "",
            "candidatos": ["imap.secureserver.net", "outlook.office365.com"],
        }
    if "emailsrvr.com" in mx_texto:
        return {
            "imap": "secure.emailsrvr.com",
            "smtp": "secure.emailsrvr.com",
            "proveedor": "Rackspace Email",
            "mx": mx_principal,
            "ayuda": "",
            "candidatos": ["secure.emailsrvr.com"],
        }

    posibles = [h for h in [mx_principal, f"imap.{dominio}", dominio, f"correo.{dominio}", f"mail.{dominio}"] if h and host_existe_en_dns(h)]
    mejor = posibles[0] if posibles else dominio
    return {
        "imap": mejor,
        "smtp": mejor,
        "proveedor": f"Servidor propio ({mejor})",
        "mx": mx_principal or "Sin MX publico",
        "ayuda": "",
        "candidatos": posibles + ["imap.titan.email", "imap.hostinger.com", "imap.mi.com.co", "imap.gmail.com", "outlook.office365.com"],
    }


def obtener_cuentas_configuradas():
    nombres_def = {1: "V1", 2: "V2", 3: "VA"}
    cuentas = []
    for idx in range(1, 25):
        usr = str(leer_secreto(f"CORREO_{idx}_USER", "") or "").strip().rstrip(".")
        pwd = str(leer_secreto(f"CORREO_{idx}_PASS", "") or "").strip()
        if usr and pwd and not pwd.startswith(("PEGA_AQUI", "ESCRIBE_AQUI", "xxxx", "yyyy")):
            nom_d = nombres_def.get(idx, f"V{idx}")
            nombre = str(leer_secreto(f"CORREO_{idx}_NOMBRE", nom_d) or nom_d).strip()
            srv_cfg = str(leer_secreto(f"CORREO_{idx}_IMAP", "") or "").strip()
            smtp_cfg = str(leer_secreto(f"CORREO_{idx}_SMTP", "") or "").strip()
            dominio = usr.split("@")[-1].lower() if "@" in usr else ""
            info_mx = descubrir_servidor_por_mx(dominio) if dominio else {}

            # Si el servidor puesto en Secrets (ej. mail.gpesas.com) no existe en DNS, usar el autodetectado por MX
            if not srv_cfg or not host_existe_en_dns(srv_cfg):
                servidor_final = info_mx.get("imap", srv_cfg or "imap.gmail.com")
                autodetectado = True
            else:
                servidor_final = srv_cfg
                autodetectado = False

            smtp_final = smtp_cfg if (smtp_cfg and host_existe_en_dns(smtp_cfg)) else info_mx.get("smtp", "")
            col_d = PALETA_CORREOS[(idx - 1) % len(PALETA_CORREOS)]
            color = str(leer_secreto(f"CORREO_{idx}_COLOR", col_d) or col_d).strip()
            cuentas.append({
                "nombre": nombre,
                "servidor": servidor_final,
                "servidor_original": srv_cfg,
                "autodetectado": autodetectado,
                "proveedor_mx": info_mx.get("proveedor", ""),
                "mx_raw": info_mx.get("mx", ""),
                "ayuda_mx": info_mx.get("ayuda", ""),
                "candidatos_imap": info_mx.get("candidatos", []),
                "smtp": smtp_final,
                "usuario": usr,
                "clave": pwd,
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


def deducir_servidor_smtp(cuenta_cfg):
    if cuenta_cfg.get("smtp") and host_existe_en_dns(cuenta_cfg["smtp"]):
        return cuenta_cfg["smtp"]
    imap_h = cuenta_cfg["servidor"].lower()
    for k_dom, v_smtp in [
        ("gmail.com", "smtp.gmail.com"),
        ("office365.com", "smtp.office365.com"),
        ("outlook", "smtp.office365.com"),
        ("titan.email", "smtp.titan.email"),
        ("hostinger", "smtp.hostinger.com"),
        ("mi.com.co", "smtp.mi.com.co"),
        ("imappro.zoho", "smtppro.zoho.com"),
        ("zoho", "smtp.zoho.com"),
        ("secureserver.net", "smtpout.secureserver.net"),
    ]:
        if k_dom in imap_h:
            return v_smtp
    if imap_h.startswith("imap."):
        posible = "smtp." + imap_h[5:]
        if host_existe_en_dns(posible):
            return posible
    return cuenta_cfg["servidor"]


def enviar_correo_smtp(cuenta_cfg, destinatarios_str, asunto, mensaje_texto, archivos_adjuntos=None, html_body=None):
    msg = EmailMessage()
    msg["From"] = cuenta_cfg["usuario"]
    lista_dest = [d.strip() for d in re.split(r"[,;]+", destinatarios_str) if d.strip()]
    msg["To"] = ", ".join(lista_dest)
    msg["Subject"] = asunto
    msg.set_content(mensaje_texto)
    if html_body:
        msg.add_alternative(html_body, subtype="html")

    if archivos_adjuntos:
        for arch in archivos_adjuntos:
            contenido = arch.getvalue()
            mime_full = arch.type or "application/octet-stream"
            partes_m = mime_full.split("/", 1)
            msg.add_attachment(
                contenido,
                maintype=partes_m[0],
                subtype=partes_m[1] if len(partes_m) > 1 else "octet-stream",
                filename=arch.name,
            )

    host_smtp = deducir_servidor_smtp(cuenta_cfg)
    errores = []
    orden_puertos = [587, 465] if "office365" in host_smtp.lower() else [465, 587]
    ctx_flex = ssl.create_default_context()
    ctx_flex.check_hostname = False
    ctx_flex.verify_mode = ssl.CERT_NONE

    for puerto in orden_puertos:
        try:
            if puerto == 465:
                with smtplib.SMTP_SSL(host_smtp, 465, context=ctx_flex, timeout=18) as server:
                    server.login(cuenta_cfg["usuario"], cuenta_cfg["clave"])
                    server.send_message(msg)
                return True, "Correo enviado correctamente."
            else:
                with smtplib.SMTP(host_smtp, 587, timeout=18) as server:
                    server.ehlo()
                    server.starttls(context=ctx_flex)
                    server.ehlo()
                    server.login(cuenta_cfg["usuario"], cuenta_cfg["clave"])
                    server.send_message(msg)
                return True, "Correo enviado correctamente."
        except Exception as e:
            errores.append(f"Puerto {puerto} ({host_smtp}): {e}")
    return False, " | ".join(errores)


def diagnosticar_cuenta_imap(cuenta_cfg):
    srv = cuenta_cfg["servidor"]
    usr = cuenta_cfg["usuario"]
    pwd = cuenta_cfg["clave"]
    ayuda = cuenta_cfg.get("ayuda_mx", "")
    prov = cuenta_cfg.get("proveedor_mx", "")

    candidatos = [srv] + [c for c in cuenta_cfg.get("candidatos_imap", []) if c != srv]
    ultimo_err = ""
    for cand in candidatos:
        if not host_existe_en_dns(cand):
            continue
        try:
            m = conectar_imap_seguro(cand, timeout=10)
            m.login(usr, pwd)
            m.logout()
            extra = f" (Servidor real detectado: {cand} - {prov})" if cand != cuenta_cfg.get("servidor_original") else ""
            return True, f"Conectado perfecto con {cand}{extra}"
        except Exception as e:
            ultimo_err = str(e)

    msg_base = f"Proveedor detectado para tu dominio: {prov or 'Desconocido'} (Servidor: {srv}). Respuesta del servidor: {ultimo_err}"
    if ayuda:
        msg_base += f" -> SOLUCION: {ayuda}"
    return False, msg_base


# SISTEMA DE CAMBIO DE CONTRASENA POR CORREO + AVISO A VENTAS3@GPESAS.COM
def elegir_cuenta_sistema(cuentas):
    if not cuentas:
        return None
    for c in cuentas:
        if c["usuario"].lower() == CORREO_AVISO_ADMIN.lower():
            return c
    return cuentas[0]


def solicitar_codigo_cambio_clave(username_in, correo_ingresado, cuentas):
    u_clean = username_in.strip().lower()
    cor_in = correo_ingresado.strip().lower()
    if not u_clean:
        return False, "Escribe tu nombre de usuario."

    with sqlite3.connect(DB_PATH, timeout=15) as conn:
        fila = conn.execute("SELECT username, nombre, correo_usuario FROM usuarios WHERE lower(username) = ?", (u_clean,)).fetchone()
        if not fila:
            return False, "Ese usuario no existe en el sistema."
        u_real, nom_real, cor_guardado = fila[0], fila[1], (fila[2] or "").strip().lower()

        if cor_guardado:
            if cor_in and cor_in != cor_guardado:
                return False, "El correo escrito no coincide con el correo registrado para este usuario."
            destino_final = cor_guardado
        else:
            if not cor_in or "@" not in cor_in:
                return False, "Escribe tu correo electronico valido para enviarte el enlace de cambio."
            conn.execute("UPDATE usuarios SET correo_usuario = ? WHERE username = ?", (cor_in, u_real))
            conn.commit()
            destino_final = cor_in

    cuenta_envio = elegir_cuenta_sistema(cuentas)
    if not cuenta_envio:
        return False, "Primero debe quedar conectado el correo corporativo (V1 o V2) para poder enviar correos de verificacion."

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
        f'Cambiar mi contrasena ahora</a></p>'
        if enlace
        else ""
    )

    texto_plano = (
        f"Hola {nom_real},\n\n"
        f"Solicitaste cambiar tu contrasena en el Buscador Global Parts SAS.\n"
        f"Tu codigo de verificacion es: {codigo}\n"
        + (f"O abre este enlace directo: {enlace}\n" if enlace else "")
        + "\nValido por 30 minutos."
    )
    html_correo = f"""
    <div style="font-family:Arial,sans-serif; max-width:520px; padding:20px; border:1px solid #e2e8f0; border-radius:12px;">
        <h2 style="color:#0f172a; margin-top:0;">Cambio de Contrasena — Global Parts SAS</h2>
        <p>Hola <strong>{html.escape(nom_real)}</strong> (usuario: <code>{html.escape(u_real)}</code>),</p>
        <p>Haz clic en el siguiente boton para escribir tu nueva contrasena directamente:</p>
        {boton_html}
        <p>O ingresa este codigo de 6 digitos en la pantalla del buscador:</p>
        <div style="background:#f1f5f9; padding:14px; font-size:24px; font-weight:bold; letter-spacing:4px; text-align:center; border-radius:8px; color:#0f172a;">
            {codigo}
        </div>
        <p style="font-size:12px; color:#64748b; margin-top:18px;">Este enlace/codigo vence en 30 minutos.</p>
    </div>
    """

    ok, det = enviar_correo_smtp(
        cuenta_envio,
        destino_final,
        "Codigo y enlace para cambiar tu contrasena - Global Parts SAS",
        texto_plano,
        html_body=html_correo,
    )
    if not ok:
        return False, f"No se pudo enviar el correo de verificacion: {det}"
    return True, f"Enviamos un enlace y codigo de 6 digitos a {destino_final}. Revisa tu bandeja de entrada."


def aplicar_cambio_clave_verificado(nueva_clave, cuentas, token_url="", username_in="", codigo_in=""):
    nueva_limpia = nueva_clave.strip()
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
            return False, "El codigo o enlace no es valido."
        tok_id, u_real, cor_dest, exp_ts, usado = fila_t
        if usado:
            return False, "Este enlace o codigo ya fue utilizado."
        if ahora_ts > exp_ts:
            return False, "El codigo o enlace ya expiro (supero 30 minutos). Solicita uno nuevo."

        fila_u = conn.execute("SELECT nombre FROM usuarios WHERE username = ?", (u_real,)).fetchone()
        nom_real = fila_u[0] if fila_u else u_real

        conn.execute(
            "UPDATE usuarios SET password_hash = ?, clave_visible = ? WHERE username = ?",
            (hash_clave(nueva_limpia), nueva_limpia, u_real),
        )
        conn.execute("UPDATE tokens_clave SET usado = 1 WHERE token = ?", (tok_id,))
        conn.commit()

    # Notificar por correo a ventas3@gpesas.com
    estado_notif = "Pendiente (sin correo activo)"
    cuenta_envio = elegir_cuenta_sistema(cuentas)
    fecha_txt = hora_actual_texto()
    if cuenta_envio:
        cuerpo_aviso = (
            f"Notificacion automatica del Buscador Global Parts SAS:\n\n"
            f"- Trabajador: {nom_real}\n"
            f"- Usuario: {u_real}\n"
            f"- Correo verificado: {cor_dest}\n"
            f"- Nueva contrasena registrada: {nueva_limpia}\n"
            f"- Fecha y hora: {fecha_txt}\n\n"
            f"La casilla de clave en tu Panel Administrador ya se actualizo automaticamente."
        )
        ok_n, _ = enviar_correo_smtp(
            cuenta_envio,
            CORREO_AVISO_ADMIN,
            f"Aviso Admin: {nom_real} ({u_real}) cambio su contrasena",
            cuerpo_aviso,
        )
        estado_notif = f"Enviado a {CORREO_AVISO_ADMIN}" if ok_n else "Error SMTP al notificar"

    with sqlite3.connect(DB_PATH, timeout=15) as conn:
        conn.execute(
            "INSERT INTO historial_claves (fecha_hora, username, nombre, correo_usuario, nueva_clave, notificado) VALUES (?, ?, ?, ?, ?, ?)",
            (fecha_txt, u_real, nom_real, cor_dest, nueva_limpia, estado_notif),
        )
        conn.commit()

    registrar_actividad(u_real, nom_real, "Cambio su contrasena por correo")
    return True, "Tu contrasena se actualizo correctamente. Ya puedes ingresar con tu nueva clave."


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

# PANTALLA DIRECTA CUANDO EL USUARIO ABRE EL ENLACE DESDE SU CORREO (?reset_token=...)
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


@st.dialog("🔑 Cambiar mi Contrasena por Correo")
def abrir_dialogo_cambio_clave(usuario_fijo="", correo_fijo=""):
    st.caption("Te enviaremos un enlace y un codigo de 6 digitos a tu correo para confirmar el cambio.")
    with st.form("form_pedir_codigo"):
        u_sol = st.text_input("Usuario:", value=usuario_fijo, disabled=bool(usuario_fijo))
        c_sol = st.text_input(
            "Tu correo electronico:",
            value=correo_fijo,
            placeholder="ejemplo@correo.com",
        )
        if st.form_submit_button("📨 Enviar enlace y codigo a mi correo", use_container_width=True):
            usr_usar = usuario_fijo if usuario_fijo else u_sol
            ok_s, msg_s = solicitar_codigo_cambio_clave(usr_usar, c_sol, cuentas_reales)
            if ok_s:
                st.success(msg_s)
            else:
                st.error(msg_s)

    st.divider()
    st.markdown("**¿Ya recibiste el codigo de 6 digitos en tu correo?**")
    with st.form("form_validar_codigo"):
        u_val = st.text_input("Confirma tu usuario:", value=usuario_fijo, disabled=bool(usuario_fijo))
        cod_val = st.text_input("Codigo de 6 digitos recibido:")
        clv_nueva = st.text_input("Nueva contrasena:", type="password")
        if st.form_submit_button("✅ Cambiar Contrasena", use_container_width=True):
            usr_v = usuario_fijo if usuario_fijo else u_val
            ok_c, msg_c = aplicar_cambio_clave_verificado(clv_nueva, cuentas_reales, username_in=usr_v, codigo_in=cod_val)
            if ok_c:
                st.success(msg_c)
            else:
                st.error(msg_c)


# LOGIN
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
.badge-cuenta {{ display: inline-block; padding: 3px 11px; border-radius: 999px; color: #fff; font-size: 12px; font-weight: 700; margin-right: 8px; }}
.badge-vip {{ display: inline-block; background: #fef3c7; color: #b45309; border: 1px solid #f59e0b; padding: 2px 9px; border-radius: 999px; font-size: 12px; font-weight: 800; margin-right: 8px; }}
.fecha-derecha {{ float: right; font-size: 13px; font-weight: 600; color: #475569; }}
.preview-hover {{ max-height: 0; opacity: 0; overflow: hidden; transition: all 0.22s ease-in-out; background: #0f172a; color: #f8fafc; border-radius: 8px; padding: 0 14px; }}
.fila-correo:hover .preview-hover {{ max-height: 170px; opacity: 1; padding: 11px 14px; margin-top: 10px; }}
.precio-destacado {{ color: #4ade80; font-size: 18px; font-weight: 800; }}
.cabecera-lector {{ background: #fff; color: #0f172a; border-radius: 14px 14px 0 0; padding: 22px 26px 16px 26px; border-bottom: 1px solid #e2e8f0; box-shadow: 0 6px 20px rgba(0,0,0,0.15); }}
.avatar-remitente {{ width: 44px; height: 44px; border-radius: 50%; background: #2563eb; color: #fff; display: inline-flex; align-items: center; justify-content: center; font-weight: 800; font-size: 19px; margin-right: 14px; }}
.casilla-clave {{ background: #f1f5f9; border: 1px solid #94a3b8; color: #0f172a; padding: 3px 10px; border-radius: 6px; font-family: monospace; font-weight: 700; }}
</style>
""", unsafe_allow_html=True)

vip_guardados = obtener_config_global("correos_vip", leer_secreto("CORREOS_VIP", VIP_POR_DEFECTO) or VIP_POR_DEFECTO)
lista_vip = [c.strip().lower() for c in vip_guardados.splitlines() if c.strip()]


@st.dialog("Enviar Correo Electronico", width="large")
def abrir_ventana_redactar(dest_ini="", asunto_ini="", cuerpo_ini="", cuenta_sug=""):
    if not cuentas_reales:
        st.warning("Primero conecta tus correos en Secrets para enviar mensajes reales.")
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
        if st.form_submit_button("Enviar Correo Ahora", use_container_width=True):
            if not para_in.strip() or not asunto_in.strip():
                st.error("Escribe destinatario y asunto.")
            elif not cuentas_reales:
                st.error("Conecta tus correos primero.")
            else:
                cfg_o = cuentas_reales[opciones_origen.index(cuenta_sel)]
                with st.spinner(f"Enviando desde {cfg_o['usuario']}..."):
                    ok, det = enviar_correo_smtp(cfg_o, para_in.strip(), asunto_in.strip(), mensaje_in, adj_in)
                if ok:
                    registrar_envio_db(datos_usr["username"], datos_usr["nombre"], f"{cfg_o['nombre']} ({cfg_o['usuario']})", para_in.strip(), asunto_in.strip())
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
                    adjuntos.append({"nombre": decodificar_texto(nom_arch), "datos": datos_b, "mime": part.get_content_type() or "application/octet-stream"})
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


def buscar_en_cuenta_imap(cuenta_cfg, termino, limite=25):
    encontrados = []
    candidatos = [cuenta_cfg["servidor"]] + [c for c in cuenta_cfg.get("candidatos_imap", []) if c != cuenta_cfg["servidor"]]
    mail = None
    ultimo_err = ""
    for cand in candidatos:
        if not host_existe_en_dns(cand):
            continue
        try:
            m = conectar_imap_seguro(cand, timeout=16)
            m.login(cuenta_cfg["usuario"], cuenta_cfg["clave"])
            mail = m
            break
        except Exception as e:
            ultimo_err = str(e)

    if mail is None:
        st.warning(f"No se pudo revisar {cuenta_cfg['nombre']} ({cuenta_cfg['usuario']}): {ultimo_err}")
        return encontrados

    try:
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
                "precio": precio_d,
                "fragmento": frag,
            })
        mail.logout()
    except Exception as e:
        st.warning(f"Error leyendo mensajes en {cuenta_cfg['nombre']}: {e}")
    return encontrados


def obtener_datos_prueba(termino):
    ejemplos = [
        {
            "cuenta": "V1",
            "color_cuenta": "#2563eb",
            "correo_destino": "Ventas@gpesas.com",
            "remitente": "Agconparts Sales 1 <sales1@agconparts.com>",
            "asunto": "Quote #4892 - Parts Inquiry Global Parts SAS",
            "fecha": "04/12/2026 09:15 AM",
            "timestamp": 1796393700,
            "cuerpo_html": "<p>Best pricing:</p><table><tr><th>Part</th><th>Description</th><th>Price</th></tr><tr><td>RE504836</td><td>Oil Filter</td><td>USD 28.50</td></tr><tr><td>AT367840</td><td>Hydraulic Pump</td><td>USD 540.00</td></tr></table>",
            "cuerpo_txt": "",
            "adjuntos": [],
        },
        {
            "cuenta": "V2",
            "color_cuenta": "#059669",
            "correo_destino": "ventas3@gpesas.com",
            "remitente": "Agconparts Sales 2 <sales2@agconparts.com>",
            "asunto": "RE: Solicitud cotizacion urgente",
            "fecha": "03/12/2026 04:40 PM",
            "timestamp": 1796334000,
            "cuerpo_html": "<p>Oferta actualizada: RE504836 en USD 26.90 entrega inmediata.</p>",
            "cuerpo_txt": "",
            "adjuntos": [],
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


# BARRA SUPERIOR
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
    with st.popover("⚙️", help="Ajustes de fondo, clave y sesion"):
        st.markdown(f"**{icono_u} {html.escape(datos_usr['nombre'])}**")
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

        if st.button("💾 Guardar fondo", use_container_width=True):
            with sqlite3.connect(DB_PATH, timeout=15) as conn:
                conn.execute(
                    "UPDATE usuarios SET fondo_tipo=?, fondo_valor=?, opacidad=? WHERE username=?",
                    (nuevo_t, nuevo_v, nueva_op, datos_usr["username"]),
                )
                conn.commit()
            st.rerun()

        st.divider()
        if st.button("🔑 Cambiar mi contrasena", use_container_width=True):
            abrir_dialogo_cambio_clave(datos_usr["username"], datos_usr["correo_usuario"])

        if st.button("🚪 Cerrar sesion", use_container_width=True):
            registrar_actividad(datos_usr["username"], datos_usr["nombre"], "Cerro sesion")
            st.session_state["usuario_actual"] = None
            st.session_state["vista_admin"] = False
            st.session_state["correo_abierto"] = None
            st.rerun()


modo_demo_cfg = obtener_config_global("modo_demo", "auto")
modo_demo = (len(cuentas_reales) == 0) if modo_demo_cfg == "auto" else (modo_demo_cfg == "si")

# PANEL DE ADMINISTRADOR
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
            {"Fecha y Hora": fh, "Nombre": nom, "Usuario": usr, "Referencia": ref, "Resultados": cant}
            for fh, nom, usr, ref, cant in filas_h
            if f_emp == "Todos" or f_emp == f"{nom} ({usr})"
        ]
        cd1, cd2 = st.columns([2, 1])
        with cd1:
            buf = io.StringIO()
            wr = csv.DictWriter(buf, fieldnames=["Fecha y Hora", "Nombre", "Usuario", "Referencia", "Resultados"])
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
                n_cor = st.text_input("Correo personal del trabajador (para cambio de clave):", value=cor_s).strip().lower()
                n_pwd = st.text_input("Contrasena actual (puedes editarla aqui):", value=clv_s).strip()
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
                c_cor = st.text_input("Correo del trabajador:").strip().lower()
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
        st.markdown("#### 👥 Casilla de Usuarios y Contrasenas Actuales")
        for u_id, u_nom, u_rol, u_fon, u_cor, u_clv in lista_u:
            ca, cb = st.columns([5.2, 0.8])
            with ca:
                ins = f"{ICONO_ADMIN} Admin" if u_rol == "admin" else f"{ICONO_USER} Empleado"
                cor_txt = html.escape(u_cor) if u_cor else "Sin correo asignado"
                clv_txt = html.escape(u_clv) if u_clv else "(Asignada previamente)"
                st.markdown(
                    f"<div style='background:#fff; color:#0f172a; padding:10px 14px; border-radius:8px; margin-bottom:7px; display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap;'>"
                    f"<div><strong>{html.escape(u_nom)}</strong> — Usuario: <code>{html.escape(u_id)}</code> | {ins} | 📧 {cor_txt}</div>"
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
                        "Correo Verificado": r[3],
                        "Nueva Clave": r[4],
                        "Aviso a ventas3@gpesas.com": r[5],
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
            st.markdown(f"#### 📧 Estado de tus Correos ({len(cuentas_reales)} activos)")
            if cuentas_reales:
                for ci in cuentas_reales:
                    nota_auto = f" — Proveedor detectado: {ci['proveedor_mx']} ({ci['servidor']})" if ci.get("proveedor_mx") else f" ({ci['servidor']})"
                    st.markdown(
                        f"<div style='margin-bottom:8px;'><span class='badge-cuenta' style='background:{ci['color']};'>📥 {html.escape(ci['nombre'])} · {html.escape(ci['usuario'])}</span>"
                        f"<small style='color:#cbd5e1;'>{html.escape(nota_auto)}</small></div>",
                        unsafe_allow_html=True,
                    )
                if st.button("🔌 Probar conexion de mis correos ahora", use_container_width=True):
                    for ci in cuentas_reales:
                        with st.spinner(f"Probando {ci['nombre']} ({ci['servidor']})..."):
                            ok_c, msg_c = diagnosticar_cuenta_imap(ci)
                        if ok_c:
                            st.success(f"{ci['nombre']}: {msg_c}")
                        else:
                            st.error(f"{ci['nombre']}: {msg_c}")
            else:
                st.info("Revisa las claves de V1 y V2 en Streamlit -> Settings -> Secrets.")
            st.divider()
            arch_l = st.file_uploader("Cambiar logo oficial (PNG/JPG)", type=["png", "jpg", "jpeg"])
            if arch_l and st.button("Actualizar Logo", use_container_width=True):
                guardar_config_global("logo_empresa_b64", base64.b64encode(arch_l.read()).decode())
                guardar_config_global("logo_empresa_mime", arch_l.type)
                st.rerun()
        with cc2:
            st.markdown("#### ⭐ Proveedores Frecuentes")
            n_vip = st.text_area("Un correo por linea:", value=vip_guardados, height=120)
            act_demo = st.toggle("Modo Prueba (Datos simulados)", value=modo_demo)
            if st.button("Guardar Proveedores y Modo", use_container_width=True):
                guardar_config_global("correos_vip", n_vip)
                guardar_config_global("modo_demo", "si" if act_demo else "no")
                st.success("Configuracion guardada.")
                st.rerun()
    st.stop()


# BUSCADOR CENTRAL
_, col_centro, _ = st.columns([1, 2.2, 1])
with col_centro:
    mostrar_logo_empresa(250)
    with st.form("barra_buscadora"):
        ci, cb = st.columns([4, 1])
        with ci:
            termino_input = st.text_input("Referencia", placeholder="Escribe la referencia a buscar (ej: RE504836) y presiona Enter...", label_visibility="collapsed")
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
            encontrados = obtener_datos_prueba(ref_limpia)
        elif not cuentas_reales:
            st.error("No hay correos activos en Secrets.")
            encontrados = []
        else:
            encontrados = []
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(cuentas_reales))) as pool:
                tareas = [pool.submit(buscar_en_cuenta_imap, cfg, ref_limpia) for cfg in cuentas_reales]
                for t in concurrent.futures.as_completed(tareas):
                    encontrados.extend(t.result())

        for it in encontrados:
            it["es_vip"] = any(vip in it["remitente"].lower() for vip in lista_vip)
        encontrados.sort(key=lambda x: (x["es_vip"], x["timestamp"]), reverse=True)
        st.session_state["resultados"] = encontrados
        registrar_busqueda_db(datos_usr["username"], datos_usr["nombre"], ref_limpia.upper(), len(encontrados))
        registrar_actividad(datos_usr["username"], datos_usr["nombre"], f"Busco: {ref_limpia.upper()} ({len(encontrados)} res.)")


# LECTOR INTEGRADO DEL CORREO
correo_actual = st.session_state["correo_abierto"]
ref_actual = st.session_state["ultima_ref"]

if correo_actual is not None:
    nom_rem, em_rem = parseaddr(correo_actual["remitente"])
    nom_mostrar = nom_rem if nom_rem else em_rem
    inicial = (nom_mostrar or "C")[0].upper()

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
        st.success(f"Referencia: `{ref_actual.upper()}`  |  Precio: **{correo_actual['precio']}**")

    et_vip = '<span class="badge-vip">⭐ PROVEEDOR FRECUENTE</span>' if correo_actual.get("es_vip") else ""
    st.markdown(
        f'<div class="cabecera-lector">'
        f'<div style="margin-bottom:12px;"><span class="badge-cuenta" style="background:{correo_actual["color_cuenta"]};">📥 {html.escape(correo_actual["cuenta"])} · {html.escape(correo_actual["correo_destino"])}</span>{et_vip}</div>'
        f'<div style="font-size:22px; font-weight:800; margin-bottom:16px; color:#0f172a;">{html.escape(correo_actual["asunto"])}</div>'
        f'<div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap;">'
        f'<div style="display:flex; align-items:center;"><div class="avatar-remitente">{html.escape(inicial)}</div>'
        f'<div><div style="font-weight:700; font-size:15px;">{html.escape(nom_mostrar)} <span style="font-weight:400; color:#64748b;">&lt;{html.escape(em_rem)}&gt;</span></div>'
        f'<div style="font-size:13px; color:#64748b;">Recibido en: {html.escape(correo_actual["cuenta"])} ({html.escape(correo_actual["correo_destino"])})</div></div></div>'
        f'<div style="font-size:13.5px; font-weight:600; color:#475569;">📅 {html.escape(correo_actual["fecha"])}</div></div></div>',
        unsafe_allow_html=True,
    )

    if correo_actual["adjuntos"]:
        cols_a = st.columns(min(len(correo_actual["adjuntos"]), 4))
        for i, adj in enumerate(correo_actual["adjuntos"]):
            with cols_a[i % 4]:
                st.download_button(f"📎 {adj['nombre']}", data=adj["datos"], file_name=adj["nombre"], mime=adj["mime"], key=f"adj_{i}", use_container_width=True)

    components.html(preparar_lector_html(correo_actual["cuerpo_html"], correo_actual["cuerpo_txt"], ref_actual), height=520, scrolling=True)

elif ref_actual:
    resultados = st.session_state["resultados"]
    ct, cf = st.columns([3, 2])
    with ct:
        st.markdown(f"### Cotizaciones para `{ref_actual.upper()}` ({len(resultados)})")
    with cf:
        etiq_c = sorted(list({f"{r['cuenta']} · {r['correo_destino']}" for r in resultados}))
        filtro = st.selectbox("Filtrar:", ["Todos", "⭐ Solo Frecuentes"] + etiq_c, label_visibility="collapsed")

    lista_f = resultados
    if filtro == "⭐ Solo Frecuentes":
        lista_f = [r for r in resultados if r["es_vip"]]
    elif filtro != "Todos":
        lista_f = [r for r in resultados if f"{r['cuenta']} · {r['correo_destino']}" == filtro]

    if not lista_f:
        st.warning("No se encontraron cotizaciones en los correos conectados.")

    for idx, item in enumerate(lista_f):
        cl_vip = "fila-vip" if item["es_vip"] else ""
        in_vip = '<span class="badge-vip">⭐ PROVEEDOR FRECUENTE</span>' if item["es_vip"] else ""
        ic_adj = " 📎" if item["adjuntos"] else ""
        cue_s = html.escape(f"{item['cuenta']} · {item['correo_destino']}")

        tarjeta = (
            f'<div class="fila-correo {cl_vip}">'
            f'<div><span class="badge-cuenta" style="background:{item["color_cuenta"]};">📥 {cue_s}</span>{in_vip}<span class="fecha-derecha">📅 {html.escape(item["fecha"])}</span></div>'
            f'<div style="margin-top:8px; font-size:15.5px;"><strong>{html.escape(item["remitente"])}</strong> — {html.escape(item["asunto"])}{ic_adj}</div>'
            f'<div style="font-size:12px; color:#64748b; margin-top:4px;">🖱️ Pasa el cursor encima para ver referencia y precio</div>'
            f'<div class="preview-hover">'
            f'<div>🔎 <strong>Referencia:</strong> {html.escape(ref_actual.upper())} &nbsp;|&nbsp; 💰 <strong>Precio:</strong> <span class="precio-destacado">{html.escape(item["precio"])}</span></div>'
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
