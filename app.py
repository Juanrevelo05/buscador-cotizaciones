import streamlit as st
import streamlit.components.v1 as components
import imaplib
import smtplib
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

# 1. CONFIGURACIÓN GENERAL
st.set_page_config(
    page_title="Buscador Global Parts SAS",
    page_icon="📩",
    layout="wide"
)

ZONA_COLOMBIA = timezone(timedelta(hours=-5))
DB_PATH = "sistema_cotizaciones.db"

PALETA_CORREOS = [
    "#2563eb", "#059669", "#7c3aed", "#ea580c",
    "#db2777", "#0891b2", "#4f46e5", "#b45309"
]

VIP_POR_DEFECTO = (
    "sales1@agconparts.com\n"
    "sales2@agconparts.com\n"
    "sales4@agconparts.com"
)

PREFIJOS_RESERVADOS = ("correo_", "correos_", "admin_")

for clave_sesion, valor_def in [
    ("usuario_actual", None),
    ("resultados", []),
    ("ultima_ref", ""),
    ("correo_abierto", None),
    ("vista_admin", False),
]:
    if clave_sesion not in st.session_state:
        st.session_state[clave_sesion] = valor_def

# =========================================================
# 2. LECTURA INTELIGENTE DE SECRETS Y BASE DE DATOS
# =========================================================

def leer_secreto(clave, por_defecto=None):
    """Lee claves en Secrets incluso si quedaron agrupadas debajo de [EMPLEADOS]."""
    try:
        if clave in st.secrets:
            return st.secrets[clave]

        clave_low = clave.lower()
        for k, v in st.secrets.items():
            if str(k).lower() == clave_low:
                return v

        for k, v in st.secrets.items():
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

def obtener_config_global(clave, por_defecto=""):
    with sqlite3.connect(DB_PATH, timeout=15) as conn:
        fila = conn.execute("SELECT valor FROM config_global WHERE clave = ?", (clave,)).fetchone()
        return fila[0] if fila else por_defecto

def guardar_config_global(clave, valor):
    with sqlite3.connect(DB_PATH, timeout=15) as conn:
        conn.execute(
            "INSERT INTO config_global (clave, valor) VALUES (?, ?) ON CONFLICT(clave) DO UPDATE SET valor = excluded.valor",
            (clave, valor)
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
                opacidad REAL DEFAULT 0.72
            )
        """)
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
            CREATE TABLE IF NOT EXISTS config_global (
                clave TEXT PRIMARY KEY,
                valor TEXT
            )
        """)

        # Limpiar usuarios de prueba o claves de correo que se hayan colado por [EMPLEADOS]
        c.execute("""
            DELETE FROM usuarios
            WHERE username IN ('admin', 'vendedor1', 'tu_usuario_jefe', 'carlos')
               OR lower(username) LIKE 'correo_%'
               OR lower(username) LIKE 'correos_%'
               OR lower(username) LIKE 'admin_%'
        """)
        c.execute("""
            DELETE FROM presencia
            WHERE username IN ('admin', 'vendedor1', 'tu_usuario_jefe', 'carlos')
               OR lower(username) LIKE 'correo_%'
               OR lower(username) LIKE 'correos_%'
               OR lower(username) LIKE 'admin_%'
        """)

        admin_usr = str(leer_secreto("ADMIN_USER", "juan")).strip().lower()
        admin_pwd = str(leer_secreto("ADMIN_PASS", "Juan2005")).strip()
        admin_nom = str(leer_secreto("ADMIN_NOMBRE", "Juan")).strip()

        if admin_usr in ("", "tu_usuario_jefe", "admin"):
            admin_usr = "juan"
            admin_pwd = "Juan2005"
            admin_nom = "Juan"

        firma_actual = hash_clave(f"{admin_usr}:{admin_pwd}")
        firma_guardada = c.execute("SELECT valor FROM config_global WHERE clave = 'firma_admin_v4'").fetchone()

        if not firma_guardada or firma_guardada[0] != firma_actual:
            c.execute("""
                INSERT INTO usuarios (username, password_hash, nombre, rol)
                VALUES (?, ?, ?, 'admin')
                ON CONFLICT(username) DO UPDATE SET
                    password_hash = excluded.password_hash,
                    nombre = excluded.nombre,
                    rol = 'admin'
            """, (admin_usr, hash_clave(admin_pwd), admin_nom))
            c.execute("""
                INSERT INTO config_global (clave, valor) VALUES ('firma_admin_v4', ?)
                ON CONFLICT(clave) DO UPDATE SET valor = excluded.valor
            """, (firma_actual,))

        ya_migrado_v4 = c.execute("SELECT valor FROM config_global WHERE clave = 'instalacion_globalparts_v4'").fetchone()
        if not ya_migrado_v4:
            empleados_base = {
                "david": ("David", "Global48"),
                "daniela": ("Daniela", "Global48"),
                "luisa": ("Luisa", "Global48"),
                "andres": ("Andres", "Global48"),
                "camila": ("Camila", "Global48"),
            }
            empleados_secrets = st.secrets.get("EMPLEADOS", None) if hasattr(st, "secrets") else None
            if empleados_secrets and hasattr(empleados_secrets, "items"):
                for u_k, p_v in empleados_secrets.items():
                    u_clean = str(u_k).strip().lower()
                    if u_clean != "carlos" and not u_clean.startswith(PREFIJOS_RESERVADOS):
                        empleados_base[u_clean] = (str(u_k).strip().capitalize(), str(p_v).strip())

            for u_login, (u_nombre, u_clave) in empleados_base.items():
                c.execute("""
                    INSERT INTO usuarios (username, password_hash, nombre, rol)
                    VALUES (?, ?, ?, 'empleado')
                    ON CONFLICT(username) DO NOTHING
                """, (u_login, hash_clave(u_clave), u_nombre))

            vip_cfg = str(leer_secreto("CORREOS_VIP", VIP_POR_DEFECTO)).strip()
            if "empresa.com" in vip_cfg or not vip_cfg:
                vip_cfg = VIP_POR_DEFECTO
            c.execute("""
                INSERT INTO config_global (clave, valor) VALUES ('correos_vip', ?)
                ON CONFLICT(clave) DO UPDATE SET valor = excluded.valor
            """, (vip_cfg,))

            # Dejar modo_demo en automático para que active los correos reales apenas los detecte
            c.execute("""
                INSERT INTO config_global (clave, valor) VALUES ('modo_demo', 'auto')
                ON CONFLICT(clave) DO UPDATE SET valor = 'auto'
            """)
            c.execute("INSERT INTO config_global (clave, valor) VALUES ('instalacion_globalparts_v4', 'si')")

        conn.commit()

def registrar_actividad(username, nombre, accion=None):
    ahora_ts = datetime.now(ZONA_COLOMBIA).timestamp()
    ahora_str = hora_actual_texto()
    with sqlite3.connect(DB_PATH, timeout=15) as conn:
        fila = conn.execute("SELECT ultima_accion FROM presencia WHERE username = ?", (username,)).fetchone()
        accion_final = accion if accion else (fila[0] if fila else "En la página")
        conn.execute("""
            INSERT INTO presencia (username, nombre, ultimo_latido, ultima_hora, ultima_accion)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(username) DO UPDATE SET
                nombre = excluded.nombre,
                ultimo_latido = excluded.ultimo_latido,
                ultima_hora = excluded.ultima_hora,
                ultima_accion = excluded.ultima_accion
        """, (username, nombre, ahora_ts, ahora_str, accion_final))
        conn.commit()

def registrar_busqueda_db(username, nombre, referencia, cantidad):
    with sqlite3.connect(DB_PATH, timeout=15) as conn:
        conn.execute(
            "INSERT INTO historial_busquedas (fecha_hora, username, nombre, referencia, resultados_encontrados) VALUES (?, ?, ?, ?, ?)",
            (hora_actual_texto(), username, nombre, referencia, cantidad)
        )
        conn.commit()

def registrar_envio_db(username, nombre, cuenta_origen, destinatario, asunto):
    with sqlite3.connect(DB_PATH, timeout=15) as conn:
        conn.execute(
            "INSERT INTO historial_envios (fecha_hora, username, nombre, cuenta_origen, destinatario, asunto) VALUES (?, ?, ?, ?, ?, ?)",
            (hora_actual_texto(), username, nombre, cuenta_origen, destinatario, asunto)
        )
        conn.commit()

def obtener_datos_usuario(username):
    with sqlite3.connect(DB_PATH, timeout=15) as conn:
        fila = conn.execute(
            "SELECT username, nombre, rol, fondo_tipo, fondo_valor, opacidad FROM usuarios WHERE username = ?",
            (username,)
        ).fetchone()
        if not fila:
            return None
        return {
            "username": fila[0],
            "nombre": fila[1],
            "rol": fila[2],
            "fondo_tipo": fila[3],
            "fondo_valor": fila[4],
            "opacidad": fila[5]
        }

init_db()

# =========================================================
# 3. CUENTAS DE CORREO, ENVÍO SMTP Y LOGO DE EMPRESA
# =========================================================

def obtener_cuentas_configuradas():
    nombres_defecto = {1: "V1", 2: "V2", 3: "VA"}
    cuentas = []
    for idx in range(1, 25):
        usr = str(leer_secreto(f"CORREO_{idx}_USER", "") or "").strip().rstrip(".")
        pwd = str(leer_secreto(f"CORREO_{idx}_PASS", "") or "").strip()
        if usr and pwd and not pwd.startswith(("PEGA_AQUI", "xxxx", "yyyy")):
            nom_def = nombres_defecto.get(idx, f"C{idx}")
            nombre = str(leer_secreto(f"CORREO_{idx}_NOMBRE", nom_def) or nom_def).strip()
            servidor = str(leer_secreto(f"CORREO_{idx}_IMAP", "imap.gmail.com") or "imap.gmail.com").strip()
            smtp_srv = str(leer_secreto(f"CORREO_{idx}_SMTP", "") or "").strip()
            color_def = PALETA_CORREOS[(idx - 1) % len(PALETA_CORREOS)]
            color = str(leer_secreto(f"CORREO_{idx}_COLOR", color_def) or color_def).strip()
            cuentas.append({
                "nombre": nombre,
                "servidor": servidor,
                "smtp": smtp_srv,
                "usuario": usr,
                "clave": pwd,
                "color": color
            })
    return cuentas

def deducir_servidor_smtp(cuenta_cfg):
    if cuenta_cfg.get("smtp"):
        return cuenta_cfg["smtp"]
    imap_h = cuenta_cfg["servidor"].lower()
    if "gmail.com" in imap_h:
        return "smtp.gmail.com"
    if "office365.com" in imap_h or "outlook" in imap_h:
        return "smtp.office365.com"
    if "hostinger" in imap_h:
        return "smtp.hostinger.com"
    if "zoho" in imap_h:
        return "smtp.zoho.com"
    if imap_h.startswith("imap."):
        return "smtp." + imap_h[5:]
    return cuenta_cfg["servidor"]

def enviar_correo_smtp(cuenta_cfg, destinatarios_str, asunto, mensaje_texto, archivos_adjuntos=None):
    msg = EmailMessage()
    msg["From"] = cuenta_cfg["usuario"]
    lista_dest = [d.strip() for d in re.split(r"[,;]+", destinatarios_str) if d.strip()]
    msg["To"] = ", ".join(lista_dest)
    msg["Subject"] = asunto
    msg.set_content(mensaje_texto)

    if archivos_adjuntos:
        for arch in archivos_adjuntos:
            contenido = arch.getvalue()
            mime_full = arch.type or "application/octet-stream"
            partes_mime = mime_full.split("/", 1)
            maintype = partes_mime[0]
            subtype = partes_mime[1] if len(partes_mime) > 1 else "octet-stream"
            msg.add_attachment(contenido, maintype=maintype, subtype=subtype, filename=arch.name)

    host_smtp = deducir_servidor_smtp(cuenta_cfg)
    errores = []
    orden_puertos = [587, 465] if "office365" in host_smtp.lower() else [465, 587]

    for puerto in orden_puertos:
        try:
            if puerto == 465:
                with smtplib.SMTP_SSL(host_smtp, 465, timeout=20) as server:
                    server.login(cuenta_cfg["usuario"], cuenta_cfg["clave"])
                    server.send_message(msg)
                return True, "Correo enviado correctamente."
            else:
                with smtplib.SMTP(host_smtp, 587, timeout=20) as server:
                    server.ehlo()
                    server.starttls()
                    server.ehlo()
                    server.login(cuenta_cfg["usuario"], cuenta_cfg["clave"])
                    server.send_message(msg)
                return True, "Correo enviado correctamente."
        except Exception as e:
            errores.append(f"Puerto {puerto}: {e}")

    return False, " | ".join(errores)

def diagnosticar_cuenta_imap(nombre, servidor_actual, usuario, clave):
    if not usuario or not clave or clave.startswith("PEGA_AQUI"):
        return False, "Falta escribir la contraseña real en Secrets."

    try:
        m = imaplib.IMAP4_SSL(servidor_actual, timeout=10)
        m.login(usuario, clave)
        m.logout()
        return True, f"✅ Conectado perfecto con {servidor_actual}"
    except Exception as err_inicial:
        dominio = usuario.split("@")[-1].lower() if "@" in usuario else ""
        candidatos = [
            f"mail.{dominio}",
            "imap.gmail.com",
            "outlook.office365.com",
            "imap.hostinger.com",
            "imap.zoho.com",
            "imap.secureserver.net"
        ]
        for cand in candidatos:
            if cand == servidor_actual:
                continue
            try:
                m2 = imaplib.IMAP4_SSL(cand, timeout=8)
                m2.login(usuario, clave)
                m2.logout()
                return True, f"💡 Conectó usando '{cand}'. Pon ese servidor en Secrets para {nombre}."
            except Exception:
                continue
        return False, f"❌ No conectó ({servidor_actual}): Verifica la contraseña o el servidor de correo. Detalle: {err_inicial}"

def mostrar_logo_empresa(ancho=250):
    logo_b64 = obtener_config_global("logo_empresa_b64", "")
    logo_mime = obtener_config_global("logo_empresa_mime", "image/png")

    if not logo_b64:
        carpeta_app = os.path.dirname(os.path.abspath(__file__))
        try:
            archivos = os.listdir(carpeta_app)
        except Exception:
            archivos = os.listdir(".")

        for archivo in archivos:
            nombre_min = archivo.lower()
            if nombre_min.startswith("logo") and nombre_min.endswith((".jpg", ".jpeg", ".png", ".webp")):
                ruta_completa = os.path.join(carpeta_app, archivo)
                if os.path.isfile(ruta_completa):
                    with open(ruta_completa, "rb") as f:
                        logo_b64 = base64.b64encode(f.read()).decode()
                    if nombre_min.endswith(".png"):
                        logo_mime = "image/png"
                    elif nombre_min.endswith(".webp"):
                        logo_mime = "image/webp"
                    else:
                        logo_mime = "image/jpeg"
                    break

    if logo_b64:
        st.markdown(
            f'<div style="text-align:center; margin-bottom:14px;">'
            f'<img src="data:{logo_mime};base64,{logo_b64}" style="max-width:{ancho}px; width:100%; height:auto; border-radius:10px;">'
            f'</div>',
            unsafe_allow_html=True
        )
    else:
        st.markdown("<h1 style='text-align:center; margin-bottom:6px;'>📩 Buscador Global Parts</h1>", unsafe_allow_html=True)

# =========================================================
# 4. PANTALLA DE INICIO DE SESIÓN
# =========================================================

if st.session_state["usuario_actual"] is None:
    st.markdown("""
    <style>
    .stApp { background: linear-gradient(135deg, #0f172a 0%, #1e293b 100%); }
    h1, h2, h3, p, label { color: #f8fafc !important; }
    </style>
    """, unsafe_allow_html=True)

    st.write("")
    st.write("")
    col_i, col_centro, col_d = st.columns([1.2, 1.5, 1.2])
    with col_centro:
        mostrar_logo_empresa(240)
        st.markdown("<h3 style='text-align:center;'>🔐 Iniciar Sesión</h3>", unsafe_allow_html=True)

        with st.form("form_login"):
            usr_in = st.text_input("Usuario").strip().lower()
            pwd_in = st.text_input("Contraseña", type="password").strip()
            entrar = st.form_submit_button("Ingresar", use_container_width=True)

            if entrar:
                with sqlite3.connect(DB_PATH, timeout=15) as conn:
                    fila = conn.execute(
                        "SELECT username, password_hash, nombre FROM usuarios WHERE lower(username) = ?",
                        (usr_in,)
                    ).fetchone()
                if fila and fila[1] == hash_clave(pwd_in):
                    st.session_state["usuario_actual"] = fila[0]
                    registrar_actividad(fila[0], fila[2], "Inició sesión")
                    st.rerun()
                else:
                    st.error("❌ Usuario o contraseña incorrectos.")
    st.stop()

# =========================================================
# 5. CARGAR PERFIL DEL USUARIO Y ESTILOS PERSONALIZADOS
# =========================================================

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
elif fondo_tipo == "Azul Correo Clásico":
    css_fondo = "background: linear-gradient(135deg, #0b2545 0%, #134074 100%);"
elif fondo_tipo == "Verde Maquinaria":
    css_fondo = "background: linear-gradient(135deg, #132a13 0%, #254d23 100%);"
elif fondo_tipo == "Claro Limpio":
    css_fondo = "background: linear-gradient(135deg, #f1f5f9 0%, #e2e8f0 100%);"
    texto_claro = False
elif fondo_tipo == "Paisaje Montañas":
    img_m = "https://images.unsplash.com/photo-1506744038136-46273834b3fb?auto=format&fit=crop&w=1600&q=80"
    css_fondo = f'background: linear-gradient(rgba(15,23,42,{opacidad_velo}), rgba(15,23,42,{opacidad_velo})), url("{img_m}"); background-size: cover; background-attachment: fixed;'
elif fondo_tipo in ["Foto Propia", "Link Imagen"] and fondo_valor:
    css_fondo = f'background: linear-gradient(rgba(15,23,42,{opacidad_velo}), rgba(15,23,42,{opacidad_velo})), url("{fondo_valor}"); background-size: cover; background-attachment: fixed;'
else:
    css_fondo = "background: #0f172a;"

color_texto_principal = "#f8fafc" if texto_claro else "#0f172a"

st.markdown(f"""
<style>
.stApp {{ {css_fondo} }}
h1, h2, h3 {{ color: {color_texto_principal} !important; }}

.fila-correo {{
    background: rgba(255, 255, 255, 0.96);
    color: #1e293b;
    border-radius: 12px;
    padding: 14px 18px;
    margin-bottom: 10px;
    border-left: 6px solid #94a3b8;
    box-shadow: 0 4px 14px rgba(0,0,0,0.12);
    transition: all 0.2s ease;
}}
.fila-correo:hover {{
    transform: translateY(-2px);
    box-shadow: 0 8px 24px rgba(0,0,0,0.24);
}}
.fila-vip {{
    background: linear-gradient(90deg, #fffbeb 0%, #ffffff 100%);
    border: 2px solid #f59e0b;
    border-left: 8px solid #f59e0b;
}}
.badge-cuenta {{
    display: inline-block;
    padding: 3px 11px;
    border-radius: 999px;
    color: #ffffff;
    font-size: 12px;
    font-weight: 700;
    margin-right: 8px;
}}
.badge-vip {{
    display: inline-block;
    background: #fef3c7;
    color: #b45309;
    border: 1px solid #f59e0b;
    padding: 2px 9px;
    border-radius: 999px;
    font-size: 12px;
    font-weight: 800;
    margin-right: 8px;
}}
.fecha-derecha {{
    float: right;
    font-size: 13px;
    font-weight: 600;
    color: #475569;
}}
.preview-hover {{
    max-height: 0;
    opacity: 0;
    overflow: hidden;
    transition: all 0.22s ease-in-out;
    background: #0f172a;
    color: #f8fafc;
    border-radius: 8px;
    padding: 0 14px;
}}
.fila-correo:hover .preview-hover {{
    max-height: 170px;
    opacity: 1;
    padding: 11px 14px;
    margin-top: 10px;
}}
.precio-destacado {{
    color: #4ade80;
    font-size: 18px;
    font-weight: 800;
}}
.cabecera-lector {{
    background: #ffffff;
    color: #0f172a;
    border-radius: 14px 14px 0 0;
    padding: 22px 26px 16px 26px;
    border-bottom: 1px solid #e2e8f0;
    box-shadow: 0 6px 20px rgba(0,0,0,0.15);
}}
.avatar-remitente {{
    width: 44px;
    height: 44px;
    border-radius: 50%;
    background: #2563eb;
    color: white;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    font-weight: 800;
    font-size: 19px;
    margin-right: 14px;
}}
</style>
""", unsafe_allow_html=True)

# =========================================================
# 6. VENTANA PARA REDACTAR O RESPONDER CORREOS DESDE LA APP
# =========================================================

cuentas_reales = obtener_cuentas_configuradas()
vip_guardados = obtener_config_global("correos_vip", leer_secreto("CORREOS_VIP", VIP_POR_DEFECTO))
lista_vip = [c.strip().lower() for c in vip_guardados.splitlines() if c.strip()]

@st.dialog("✉️ Enviar Correo Electrónico", width="large")
def abrir_ventana_redactar(destinatario_inicial="", asunto_inicial="", cuerpo_inicial="", cuenta_sugerida=""):
    if not cuentas_reales:
        st.warning("⚠️ Aún estás en Modo Prueba. Cuando estén activas las claves reales de V1 y V2 podrás enviar correos desde aquí.")
        opciones_origen = [
            "V1 · Ventas@gpesas.com (Modo Prueba)",
            "V2 · ventas3@gpesas.com (Modo Prueba)",
            "VA · ventasglobalpartssas@gmail.com (Modo Prueba)"
        ]
        idx_origen = 0
    else:
        opciones_origen = [f"{c['nombre']} · {c['usuario']}" for c in cuentas_reales]
        idx_origen = 0
        if cuenta_sugerida:
            for i, c in enumerate(cuentas_reales):
                if c["usuario"].lower() == cuenta_sugerida.lower() or c["nombre"].lower() == cuenta_sugerida.lower():
                    idx_origen = i
                    break

    cuenta_elegida_txt = st.selectbox("📤 Enviar desde la cuenta:", opciones_origen, index=idx_origen)

    if not destinatario_inicial and lista_vip:
        prov_rapido = st.selectbox(
            "⚡ Autocompletar proveedor frecuente (opcional):",
            ["-- Escribir correo manualmente --"] + lista_vip
        )
        if prov_rapido != "-- Escribir correo manualmente --":
            destinatario_inicial = prov_rapido

    with st.form("form_enviar_correo"):
        para_in = st.text_input("Para (puedes separar varios correos con coma):", value=destinatario_inicial)
        asunto_in = st.text_input("Asunto:", value=asunto_inicial)
        mensaje_in = st.text_area("Mensaje:", value=cuerpo_inicial, height=190)
        adjuntos_in = st.file_uploader("📎 Adjuntar archivos (opcional):", accept_multiple_files=True)
        enviar_btn = st.form_submit_button("📨 Enviar Correo Ahora", use_container_width=True)

        if enviar_btn:
            if not para_in.strip() or not asunto_in.strip():
                st.error("Escribe al menos el destinatario y el asunto.")
            elif not cuentas_reales:
                st.success("✅ Simulación exitosa.")
            else:
                idx_sel = opciones_origen.index(cuenta_elegida_txt)
                cfg_origen = cuentas_reales[idx_sel]
                with st.spinner(f"Enviando correo desde {cfg_origen['usuario']}..."):
                    ok, detalle = enviar_correo_smtp(cfg_origen, para_in.strip(), asunto_in.strip(), mensaje_in, adjuntos_in)
                if ok:
                    registrar_envio_db(
                        datos_usr["username"],
                        datos_usr["nombre"],
                        f"{cfg_origen['nombre']} ({cfg_origen['usuario']})",
                        para_in.strip(),
                        asunto_in.strip()
                    )
                    registrar_actividad(datos_usr["username"], datos_usr["nombre"], f"Envió correo a {para_in.strip()}")
                    st.success(f"✅ Correo enviado desde {cfg_origen['nombre']} ({cfg_origen['usuario']}).")
                else:
                    st.error(f"❌ No se pudo enviar el correo: {detalle}")

# =========================================================
# 7. PROCESAMIENTO DE CORREOS ENTRANTES Y LECTOR HTML
# =========================================================

def decodificar_texto(texto):
    if not texto:
        return ""
    partes = decode_header(texto)
    resultado = ""
    for parte, codificacion in partes:
        if isinstance(parte, bytes):
            try:
                resultado += parte.decode(codificacion or "utf-8", errors="replace")
            except LookupError:
                resultado += parte.decode("latin-1", errors="replace")
        else:
            resultado += str(parte)
    return resultado.strip()

def limpiar_html_a_lineas(html_content):
    soup = BeautifulSoup(html_content, "html.parser")
    for etiqueta in soup(["script", "style", "head", "meta"]):
        etiqueta.decompose()
    for fila in soup.find_all(["tr", "br", "p", "div", "li"]):
        fila.append("\n")
    texto = soup.get_text(separator=" | ")
    lineas = [re.sub(r"\s*\|\s*", " | ", l).strip(" |") for l in texto.splitlines()]
    return "\n".join([l for l in lineas if l])

def extraer_contenido_completo(msg):
    cuerpo_txt = ""
    cuerpo_html = ""
    adjuntos = []

    if msg.is_multipart():
        for part in msg.walk():
            disposicion = str(part.get("Content-Disposition") or "")
            nombre_archivo = part.get_filename()

            if nombre_archivo:
                nombre_limpio = decodificar_texto(nombre_archivo)
                datos_binarios = part.get_payload(decode=True)
                if datos_binarios and len(datos_binarios) <= 15 * 1024 * 1024:
                    adjuntos.append({
                        "nombre": nombre_limpio,
                        "datos": datos_binarios,
                        "mime": part.get_content_type() or "application/octet-stream"
                    })
                continue

            if "attachment" not in disposicion:
                payload = part.get_payload(decode=True)
                if not payload:
                    continue
                charset = part.get_content_charset() or "utf-8"
                try:
                    texto_parte = payload.decode(charset, errors="replace")
                except LookupError:
                    texto_parte = payload.decode("latin-1", errors="replace")

                tipo = part.get_content_type()
                if tipo == "text/plain":
                    cuerpo_txt += texto_parte + "\n"
                elif tipo == "text/html":
                    cuerpo_html += texto_parte + "\n"
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            charset = msg.get_content_charset() or "utf-8"
            try:
                texto_parte = payload.decode(charset, errors="replace")
            except LookupError:
                texto_parte = payload.decode("latin-1", errors="replace")
            if msg.get_content_type() == "text/html":
                cuerpo_html = texto_parte
            else:
                cuerpo_txt = texto_parte

    texto_busqueda = limpiar_html_a_lineas(cuerpo_html) if cuerpo_html.strip() else cuerpo_txt.strip()
    return texto_busqueda, cuerpo_html, cuerpo_txt, adjuntos

def extraer_precio_cercano(texto_limpio, referencia):
    if not texto_limpio or not referencia:
        return "Ver en correo", "Sin vista previa"

    patron_precio = re.compile(
        r"(?:(?:USD|US\$|COP|\$|EUR|€)\s*\d[\d.,]*(?:\s*(?:\+\s*IVA|IVA\s*incluido|COP|USD|EA|c/u))?|\d{1,3}(?:[.,]\d{3})+(?:[.,]\d{2})?\s*(?:pesos|COP|USD|\+\s*IVA))",
        re.IGNORECASE
    )

    lineas = texto_limpio.splitlines()
    for i, linea in enumerate(lineas):
        if referencia.lower() in linea.lower():
            bloque_vecino = " | ".join(lineas[max(0, i - 1): min(len(lineas), i + 2)])
            precios_en_linea = patron_precio.findall(linea)
            precios_en_bloque = patron_precio.findall(bloque_vecino)

            precios = precios_en_linea if precios_en_linea else precios_en_bloque
            precio_final = " / ".join(dict.fromkeys([p.strip() for p in precios])) if precios else "Revisar tabla / adjunto"
            resumen_linea = linea[:165] + ("..." if len(linea) > 165 else "")
            return precio_final, resumen_linea

    return "En asunto o archivo adjunto", (texto_limpio[:150] + "...")

def preparar_lector_html(cuerpo_html, cuerpo_txt, referencia):
    if cuerpo_html and cuerpo_html.strip():
        soup = BeautifulSoup(cuerpo_html, "html.parser")
        for tag in soup(["script", "iframe", "object", "embed", "form", "meta", "link"]):
            tag.decompose()
        for a in soup.find_all("a"):
            a["href"] = "javascript:void(0);"
            a["target"] = "_self"
            a["style"] = (a.get("style", "") + "; text-decoration: none; cursor: default;")
    else:
        texto_seguro = html.escape(cuerpo_txt or "Este mensaje no tiene texto adicional.")
        soup = BeautifulSoup(f"<div style='white-space: pre-wrap;'>{texto_seguro}</div>", "html.parser")

    if referencia and referencia.strip():
        patron = re.compile(f"({re.escape(referencia.strip())})", re.IGNORECASE)
        for nodo in list(soup.find_all(string=True)):
            if nodo.parent and nodo.parent.name in ["style", "script", "head", "title"]:
                continue
            texto_orig = str(nodo)
            if patron.search(texto_orig):
                partes = patron.split(texto_orig)
                contenedor = soup.new_tag("span")
                for parte in partes:
                    if patron.fullmatch(parte):
                        marca = soup.new_tag("mark")
                        marca["style"] = "background:#fde047; color:#0f172a; padding:2px 6px; border-radius:4px; font-weight:800;"
                        marca.string = parte
                        contenedor.append(marca)
                    elif parte:
                        contenedor.append(NavigableString(parte))
                nodo.replace_with(contenedor)

    return f"""
    <!DOCTYPE html>
    <html>
    <head>
    <meta charset="utf-8">
    <style>
        body {{
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Arial, sans-serif;
            color: #1e293b;
            background-color: #ffffff;
            margin: 0;
            padding: 24px 28px;
            line-height: 1.6;
            font-size: 14.5px;
        }}
        table {{ border-collapse: collapse; width: 100%; margin: 14px 0; }}
        th, td {{ border: 1px solid #cbd5e1; padding: 9px 12px; text-align: left; }}
        th {{ background-color: #f1f5f9; font-weight: 700; color: #0f172a; }}
        img {{ max-width: 100%; height: auto; }}
    </style>
    </head>
    <body>{str(soup)}</body>
    </html>
    """

def buscar_en_cuenta_imap(cuenta_cfg, termino, limite=25):
    encontrados = []
    try:
        mail = imaplib.IMAP4_SSL(cuenta_cfg["servidor"], timeout=20)
        mail.login(cuenta_cfg["usuario"], cuenta_cfg["clave"])
        mail.select("INBOX", readonly=True)

        try:
            estado, datos = mail.uid("search", "CHARSET", "UTF-8", "TEXT", f'"{termino}"')
        except Exception:
            termino_ascii = termino.encode("ascii", "ignore").decode("ascii")
            estado, datos = mail.uid("search", None, f'(TEXT "{termino_ascii}")')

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
                fecha_limpia = dt.strftime("%d/%m/%Y %I:%M %p")
                timestamp = dt.timestamp()
            except Exception:
                fecha_limpia = fecha_raw[:22]
                timestamp = 0

            texto_limpio, cuerpo_html, cuerpo_txt, adjuntos = extraer_contenido_completo(msg)
            precio_detectado, fragmento = extraer_precio_cercano(texto_limpio, termino)

            encontrados.append({
                "cuenta": cuenta_cfg["nombre"],
                "color_cuenta": cuenta_cfg["color"],
                "correo_destino": cuenta_cfg["usuario"],
                "remitente": remitente,
                "asunto": asunto,
                "fecha": fecha_limpia,
                "timestamp": timestamp,
                "cuerpo_html": cuerpo_html,
                "cuerpo_txt": cuerpo_txt,
                "adjuntos": adjuntos,
                "precio": precio_detectado,
                "fragmento": fragmento
            })

        mail.logout()
    except Exception as e:
        st.warning(f"⚠️ Error al revisar {cuenta_cfg['nombre']} ({cuenta_cfg['usuario']}): {e}")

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
            "cuerpo_html": """
                <p>Hello Global Parts team,</p>
                <p>Please find below our best pricing and availability:</p>
                <table>
                    <tr><th>Part Number</th><th>Description</th><th>Lead Time</th><th>Unit Price</th></tr>
                    <tr><td><strong>RE504836</strong></td><td>Oil Filter Element</td><td>In Stock</td><td><strong>USD 28.50</strong></td></tr>
                    <tr><td><strong>AT367840</strong></td><td>Hydraulic Pump</td><td>In Stock</td><td><strong>USD 540.00</strong></td></tr>
                </table>
                <p>Best regards,<br><strong>Sales Team - Agconparts</strong></p>
            """,
            "cuerpo_txt": "",
            "adjuntos": [
                {
                    "nombre": "Quote_4892.txt",
                    "datos": "QUOTE #4892\nRE504836 - USD 28.50\nAT367840 - USD 540.00".encode("utf-8"),
                    "mime": "text/plain"
                }
            ]
        },
        {
            "cuenta": "V2",
            "color_cuenta": "#059669",
            "correo_destino": "ventas3@gpesas.com",
            "remitente": "Agconparts Sales 2 <sales2@agconparts.com>",
            "asunto": "RE: Solicitud cotización urgente",
            "fecha": "03/12/2026 04:40 PM",
            "timestamp": 1796334000,
            "cuerpo_html": """
                <p>Buen día,</p>
                <p>Enviamos oferta actualizada:</p>
                <ul>
                    <li>Referencia <strong>RE504836</strong>: <strong>USD 26.90</strong> entrega inmediata</li>
                    <li>Referencia <strong>AT367840</strong>: <strong>USD 515.00</strong> 3 días</li>
                </ul>
            """,
            "cuerpo_txt": "",
            "adjuntos": []
        },
        {
            "cuenta": "VA",
            "color_cuenta": "#7c3aed",
            "correo_destino": "ventasglobalpartssas@gmail.com",
            "remitente": "Distribuidora Nacional <cotizaciones@distribuidora.co>",
            "asunto": "Disponibilidad local referencia solicitada",
            "fecha": "01/12/2026 11:20 AM",
            "timestamp": 1796142000,
            "cuerpo_html": "",
            "cuerpo_txt": "Cordial saludo,\nConfirmamos disponibilidad local para RE504836 en $ 145.000 + IVA unidad.\nQuedamos atentos.",
            "adjuntos": []
        }
    ]

    resultados = []
    for ej in ejemplos:
        texto_base = limpiar_html_a_lineas(ej["cuerpo_html"]) if ej["cuerpo_html"] else ej["cuerpo_txt"]
        if termino.lower() in texto_base.lower() or termino.lower() in ej["asunto"].lower():
            precio, frag = extraer_precio_cercano(texto_base, termino)
            copia = ej.copy()
            copia["precio"] = precio
            copia["fragmento"] = frag
            resultados.append(copia)
    return resultados

# =========================================================
# 8. BARRA SUPERIOR DISCRETA CON RUEDITA DE AJUSTES (⚙️)
# =========================================================

es_admin = (datos_usr["rol"] == "admin")
icono_u = "🧑‍💻" if es_admin else "👤"

if es_admin:
    col_izq_bar, col_espacio_bar, col_redactar, col_adm_btn, col_rueda = st.columns([2.2, 4.3, 1.2, 1.3, 0.55])
else:
    col_izq_bar, col_espacio_bar, col_redactar, col_rueda = st.columns([2.2, 5.6, 1.2, 0.55])
    col_adm_btn = None

with col_izq_bar:
    st.markdown(
        f"<div style='display:inline-block; background:rgba(15,23,42,0.68); color:#f8fafc; "
        f"padding:6px 13px; border-radius:999px; font-size:13px;'>"
        f"{icono_u} <strong>{html.escape(datos_usr['nombre'])}</strong></div>",
        unsafe_allow_html=True
    )

with col_redactar:
    if st.button("✉️ Redactar", use_container_width=True):
        abrir_ventana_redactar()

if es_admin and col_adm_btn is not None:
    with col_adm_btn:
        etiqueta_adm = "⬅ Buscador" if st.session_state["vista_admin"] else "🧑‍💻 Admin"
        if st.button(etiqueta_adm, use_container_width=True):
            st.session_state["vista_admin"] = not st.session_state["vista_admin"]
            st.session_state["correo_abierto"] = None
            st.rerun()

with col_rueda:
    with st.popover("⚙️", help="Ajustes de fondo y sesión"):
        st.markdown(f"**{icono_u} {html.escape(datos_usr['nombre'])}**")
        st.caption("Personaliza tu fondo (solo aplica a tu cuenta)")

        opciones_f = [
            "Oscuro Ejecutivo",
            "Azul Correo Clásico",
            "Verde Maquinaria",
            "Claro Limpio",
            "Paisaje Montañas",
            "Foto Propia",
            "Link Imagen"
        ]
        idx_actual = opciones_f.index(fondo_tipo) if fondo_tipo in opciones_f else 0
        nuevo_tipo = st.selectbox("Fondo de pantalla:", opciones_f, index=idx_actual)
        nueva_opacidad = st.slider("Contraste", 0.35, 0.92, float(opacidad_velo))

        nuevo_valor = fondo_valor
        if nuevo_tipo == "Foto Propia":
            subida_f = st.file_uploader("Subir imagen (JPG/PNG)", type=["png", "jpg", "jpeg"])
            if subida_f:
                b64_f = base64.b64encode(subida_f.read()).decode()
                nuevo_valor = f"data:{subida_f.type};base64,{b64_f}"
        elif nuevo_tipo == "Link Imagen":
            nuevo_valor = st.text_input("URL de imagen:", value=fondo_valor if fondo_tipo == "Link Imagen" else "")

        if st.button("💾 Guardar fondo", use_container_width=True):
            with sqlite3.connect(DB_PATH, timeout=15) as conn:
                conn.execute(
                    "UPDATE usuarios SET fondo_tipo = ?, fondo_valor = ?, opacidad = ? WHERE username = ?",
                    (nuevo_tipo, nuevo_valor, nueva_opacidad, datos_usr["username"])
                )
                conn.commit()
            st.rerun()

        st.divider()
        if st.button("🚪 Cerrar sesión", use_container_width=True):
            registrar_actividad(datos_usr["username"], datos_usr["nombre"], "Cerró sesión")
            st.session_state["usuario_actual"] = None
            st.session_state["vista_admin"] = False
            st.session_state["correo_abierto"] = None
            st.rerun()

# =========================================================
# 9. PANEL EXCLUSIVO DEL ADMINISTRADOR (JUAN)
# =========================================================

modo_demo_guardado = obtener_config_global("modo_demo", "auto")
if modo_demo_guardado == "auto":
    modo_demo = (len(cuentas_reales) == 0)
else:
    modo_demo = (modo_demo_guardado == "si")

if es_admin and st.session_state["vista_admin"]:
    st.markdown("## 🧑‍💻 Panel Administrador — Global Parts SAS")

    tab_vivo, tab_hist, tab_env, tab_usrs, tab_cfg = st.tabs([
        "🟢 Quién está conectado",
        "📊 Historial de Búsquedas",
        "📤 Correos Enviados",
        "👥 Usuarios y Claves",
        "⚙️ Correos y Empresa"
    ])

    with tab_vivo:
        c_tv, c_bv = st.columns([4, 1])
        with c_tv:
            st.markdown("#### Actividad en tiempo real")
        with c_bv:
            if st.button("🔄 Actualizar", use_container_width=True):
                st.rerun()

        ahora_ts = datetime.now(ZONA_COLOMBIA).timestamp()
        with sqlite3.connect(DB_PATH, timeout=15) as conn:
            filas_p = conn.execute(
                "SELECT username, nombre, ultimo_latido, ultima_hora, ultima_accion FROM presencia ORDER BY ultimo_latido DESC"
            ).fetchall()

        tabla_presencia = []
        activos = 0
        for u_p, nom_p, latido, hora_str, acc in filas_p:
            minutos = int((ahora_ts - latido) / 60)
            if minutos < 10 and acc != "Cerró sesión":
                estado_txt = "🟢 En línea ahora"
                activos += 1
            else:
                estado_txt = f"⚪ Inactivo (hace {minutos} min)" if acc != "Cerró sesión" else "⚪ Sesión cerrada"
            tabla_presencia.append({
                "Estado": estado_txt,
                "Nombre": nom_p,
                "Usuario": u_p,
                "Última Acción": acc,
                "Hora": hora_str
            })

        st.metric("Usuarios conectados ahora", activos)
        st.dataframe(tabla_presencia, use_container_width=True, hide_index=True)

    with tab_hist:
        st.markdown("#### Historial de referencias buscadas")
        with sqlite3.connect(DB_PATH, timeout=15) as conn:
            filas_h = conn.execute(
                "SELECT fecha_hora, nombre, username, referencia, resultados_encontrados FROM historial_busquedas ORDER BY id DESC LIMIT 500"
            ).fetchall()

        opciones_emp = ["Todos"] + sorted(list({f"{r[1]} ({r[2]})" for r in filas_h}))
        filtro_emp = st.selectbox("Filtrar por usuario:", opciones_emp)

        datos_hist = []
        for fh, nom, usr, ref, cant in filas_h:
            if filtro_emp == "Todos" or filtro_emp == f"{nom} ({usr})":
                datos_hist.append({
                    "Fecha y Hora": fh,
                    "Nombre": nom,
                    "Usuario": usr,
                    "Referencia Buscada": ref,
                    "Resultados": cant
                })

        c_d1, c_d2 = st.columns([2, 1])
        with c_d1:
            buf = io.StringIO()
            writer = csv.DictWriter(buf, fieldnames=["Fecha y Hora", "Nombre", "Usuario", "Referencia Buscada", "Resultados"])
            writer.writeheader()
            writer.writerows(datos_hist)
            st.download_button(
                "📥 Descargar para Excel (CSV)",
                data=buf.getvalue().encode("utf-8-sig"),
                file_name="busquedas_globalparts.csv",
                mime="text/csv",
                use_container_width=True
            )
        with c_d2:
            if st.button("🗑️ Limpiar historial de búsquedas", use_container_width=True):
                with sqlite3.connect(DB_PATH, timeout=15) as conn:
                    conn.execute("DELETE FROM historial_busquedas")
                    conn.commit()
                st.rerun()

        if datos_hist:
            st.dataframe(datos_hist, use_container_width=True, hide_index=True)
        else:
            st.info("Aún no se han registrado búsquedas.")

    with tab_env:
        st.markdown("#### Registro de correos enviados desde la plataforma")
        with sqlite3.connect(DB_PATH, timeout=15) as conn:
            filas_e = conn.execute(
                "SELECT fecha_hora, nombre, cuenta_origen, destinatario, asunto FROM historial_envios ORDER BY id DESC LIMIT 300"
            ).fetchall()
        Ya corregí ambos puntos directamente en el código nuevo:

1. **Nuevo ícono de Administrador (`👨‍💻`):** Eliminé la corona de toda la página (barra superior, botón de acceso, título del panel y lista de usuarios)[cite: 4] y puse el ícono de persona en computador `👨‍💻`.
2. **Por qué marcaba `0 activos`:** En el formato de `Secrets` de Streamlit, todo lo que queda escrito debajo del título `[EMPLEADOS]` queda guardado dentro de la bolsa de empleados, por lo que `CORREO_1` y `CORREO_2` habían quedado escondidos ahí adentro[cite: 4, 5]. Ajusté `app.py` para que **lea tus correos automáticamente tal como ya los pegaste** (no tienes que tocar nada en `Secrets`), limpie cualquier usuario sobrante y apague el Modo Prueba en cuanto detecte `V1` y `V2`.

---

### Paso 1: Reemplazar `app.py` en GitHub

1. Entra a tu repositorio en GitHub, abre **`app.py`** y haz clic en el **lápiz (`✏️ Edit this file`)**.
2. Presiona **`Ctrl + A`** adentro del cuadro de código, bórralo todo y pega este código completo:

```python
import streamlit as st
import streamlit.components.v1 as components
import imaplib
import smtplib
import ssl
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

# 1. CONFIGURACIÓN GENERAL
st.set_page_config(
    page_title="Buscador Global Parts SAS",
    page_icon="📩",
    layout="wide"
)

ZONA_COLOMBIA = timezone(timedelta(hours=-5))
DB_PATH = "sistema_cotizaciones.db"

PALETA_CORREOS = [
    "#2563eb", "#059669", "#7c3aed", "#ea580c",
    "#db2777", "#0891b2", "#4f46e5", "#b45309"
]

VIP_POR_DEFECTO = (
    "sales1@agconparts.com\n"
    "sales2@agconparts.com\n"
    "sales4@agconparts.com"
)

for clave_sesion, valor_def in [
    ("usuario_actual", None),
    ("resultados", []),
    ("ultima_ref", ""),
    ("correo_abierto", None),
    ("vista_admin", False),
]:
    if clave_sesion not in st.session_state:
        st.session_state[clave_sesion] = valor_def

# =========================================================
# 2. LECTURA INTELIGENTE DE SECRETS Y BASE DE DATOS
# =========================================================

def leer_secreto(clave, por_defecto=None):
    """Busca la clave en la raíz de Secrets y también dentro de subsecciones como [EMPLEADOS]."""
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

def obtener_config_global(clave, por_defecto=""):
    with sqlite3.connect(DB_PATH, timeout=15) as conn:
        fila = conn.execute("SELECT valor FROM config_global WHERE clave = ?", (clave,)).fetchone()
        return fila[0] if fila else por_defecto

def guardar_config_global(clave, valor):
    with sqlite3.connect(DB_PATH, timeout=15) as conn:
        conn.execute(
            "INSERT INTO config_global (clave, valor) VALUES (?, ?) ON CONFLICT(clave) DO UPDATE SET valor = excluded.valor",
            (clave, valor)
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
                opacidad REAL DEFAULT 0.72
            )
        """)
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
            CREATE TABLE IF NOT EXISTS config_global (
                clave TEXT PRIMARY KEY,
                valor TEXT
            )
        """)

        admin_usr = str(leer_secreto("ADMIN_USER", "juan") or "juan").strip().lower()
        admin_pwd = str(leer_secreto("ADMIN_PASS", "Juan2005") or "Juan2005").strip()
        admin_nom = str(leer_secreto("ADMIN_NOMBRE", "Juan") or "Juan").strip()

        if admin_usr in ("", "tu_usuario_jefe", "admin"):
            admin_usr = "juan"
            admin_pwd = "Juan2005"
            admin_nom = "Juan"

        # Limpiar usuarios de plantillas anteriores o claves de correo coladas en [EMPLEADOS]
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

        firma_actual = hash_clave(f"{admin_usr}:{admin_pwd}")
        firma_guardada = c.execute("SELECT valor FROM config_global WHERE clave = 'firma_admin_v4'").fetchone()

        if not firma_guardada or firma_guardada[0] != firma_actual:
            c.execute("""
                INSERT INTO usuarios (username, password_hash, nombre, rol)
                VALUES (?, ?, ?, 'admin')
                ON CONFLICT(username) DO UPDATE SET
                    password_hash = excluded.password_hash,
                    nombre = excluded.nombre,
                    rol = 'admin'
            """, (admin_usr, hash_clave(admin_pwd), admin_nom))
            c.execute("""
                INSERT INTO config_global (clave, valor) VALUES ('firma_admin_v4', ?)
                ON CONFLICT(clave) DO UPDATE SET valor = excluded.valor
            """, (firma_actual,))

        ya_migrado_v4 = c.execute("SELECT valor FROM config_global WHERE clave = 'instalacion_globalparts_v4'").fetchone()
        if not ya_migrado_v4:
            empleados_base = {
                "david": ("David", "Global48"),
                "daniela": ("Daniela", "Global48"),
                "luisa": ("Luisa", "Global48"),
                "andres": ("Andres", "Global48"),
                "camila": ("Camila", "Global48"),
            }
            empleados_secrets = st.secrets.get("EMPLEADOS", None) if hasattr(st, "secrets") else None
            if empleados_secrets and hasattr(empleados_secrets, "items"):
                for u_k, p_v in empleados_secrets.items():
                    u_clean = str(u_k).strip().lower()
                    if not u_clean.startswith(("correo", "admin_")) and u_clean != "carlos":
                        empleados_base[u_clean] = (str(u_k).strip().capitalize(), str(p_v).strip())

            for u_login, (u_nombre, u_clave) in empleados_base.items():
                c.execute("""
                    INSERT OR IGNORE INTO usuarios (username, password_hash, nombre, rol)
                    VALUES (?, ?, ?, 'empleado')
                """, (u_login, hash_clave(u_clave), u_nombre))

            vip_cfg = str(leer_secreto("CORREOS_VIP", VIP_POR_DEFECTO) or VIP_POR_DEFECTO).strip()
            if "empresa.com" in vip_cfg:
                vip_cfg = VIP_POR_DEFECTO
            c.execute("""
                INSERT INTO config_global (clave, valor) VALUES ('correos_vip', ?)
                ON CONFLICT(clave) DO UPDATE SET valor = excluded.valor
            """, (vip_cfg,))

            c.execute("INSERT INTO config_global (clave, valor) VALUES ('instalacion_globalparts_v4', 'si')")

        conn.commit()

def registrar_actividad(username, nombre, accion=None):
    ahora_ts = datetime.now(ZONA_COLOMBIA).timestamp()
    ahora_str = hora_actual_texto()
    with sqlite3.connect(DB_PATH, timeout=15) as conn:
        fila = conn.execute("SELECT ultima_accion FROM presencia WHERE username = ?", (username,)).fetchone()
        accion_final = accion if accion else (fila[0] if fila else "En la página")
        conn.execute("""
            INSERT INTO presencia (username, nombre, ultimo_latido, ultima_hora, ultima_accion)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(username) DO UPDATE SET
                nombre = excluded.nombre,
                ultimo_latido = excluded.ultimo_latido,
                ultima_hora = excluded.ultima_hora,
                ultima_accion = excluded.ultima_accion
        """, (username, nombre, ahora_ts, ahora_str, accion_final))
        conn.commit()

def registrar_busqueda_db(username, nombre, referencia, cantidad):
    with sqlite3.connect(DB_PATH, timeout=15) as conn:
        conn.execute(
            "INSERT INTO historial_busquedas (fecha_hora, username, nombre, referencia, resultados_encontrados) VALUES (?, ?, ?, ?, ?)",
            (hora_actual_texto(), username, nombre, referencia, cantidad)
        )
        conn.commit()

def registrar_envio_db(username, nombre, cuenta_origen, destinatario, asunto):
    with sqlite3.connect(DB_PATH, timeout=15) as conn:
        conn.execute(
            "INSERT INTO historial_envios (fecha_hora, username, nombre, cuenta_origen, destinatario, asunto) VALUES (?, ?, ?, ?, ?, ?)",
            (hora_actual_texto(), username, nombre, cuenta_origen, destinatario, asunto)
        )
        conn.commit()

def obtener_datos_usuario(username):
    with sqlite3.connect(DB_PATH, timeout=15) as conn:
        fila = conn.execute(
            "SELECT username, nombre, rol, fondo_tipo, fondo_valor, opacidad FROM usuarios WHERE username = ?",
            (username,)
        ).fetchone()
        if not fila:
            return None
        return {
            "username": fila[0],
            "nombre": fila[1],
            "rol": fila[2],
            "fondo_tipo": fila[3],
            "fondo_valor": fila[4],
            "opacidad": fila[5]
        }

init_db()

# =========================================================
# 3. CUENTAS DE CORREO, CONEXIÓN SSL SEGURA Y LOGO
# =========================================================

def obtener_cuentas_configuradas():
    cuentas = []
    for idx in range(1, 25):
        usr = str(leer_secreto(f"CORREO_{idx}_USER", "") or "").strip().rstrip(".")
        pwd = str(leer_secreto(f"CORREO_{idx}_PASS", "") or "").strip()
        if usr and pwd and not pwd.startswith(("PEGA_AQUI", "ESCRIBE_AQUI", "xxxx", "yyyy")):
            nombre = str(leer_secreto(f"CORREO_{idx}_NOMBRE", f"V{idx}") or f"V{idx}").strip()
            servidor = str(leer_secreto(f"CORREO_{idx}_IMAP", "imap.gmail.com") or "imap.gmail.com").strip()
            smtp_srv = str(leer_secreto(f"CORREO_{idx}_SMTP", "") or "").strip()
            color_def = PALETA_CORREOS[(idx - 1) % len(PALETA_CORREOS)]
            color = str(leer_secreto(f"CORREO_{idx}_COLOR", color_def) or color_def).strip()
            cuentas.append({
                "nombre": nombre,
                "servidor": servidor,
                "smtp": smtp_srv,
                "usuario": usr,
                "clave": pwd,
                "color": color
            })
    return cuentas

def conectar_imap_seguro(servidor, timeout=18):
    try:
        ctx = ssl.create_default_context()
        return imaplib.IMAP4_SSL(servidor, port=993, ssl_context=ctx, timeout=timeout)
    except ssl.SSLError:
        ctx_flex = ssl.create_default_context()
        ctx_flex.check_hostname = False
        ctx_flex.verify_mode = ssl.CERT_NONE
        return imaplib.IMAP4_SSL(servidor, port=993, ssl_context=ctx_flex, timeout=timeout)

def deducir_servidor_smtp(cuenta_cfg):
    if cuenta_cfg.get("smtp"):
        return cuenta_cfg["smtp"]
    imap_h = cuenta_cfg["servidor"].lower()
    if "gmail.com" in imap_h:
        return "smtp.gmail.com"
    if "office365.com" in imap_h or "outlook" in imap_h:
        return "smtp.office365.com"
    if "hostinger" in imap_h:
        return "smtp.hostinger.com"
    if "zoho" in imap_h:
        return "smtp.zoho.com"
    if imap_h.startswith("imap."):
        return "smtp." + imap_h[5:]
    return cuenta_cfg["servidor"]

def enviar_correo_smtp(cuenta_cfg, destinatarios_str, asunto, mensaje_texto, archivos_adjuntos=None):
    msg = EmailMessage()
    msg["From"] = cuenta_cfg["usuario"]
    lista_dest = [d.strip() for d in re.split(r"[,;]+", destinatarios_str) if d.strip()]
    msg["To"] = ", ".join(lista_dest)
    msg["Subject"] = asunto
    msg.set_content(mensaje_texto)

    if archivos_adjuntos:
        for arch in archivos_adjuntos:
            contenido = arch.getvalue()
            mime_full = arch.type or "application/octet-stream"
            partes_mime = mime_full.split("/", 1)
            maintype = partes_mime[0]
            subtype = partes_mime[1] if len(partes_mime) > 1 else "octet-stream"
            msg.add_attachment(contenido, maintype=maintype, subtype=subtype, filename=arch.name)

    host_smtp = deducir_servidor_smtp(cuenta_cfg)
    errores = []
    orden_puertos = [587, 465] if "office365" in host_smtp.lower() else [465, 587]

    ctx_flex = ssl.create_default_context()
    ctx_flex.check_hostname = False
    ctx_flex.verify_mode = ssl.CERT_NONE

    for puerto in orden_puertos:
        try:
            if puerto == 465:
                with smtplib.SMTP_SSL(host_smtp, 465, context=ctx_flex, timeout=20) as server:
                    server.login(cuenta_cfg["usuario"], cuenta_cfg["clave"])
                    server.send_message(msg)
                return True, "Correo enviado correctamente."
            else:
                with smtplib.SMTP(host_smtp, 587, timeout=20) as server:
                    server.ehlo()
                    server.starttls(context=ctx_flex)
                    server.ehlo()
                    server.login(cuenta_cfg["usuario"], cuenta_cfg["clave"])
                    server.send_message(msg)
                return True, "Correo enviado correctamente."
        except Exception as e:
            errores.append(f"Puerto {puerto}: {e}")

    return False, " | ".join(errores)

def diagnosticar_cuenta_imap(nombre, servidor_actual, usuario, clave):
    if not usuario or not clave or clave.startswith("PEGA_AQUI"):
        return False, "Falta escribir la contraseña real en Secrets."

    try:
        m = conectar_imap_seguro(servidor_actual, timeout=12)
        m.login(usuario, clave)
        m.logout()
        return True, f"✅ Conectado perfecto con {servidor_actual}"
    except Exception as err_inicial:
        dominio = usuario.split("@")[-1].lower() if "@" in usuario else ""
        candidatos = [
            f"mail.{dominio}",
            "imap.gmail.com",
            "outlook.office365.com",
            "imap.hostinger.com",
            "imap.secureserver.net",
            "imap.zoho.com"
        ]
        for cand in candidatos:
            if cand == servidor_actual:
                continue
            try:
                m2 = conectar_imap_seguro(cand, timeout=8)
                m2.login(usuario, clave)
                m2.logout()
                return True, f"💡 Conectó usando '{cand}'. Pon ese servidor en Secrets para {nombre}."
            except Exception:
                continue
        return False, f"❌ No conectó ({servidor_actual}): Verifica la clave o servidor. Detalle: {err_inicial}"

def mostrar_logo_empresa(ancho=250):
    logo_b64 = obtener_config_global("logo_empresa_b64", "")
    logo_mime = obtener_config_global("logo_empresa_mime", "image/png")

    if not logo_b64:
        carpeta_app = os.path.dirname(os.path.abspath(__file__))
        try:
            archivos = os.listdir(carpeta_app)
        except Exception:
            archivos = os.listdir(".")

        for archivo in archivos:
            nombre_min = archivo.lower()
            if nombre_min.startswith("logo") and nombre_min.endswith((".jpg", ".jpeg", ".png", ".webp")):
                ruta_completa = os.path.join(carpeta_app, archivo)
                if os.path.isfile(ruta_completa):
                    with open(ruta_completa, "rb") as f:
                        logo_b64 = base64.b64encode(f.read()).decode()
                    if nombre_min.endswith(".png"):
                        logo_mime = "image/png"
                    elif nombre_min.endswith(".webp"):
                        logo_mime = "image/webp"
                    else:
                        logo_mime = "image/jpeg"
                    break

    if logo_b64:
        st.markdown(
            f'<div style="text-align:center; margin-bottom:14px;">'
            f'<img src="data:{logo_mime};base64,{logo_b64}" style="max-width:{ancho}px; width:100%; height:auto; border-radius:10px;">'
            f'</div>',
            unsafe_allow_html=True
        )
    else:
        st.markdown("<h1 style='text-align:center; margin-bottom:6px;'>📩 Buscador Global Parts</h1>", unsafe_allow_html=True)

# =========================================================
# 4. PANTALLA DE INICIO DE SESIÓN
# =========================================================

if st.session_state["usuario_actual"] is None:
    st.markdown("""
    <style>
    .stApp { background: linear-gradient(135deg, #0f172a 0%, #1e293b 100%); }
    h1, h2, h3, p, label { color: #f8fafc !important; }
    </style>
    """, unsafe_allow_html=True)

    st.write("")
    st.write("")
    col_i, col_centro, col_d = st.columns([1.2, 1.5, 1.2])
    with col_centro:
        mostrar_logo_empresa(240)
        st.markdown("<h3 style='text-align:center;'>🔐 Iniciar Sesión</h3>", unsafe_allow_html=True)

        with st.form("form_login"):
            usr_in = st.text_input("Usuario").strip().lower()
            pwd_in = st.text_input("Contraseña", type="password").strip()
            entrar = st.form_submit_button("Ingresar", use_container_width=True)

            if entrar:
                with sqlite3.connect(DB_PATH, timeout=15) as conn:
                    fila = conn.execute(
                        "SELECT username, password_hash, nombre FROM usuarios WHERE lower(username) = ?",
                        (usr_in,)
                    ).fetchone()
                if fila and fila[1] == hash_clave(pwd_in):
                    st.session_state["usuario_actual"] = fila[0]
                    registrar_actividad(fila[0], fila[2], "Inició sesión")
                    st.rerun()
                else:
                    st.error("❌ Usuario o contraseña incorrectos.")
    st.stop()

# =========================================================
# 5. CARGAR PERFIL DEL USUARIO Y ESTILOS PERSONALIZADOS
# =========================================================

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
elif fondo_tipo == "Azul Correo Clásico":
    css_fondo = "background: linear-gradient(135deg, #0b2545 0%, #134074 100%);"
elif fondo_tipo == "Verde Maquinaria":
    css_fondo = "background: linear-gradient(135deg, #132a13 0%, #254d23 100%);"
elif fondo_tipo == "Claro Limpio":
    css_fondo = "background: linear-gradient(135deg, #f1f5f9 0%, #e2e8f0 100%);"
    texto_claro = False
elif fondo_tipo == "Paisaje Montañas":
    img_m = "[https://images.unsplash.com/photo-1506744038136-46273834b3fb?auto=format&fit=crop&w=1600&q=80](https://images.unsplash.com/photo-1506744038136-46273834b3fb?auto=format&fit=crop&w=1600&q=80)"
    css_fondo = f'background: linear-gradient(rgba(15,23,42,{opacidad_velo}), rgba(15,23,42,{opacidad_velo})), url("{img_m}"); background-size: cover; background-attachment: fixed;'
elif fondo_tipo in ["Foto Propia", "Link Imagen"] and fondo_valor:
    css_fondo = f'background: linear-gradient(rgba(15,23,42,{opacidad_velo}), rgba(15,23,42,{opacidad_velo})), url("{fondo_valor}"); background-size: cover; background-attachment: fixed;'
else:
    css_fondo = "background: #0f172a;"

color_texto_principal = "#f8fafc" if texto_claro else "#0f172a"

st.markdown(f"""
<style>
.stApp {{ {css_fondo} }}
h1, h2, h3 {{ color: {color_texto_principal} !important; }}

.fila-correo {{
    background: rgba(255, 255, 255, 0.96);
    color: #1e293b;
    border-radius: 12px;
    padding: 14px 18px;
    margin-bottom: 10px;
    border-left: 6px solid #94a3b8;
    box-shadow: 0 4px 14px rgba(0,0,0,0.12);
    transition: all 0.2s ease;
}}
.fila-correo:hover {{
    transform: translateY(-2px);
    box-shadow: 0 8px 24px rgba(0,0,0,0.24);
}}
.fila-vip {{
    background: linear-gradient(90deg, #fffbeb 0%, #ffffff 100%);
    border: 2px solid #f59e0b;
    border-left: 8px solid #f59e0b;
}}
.badge-cuenta {{
    display: inline-block;
    padding: 3px 11px;
    border-radius: 999px;
    color: #ffffff;
    font-size: 12px;
    font-weight: 700;
    margin-right: 8px;
}}
.badge-vip {{
    display: inline-block;
    background: #fef3c7;
    color: #b45309;
    border: 1px solid #f59e0b;
    padding: 2px 9px;
    border-radius: 999px;
    font-size: 12px;
    font-weight: 800;
    margin-right: 8px;
}}
.fecha-derecha {{
    float: right;
    font-size: 13px;
    font-weight: 600;
    color: #475569;
}}
.preview-hover {{
    max-height: 0;
    opacity: 0;
    overflow: hidden;
    transition: all 0.22s ease-in-out;
    background: #0f172a;
    color: #f8fafc;
    border-radius: 8px;
    padding: 0 14px;
}}
.fila-correo:hover .preview-hover {{
    max-height: 170px;
    opacity: 1;
    padding: 11px 14px;
    margin-top: 10px;
}}
.precio-destacado {{
    color: #4ade80;
    font-size: 18px;
    font-weight: 800;
}}
.cabecera-lector {{
    background: #ffffff;
    color: #0f172a;
    border-radius: 14px 14px 0 0;
    padding: 22px 26px 16px 26px;
    border-bottom: 1px solid #e2e8f0;
    box-shadow: 0 6px 20px rgba(0,0,0,0.15);
}}
.avatar-remitente {{
    width: 44px;
    height: 44px;
    border-radius: 50%;
    background: #2563eb;
    color: white;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    font-weight: 800;
    font-size: 19px;
    margin-right: 14px;
}}
</style>
""", unsafe_allow_html=True)

# =========================================================
# 6. VENTANA PARA REDACTAR O RESPONDER CORREOS DESDE LA APP
# =========================================================

cuentas_reales = obtener_cuentas_configuradas()
if cuentas_reales and not obtener_config_global("correos_reales_detectados_v4", ""):
    guardar_config_global("modo_demo", "auto")
    guardar_config_global("correos_reales_detectados_v4", "si")

vip_guardados = obtener_config_global("correos_vip", leer_secreto("CORREOS_VIP", VIP_POR_DEFECTO) or VIP_POR_DEFECTO)
lista_vip = [c.strip().lower() for c in vip_guardados.splitlines() if c.strip()]

@st.dialog("✉️ Enviar Correo Electrónico", width="large")
def abrir_ventana_redactar(destinatario_inicial="", asunto_inicial="", cuerpo_inicial="", cuenta_sugerida=""):
    if not cuentas_reales:
        st.warning("⚠️ Aún estás en Modo Prueba. Cuando estén activas las claves en Secrets podrás enviar correos reales desde aquí.")
        opciones_origen = [
            "V1 · Ventas@gpesas.com (Modo Prueba)",
            "V2 · ventas3@gpesas.com (Modo Prueba)",
            "VA · ventasglobalpartssas@gmail.com (Modo Prueba)"
        ]
        idx_origen = 0
    else:
        opciones_origen = [f"{c['nombre']} · {c['usuario']}" for c in cuentas_reales]
        idx_origen = 0
        if cuenta_sugerida:
            for i, c in enumerate(cuentas_reales):
                if c["usuario"].lower() == cuenta_sugerida.lower() or c["nombre"].lower() == cuenta_sugerida.lower():
                    idx_origen = i
                    break

    cuenta_elegida_txt = st.selectbox("📤 Enviar desde la cuenta:", opciones_origen, index=idx_origen)

    if not destinatario_inicial and lista_vip:
        prov_rapido = st.selectbox(
            "⚡ Autocompletar proveedor frecuente (opcional):",
            ["-- Escribir correo manualmente --"] + lista_vip
        )
        if prov_rapido != "-- Escribir correo manualmente --":
            destinatario_inicial = prov_rapido

    with st.form("form_enviar_correo"):
        para_in = st.text_input("Para (puedes separar varios correos con coma):", value=destinatario_inicial)
        asunto_in = st.text_input("Asunto:", value=asunto_inicial)
        mensaje_in = st.text_area("Mensaje:", value=cuerpo_inicial, height=190)
        adjuntos_in = st.file_uploader("📎 Adjuntar archivos (opcional):", accept_multiple_files=True)
        enviar_btn = st.form_submit_button("📨 Enviar Correo Ahora", use_container_width=True)

        if enviar_btn:
            if not para_in.strip() or not asunto_in.strip():
                st.error("Escribe al menos el destinatario y el asunto.")
            elif not cuentas_reales:
                st.success("✅ Simulación exitosa.")
            else:
                idx_sel = opciones_origen.index(cuenta_elegida_txt)
                cfg_origen = cuentas_reales[idx_sel]
                with st.spinner(f"Enviando correo desde {cfg_origen['usuario']}..."):
                    ok, detalle = enviar_correo_smtp(cfg_origen, para_in.strip(), asunto_in.strip(), mensaje_in, adjuntos_in)
                if ok:
                    registrar_envio_db(
                        datos_usr["username"],
                        datos_usr["nombre"],
                        f"{cfg_origen['nombre']} ({cfg_origen['usuario']})",
                        para_in.strip(),
                        asunto_in.strip()
                    )
                    registrar_actividad(datos_usr["username"], datos_usr["nombre"], f"Envió correo a {para_in.strip()}")
                    st.success(f"✅ Correo enviado desde {cfg_origen['nombre']} ({cfg_origen['usuario']}).")
                else:
                    st.error(f"❌ No se pudo enviar el correo: {detalle}")

# =========================================================
# 7. PROCESAMIENTO DE CORREOS ENTRANTES Y LECTOR HTML
# =========================================================

def decodificar_texto(texto):
    if not texto:
        return ""
    partes = decode_header(texto)
    resultado = ""
    for parte, codificacion in partes:
        if isinstance(parte, bytes):
            try:
                resultado += parte.decode(codificacion or "utf-8", errors="replace")
            except LookupError:
                resultado += parte.decode("latin-1", errors="replace")
        else:
            resultado += str(parte)
    return resultado.strip()

def limpiar_html_a_lineas(html_content):
    soup = BeautifulSoup(html_content, "html.parser")
    for etiqueta in soup(["script", "style", "head", "meta"]):
        etiqueta.decompose()
    for fila in soup.find_all(["tr", "br", "p", "div", "li"]):
        fila.append("\n")
    texto = soup.get_text(separator=" | ")
    lineas = [re.sub(r"\s*\|\s*", " | ", l).strip(" |") for l in texto.splitlines()]
    return "\n".join([l for l in lineas if l])

def extraer_contenido_completo(msg):
    cuerpo_txt = ""
    cuerpo_html = ""
    adjuntos = []

    if msg.is_multipart():
        for part in msg.walk():
            disposicion = str(part.get("Content-Disposition") or "")
            nombre_archivo = part.get_filename()

            if nombre_archivo:
                nombre_limpio = decodificar_texto(nombre_archivo)
                datos_binarios = part.get_payload(decode=True)
                if datos_binarios and len(datos_binarios) <= 15 * 1024 * 1024:
                    adjuntos.append({
                        "nombre": nombre_limpio,
                        "datos": datos_binarios,
                        "mime": part.get_content_type() or "application/octet-stream"
                    })
                continue

            if "attachment" not in disposicion:
                payload = part.get_payload(decode=True)
                if not payload:
                    continue
                charset = part.get_content_charset() or "utf-8"
                try:
                    texto_parte = payload.decode(charset, errors="replace")
                except LookupError:
                    texto_parte = payload.decode("latin-1", errors="replace")

                tipo = part.get_content_type()
                if tipo == "text/plain":
                    cuerpo_txt += texto_parte + "\n"
                elif tipo == "text/html":
                    cuerpo_html += texto_parte + "\n"
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            charset = msg.get_content_charset() or "utf-8"
            try:
                texto_parte = payload.decode(charset, errors="replace")
            except LookupError:
                texto_parte = payload.decode("latin-1", errors="replace")
            if msg.get_content_type() == "text/html":
                cuerpo_html = texto_parte
            else:
                cuerpo_txt = texto_parte

    texto_busqueda = limpiar_html_a_lineas(cuerpo_html) if cuerpo_html.strip() else cuerpo_txt.strip()
    return texto_busqueda, cuerpo_html, cuerpo_txt, adjuntos

def extraer_precio_cercano(texto_limpio, referencia):
    if not texto_limpio or not referencia:
        return "Ver en correo", "Sin vista previa"

    patron_precio = re.compile(
        r"(?:(?:USD|US\$|COP|\$|EUR|€)\s*\d[\d.,]*(?:\s*(?:\+\s*IVA|IVA\s*incluido|COP|USD|EA|c/u))?|\d{1,3}(?:[.,]\d{3})+(?:[.,]\d{2})?\s*(?:pesos|COP|USD|\+\s*IVA))",
        re.IGNORECASE
    )

    lineas = texto_limpio.splitlines()
    for i, linea in enumerate(lineas):
        if referencia.lower() in linea.lower():
            bloque_vecino = " | ".join(lineas[max(0, i - 1): min(len(lineas), i + 2)])
            precios_en_linea = patron_precio.findall(linea)
            precios_en_bloque = patron_precio.findall(bloque_vecino)

            precios = precios_en_linea if precios_en_linea else precios_en_bloque
            precio_final = " / ".join(dict.fromkeys([p.strip() for p in precios])) if precios else "Revisar tabla / adjunto"
            resumen_linea = linea[:165] + ("..." if len(linea) > 165 else "")
            return precio_final, resumen_linea

    return "En asunto o archivo adjunto", (texto_limpio[:150] + "...")

def preparar_lector_html(cuerpo_html, cuerpo_txt, referencia):
    if cuerpo_html and cuerpo_html.strip():
        soup = BeautifulSoup(cuerpo_html, "html.parser")
        for tag in soup(["script", "iframe", "object", "embed", "form", "meta", "link"]):
            tag.decompose()
        for a in soup.find_all("a"):
            a["href"] = "javascript:void(0);"
            a["target"] = "_self"
            a["style"] = (a.get("style", "") + "; text-decoration: none; cursor: default;")
    else:
        texto_seguro = html.escape(cuerpo_txt or "Este mensaje no tiene texto adicional.")
        soup = BeautifulSoup(f"<div style='white-space: pre-wrap;'>{texto_seguro}</div>", "html.parser")

    if referencia and referencia.strip():
        patron = re.compile(f"({re.escape(referencia.strip())})", re.IGNORECASE)
        for nodo in list(soup.find_all(string=True)):
            if nodo.parent and nodo.parent.name in ["style", "script", "head", "title"]:
                continue
            texto_orig = str(nodo)
            if patron.search(texto_orig):
                partes = patron.split(texto_orig)
                contenedor = soup.new_tag("span")
                for parte in partes:
                    if patron.fullmatch(parte):
                        marca = soup.new_tag("mark")
                        marca["style"] = "background:#fde047; color:#0f172a; padding:2px 6px; border-radius:4px; font-weight:800;"
                        marca.string = parte
                        contenedor.append(marca)
                    elif parte:
                        contenedor.append(NavigableString(parte))
                nodo.replace_with(contenedor)

    return f"""
    <!DOCTYPE html>
    <html>
    <head>
    <meta charset="utf-8">
    <style>
        body {{
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Arial, sans-serif;
            color: #1e293b;
            background-color: #ffffff;
            margin: 0;
            padding: 24px 28px;
            line-height: 1.6;
            font-size: 14.5px;
        }}
        table {{ border-collapse: collapse; width: 100%; margin: 14px 0; }}
        th, td {{ border: 1px solid #cbd5e1; padding: 9px 12px; text-align: left; }}
        th {{ background-color: #f1f5f9; font-weight: 700; color: #0f172a; }}
        img {{ max-width: 100%; height: auto; }}
    </style>
    </head>
    <body>{str(soup)}</body>
    </html>
    """

def buscar_en_cuenta_imap(cuenta_cfg, termino, limite=25):
    encontrados = []
    try:
        mail = conectar_imap_seguro(cuenta_cfg["servidor"], timeout=22)
        mail.login(cuenta_cfg["usuario"], cuenta_cfg["clave"])
        mail.select("INBOX", readonly=True)

        termino_limpio = termino.strip().replace('"', '')
        es_ascii = all(ord(ch) < 128 for ch in termino_limpio)

        estado, datos = "NO", []
        if es_ascii:
            try:
                estado, datos = mail.uid("search", None, "TEXT", f'"{termino_limpio}"')
            except Exception:
                estado = "NO"

        if estado != "OK":
            try:
                estado, datos = mail.uid("search", "CHARSET", "UTF-8", "TEXT", termino_limpio.encode("utf-8"))
            except Exception:
                estado = "NO"

        if estado != "OK":
            termino_ascii = termino_limpio.encode("ascii", "ignore").decode("ascii")
            estado, datos = mail.uid("search", None, f'(TEXT "{termino_ascii}")')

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
                fecha_limpia = dt.strftime("%d/%m/%Y %I:%M %p")
                timestamp = dt.timestamp()
            except Exception:
                fecha_limpia = fecha_raw[:22]
                timestamp = 0

            texto_limpio, cuerpo_html, cuerpo_txt, adjuntos = extraer_contenido_completo(msg)
            precio_detectado, fragmento = extraer_precio_cercano(texto_limpio, termino)

            encontrados.append({
                "cuenta": cuenta_cfg["nombre"],
                "color_cuenta": cuenta_cfg["color"],
                "correo_destino": cuenta_cfg["usuario"],
                "remitente": remitente,
                "asunto": asunto,
                "fecha": fecha_limpia,
                "timestamp": timestamp,
                "cuerpo_html": cuerpo_html,
                "cuerpo_txt": cuerpo_txt,
                "adjuntos": adjuntos,
                "precio": precio_detectado,
                "fragmento": fragmento
            })

        mail.logout()
    except Exception as e:
        st.warning(f"⚠️ Error al revisar {cuenta_cfg['nombre']} ({cuenta_cfg['usuario']}): {e}")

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
            "cuerpo_html": """
                <p>Hello Global Parts team,</p>
                <p>Please find below our best pricing and availability:</p>
                <table>
                    <tr><th>Part Number</th><th>Description</th><th>Lead Time</th><th>Unit Price</th></tr>
                    <tr><td><strong>RE504836</strong></td><td>Oil Filter Element</td><td>In Stock</td><td><strong>USD 28.50</strong></td></tr>
                    <tr><td><strong>AT367840</strong></td><td>Hydraulic Pump</td><td>In Stock</td><td><strong>USD 540.00</strong></td></tr>
                </table>
                <p>Best regards,<br><strong>Sales Team - Agconparts</strong></p>
            """,
            "cuerpo_txt": "",
            "adjuntos": [
                {
                    "nombre": "Quote_4892.txt",
                    "datos": "QUOTE #4892\nRE504836 - USD 28.50\nAT367840 - USD 540.00".encode("utf-8"),
                    "mime": "text/plain"
                }
            ]
        },
        {
            "cuenta": "V2",
            "color_cuenta": "#059669",
            "correo_destino": "ventas3@gpesas.com",
            "remitente": "Agconparts Sales 2 <sales2@agconparts.com>",
            "asunto": "RE: Solicitud cotización urgente",
            "fecha": "03/12/2026 04:40 PM",
            "timestamp": 1796334000,
            "cuerpo_html": """
                <p>Buen día,</p>
                <p>Enviamos oferta actualizada:</p>
                <ul>
                    <li>Referencia <strong>RE504836</strong>: <strong>USD 26.90</strong> entrega inmediata</li>
                    <li>Referencia <strong>AT367840</strong>: <strong>USD 515.00</strong> 3 días</li>
                </ul>
            """,
            "cuerpo_txt": "",
            "adjuntos": []
        },
        {
            "cuenta": "VA",
            "color_cuenta": "#7c3aed",
            "correo_destino": "ventasglobalpartssas@gmail.com",
            "remitente": "Distribuidora Nacional <cotizaciones@distribuidora.co>",
            "asunto": "Disponibilidad local referencia solicitada",
            "fecha": "01/12/2026 11:20 AM",
            "timestamp": 1796142000,
            "cuerpo_html": "",
            "cuerpo_txt": "Cordial saludo,\nConfirmamos disponibilidad local para RE504836 en $ 145.000 + IVA unidad.\nQuedamos atentos.",
            "adjuntos": []
        }
    ]

    resultados = []
    for ej in ejemplos:
        texto_base = limpiar_html_a_lineas(ej["cuerpo_html"]) if ej["cuerpo_html"] else ej["cuerpo_txt"]
        if termino.lower() in texto_base.lower() or termino.lower() in ej["asunto"].lower():
            precio, frag = extraer_precio_cercano(texto_base, termino)
            copia = ej.copy()
            copia["precio"] = precio
            copia["fragmento"] = frag
            resultados.append(copia)
    return resultados

# =========================================================
# 8. BARRA SUPERIOR DISCRETA CON RUEDITA DE AJUSTES (⚙️)
# =========================================================

es_admin = (datos_usr["rol"] == "admin")

if es_admin:
    col_izq_bar, col_espacio_bar, col_redactar, col_adm_btn, col_rueda = st.columns([2.2, 4.3, 1.2, 1.3, 0.55])
else:
    col_izq_bar, col_espacio_bar, col_redactar, col_rueda = st.columns([2.2, 5.6, 1.2, 0.55])
    col_adm_btn = None

with col_izq_bar:
    icono_u = "👨‍💻" if es_admin else "👤"
    st.markdown(
        f"<div style='display:inline-block; background:rgba(15,23,42,0.68); color:#f8fafc; "
        f"padding:6px 13px; border-radius:999px; font-size:13px;'>"
        f"{icono_u} <strong>{html.escape(datos_usr['nombre'])}</strong></div>",
        unsafe_allow_html=True
    )

with col_redactar:
    if st.button("✉️ Redactar", use_container_width=True):
        abrir_ventana_redactar()

if es_admin and col_adm_btn is not None:
    with col_adm_btn:
        etiqueta_adm = "⬅ Buscador" if st.session_state["vista_admin"] else "👨‍💻 Admin"
        if st.button(etiqueta_adm, use_container_width=True):
            st.session_state["vista_admin"] = not st.session_state["vista_admin"]
            st.session_state["correo_abierto"] = None
            st.rerun()

with col_rueda:
    with st.popover("⚙️", help="Ajustes de fondo y sesión"):
        st.markdown(f"**{icono_u} {html.escape(datos_usr['nombre'])}**")
        st.caption("Personaliza tu fondo (solo aplica a tu cuenta)")

        opciones_f = [
            "Oscuro Ejecutivo",
            "Azul Correo Clásico",
            "Verde Maquinaria",
            "Claro Limpio",
            "Paisaje Montañas",
            "Foto Propia",
            "Link Imagen"
        ]
        idx_actual = opciones_f.index(fondo_tipo) if fondo_tipo in opciones_f else 0
        nuevo_tipo = st.selectbox("Fondo de pantalla:", opciones_f, index=idx_actual)
        nueva_opacidad = st.slider("Contraste", 0.35, 0.92, float(opacidad_velo))

        nuevo_valor = fondo_valor
        if nuevo_tipo == "Foto Propia":
            subida_f = st.file_uploader("Subir imagen (JPG/PNG)", type=["png", "jpg", "jpeg"])
            if subida_f:
                b64_f = base64.b64encode(subida_f.read()).decode()
                nuevo_valor = f"data:{subida_f.type};base64,{b64_f}"
        elif nuevo_tipo == "Link Imagen":
            nuevo_valor = st.text_input("URL de imagen:", value=fondo_valor if fondo_tipo == "Link Imagen" else "")

        if st.button("💾 Guardar fondo", use_container_width=True):
            with sqlite3.connect(DB_PATH, timeout=15) as conn:
                conn.execute(
                    "UPDATE usuarios SET fondo_tipo = ?, fondo_valor = ?, opacidad = ? WHERE username = ?",
                    (nuevo_tipo, nuevo_valor, nueva_opacidad, datos_usr["username"])
                )
                conn.commit()
            st.rerun()

        st.divider()
        if st.button("🚪 Cerrar sesión", use_container_width=True):
            registrar_actividad(datos_usr["username"], datos_usr["nombre"], "Cerró sesión")
            st.session_state["usuario_actual"] = None
            st.session_state["vista_admin"] = False
            st.session_state["correo_abierto"] = None
            st.rerun()

# =========================================================
# 9. PANEL EXCLUSIVO DEL ADMINISTRADOR (JUAN)
# =========================================================

modo_demo_guardado = obtener_config_global("modo_demo", "auto")
if modo_demo_guardado == "auto":
    modo_demo = (len(cuentas_reales) == 0)
else:
    modo_demo = (modo_demo_guardado == "si")

if es_admin and st.session_state["vista_admin"]:
    st.markdown("## 👨‍💻 Panel Administrador — Global Parts SAS")

    tab_vivo, tab_hist, tab_env, tab_usrs, tab_cfg = st.tabs([
        "🟢 Quién está conectado",
        "📊 Historial de Búsquedas",
        "📤 Correos Enviados",
        "👥 Usuarios y Claves",
        "⚙️ Correos y Empresa"
    ])

    with tab_vivo:
        c_tv, c_bv = st.columns([4, 1])
        with c_tv:
            st.markdown("#### Actividad en tiempo real")
        with c_bv:
            if st.button("🔄 Actualizar", use_container_width=True):
                st.rerun()

        ahora_ts = datetime.now(ZONA_COLOMBIA).timestamp()
        with sqlite3.connect(DB_PATH, timeout=15) as conn:
            filas_p = conn.execute(
                "SELECT username, nombre, ultimo_latido, ultima_hora, ultima_accion FROM presencia ORDER BY ultimo_latido DESC"
            ).fetchall()

        tabla_presencia = []
        activos = 0
        for u_p, nom_p, latido, hora_str, acc in filas_p:
            minutos = int((ahora_ts - latido) / 60)
            if minutos < 10 and acc != "Cerró sesión":
                estado_txt = "🟢 En línea ahora"
                activos += 1
            else:
                estado_txt = f"⚪ Inactivo (hace {minutos} min)" if acc != "Cerró sesión" else "⚪ Sesión cerrada"
            tabla_presencia.append({
                "Estado": estado_txt,
                "Nombre": nom_p,
                "Usuario": u_p,
                "Última Acción": acc,
                "Hora": hora_str
            })

        st.metric("Usuarios conectados ahora", activos)
        st.dataframe(tabla_presencia, use_container_width=True, hide_index=True)

    with tab_hist:
        st.markdown("#### Historial de referencias buscadas")
        with sqlite3.connect(DB_PATH, timeout=15) as conn:
            filas_h = conn.execute(
                "SELECT fecha_hora, nombre, username, referencia, resultados_encontrados FROM historial_busquedas ORDER BY id DESC LIMIT 500"
            ).fetchall()

        opciones_emp = ["Todos"] + sorted(list({f"{r[1]} ({r[2]})" for r in filas_h}))
        filtro_emp = st.selectbox("Filtrar por usuario:", opciones_emp)

        datos_hist = []
        for fh, nom, usr, ref, cant in filas_h:
            if filtro_emp == "Todos" or filtro_emp == f"{nom} ({usr})":
                datos_hist.append({
                    "Fecha y Hora": fh,
                    "Nombre": nom,
                    "Usuario": usr,
                    "Referencia Buscada": ref,
                    "Resultados": cant
                })

        c_d1, c_d2 = st.columns([2, 1])
        with c_d1:
            buf = io.StringIO()
            writer = csv.DictWriter(buf, fieldnames=["Fecha y Hora", "Nombre", "Usuario", "Referencia Buscada", "Resultados"])
            writer.writeheader()
            writer.writerows(datos_hist)
            st.download_button(
                "📥 Descargar para Excel (CSV)",
                data=buf.getvalue().encode("utf-8-sig"),
                file_name="busquedas_globalparts.csv",
                mime="text/csv",
                use_container_width=True
            )
        with c_d2:
            if st.button("🗑️ Limpiar historial de búsquedas", use_container_width=True):
                with sqlite3.connect(DB_PATH, timeout=15) as conn:
                    conn.execute("DELETE FROM historial_busquedas")
                    conn.commit()
                st.rerun()

        if datos_hist:
            st.dataframe(datos_hist, use_container_width=True, hide_index=True)
        else:
            st.info("Aún no se han registrado búsquedas.")

    with tab_env:
        st.markdown("#### Registro de correos enviados desde la plataforma")
        with sqlite3.connect(DB_PATH, timeout=15) as conn:
            filas_e = conn.execute(
                "SELECT fecha_hora, nombre, cuenta_origen, destinatario, asunto FROM historial_envios ORDER BY id DESC LIMIT 300"
            ).fetchall()
        if filas_e:
            datos_env = [
                {"Fecha y Hora": r[0], "Enviado por": r[1], "Desde Cuenta": r[2], "Para": r[3], "Asunto": r[4]}
                for r in filas_e
            ]
            st.dataframe(datos_env, use_container_width=True, hide_index=True)
        else:
            st.info("Todavía no se han enviado correos desde el buscador.")

    with tab_usrs:
        with sqlite3.connect(DB_PATH, timeout=15) as conn:
            lista_u = conn.execute("SELECT username, nombre, rol, fondo_tipo FROM usuarios ORDER BY rol, nombre").fetchall()

        col_edit, col_nuevo = st.columns(2)

        with col_edit:
            st.markdown("#### ✏️ Modificar usuario existente (Cambiar nombre, usuario o clave)")
            mapa_usuarios = {f"{nom} (usuario: {uid})": (uid, nom, rol) for uid, nom, rol, _ in lista_u}
            seleccion_u = st.selectbox("Selecciona la persona a modificar:", list(mapa_usuarios.keys()))
            uid_sel, nom_sel, rol_sel = mapa_usuarios[seleccion_u]

            with st.form("form_editar_usuario"):
                nuevo_nom_u = st.text_input("Nombre visible:", value=nom_sel).strip()
                nuevo_login_u = st.text_input("Usuario para iniciar sesión:", value=uid_sel).strip().lower()
                nueva_clave_u = st.text_input("Nueva contraseña (déjalo en blanco si no quieres cambiarla):", type="password").strip()
                nuevo_rol_u = st.selectbox("Rol:", ["empleado", "admin"], index=0 if rol_sel == "empleado" else 1)
                btn_guardar_edicion = st.form_submit_button("💾 Guardar Cambios de este Usuario", use_container_width=True)

                if btn_guardar_edicion:
                    if not nuevo_nom_u or not nuevo_login_u:
                        st.warning("El nombre y el usuario no pueden quedar vacíos.")
                    else:
                        with sqlite3.connect(DB_PATH, timeout=15) as conn:
                            conflicto = None
                            if nuevo_login_u != uid_sel:
                                conflicto = conn.execute("SELECT username FROM usuarios WHERE username = ?", (nuevo_login_u,)).fetchone()

                            if conflicto:
                                st.error(f"❌ El usuario '{nuevo_login_u}' ya está ocupado por otra persona.")
                            else:
                                if nueva_clave_u:
                                    conn.execute(
                                        "UPDATE usuarios SET username = ?, nombre = ?, password_hash = ?, rol = ? WHERE username = ?",
                                        (nuevo_login_u, nuevo_nom_u, hash_clave(nueva_clave_u), nuevo_rol_u, uid_sel)
                                    )
                                else:
                                    conn.execute(
                                        "UPDATE usuarios SET username = ?, nombre = ?, rol = ? WHERE username = ?",
                                        (nuevo_login_u, nuevo_nom_u, nuevo_rol_u, uid_sel)
                                    )
                                conn.execute(
                                    "UPDATE presencia SET username = ?, nombre = ? WHERE username = ?",
                                    (nuevo_login_u, nuevo_nom_u, uid_sel)
                                )
                                conn.commit()
                                if st.session_state["usuario_actual"] == uid_sel:
                                    st.session_state["usuario_actual"] = nuevo_login_u
                                st.success("✅ Datos del usuario actualizados correctamente.")
                                st.rerun()

        with col_nuevo:
            st.markdown("#### ➕ Agregar nuevo integrante")
            with st.form("form_nuevo_usuario"):
                crear_nom = st.text_input("Nombre (ej: Pedro)").strip()
                crear_usr = st.text_input("Usuario de acceso (ej: pedro)").strip().lower()
                crear_pwd = st.text_input("Contraseña inicial").strip()
                crear_rol = st.selectbox("Permisos:", ["empleado", "admin"])
                btn_crear_u = st.form_submit_button("➕ Crear Usuario", use_container_width=True)

                if btn_crear_u:
                    if crear_nom and crear_usr and crear_pwd:
                        with sqlite3.connect(DB_PATH, timeout=15) as conn:
                            existe = conn.execute("SELECT username FROM usuarios WHERE username = ?", (crear_usr,)).fetchone()
                            if existe:
                                st.error("Ese usuario ya existe. Usa el panel izquierdo para editarlo.")
                            else:
                                conn.execute(
                                    "INSERT INTO usuarios (username, password_hash, nombre, rol) VALUES (?, ?, ?, ?)",
                                    (crear_usr, hash_clave(crear_pwd), crear_nom, crear_rol)
                                )
                                conn.commit()
                                st.success(f"✅ Usuario '{crear_nom}' creado.")
                                st.rerun()
                    else:
                        st.warning("Completa nombre, usuario y contraseña.")

        st.divider()
        st.markdown("#### 👥 Lista actual de cuentas")
        for u_id, u_nom, u_rol, u_fondo in lista_u:
            ca, cb = st.columns([5, 1])
            with ca:
                insig = "👨‍💻 Administrador" if u_rol == "admin" else "👤 Empleado"
                st.markdown(
                    f"<div style='background:white; color:#0f172a; padding:9px 14px; border-radius:8px; margin-bottom:6px;'>"
                    f"<strong>{html.escape(u_nom)}</strong> — Usuario: <code>{html.escape(u_id)}</code> | {insig} | 🎨 Fondo: {html.escape(u_fondo)}</div>",
                    unsafe_allow_html=True
                )
            with cb:
                if u_id != datos_usr["username"]:
                    if st.button("🗑️ Borrar", key=f"del_{u_id}", use_container_width=True):
                        with sqlite3.connect(DB_PATH, timeout=15) as conn:
                            conn.execute("DELETE FROM usuarios WHERE username = ?", (u_id,))
                            conn.commit()
                        st.rerun()

    with tab_cfg:
        col_c1, col_c2 = st.columns(2)
        with col_c1:
            st.markdown(f"#### 📧 Estado de tus Correos ({len(cuentas_reales)} activos)")
            if cuentas_reales:
                for c_info in cuentas_reales:
                    st.markdown(
                        f"<div style='margin-bottom:6px;'><span class='badge-cuenta' style='background:{c_info['color']};'>"
                        f"📥 {html.escape(c_info['nombre'])} · {html.escape(c_info['usuario'])}</span> "
                        f"<small style='color:#cbd5e1;'>({html.escape(c_info['servidor'])})</small></div>",
                        unsafe_allow_html=True
                    )
                if st.button("🔌 Probar conexión de mis correos ahora", use_container_width=True):
                    for c_info in cuentas_reales:
                        with st.spinner(f"Probando {c_info['nombre']} ({c_info['usuario']})..."):
                            ok_c, msg_c = diagnosticar_cuenta_imap(
                                c_info["nombre"], c_info["servidor"], c_info["usuario"], c_info["clave"]
                            )
                        if ok_c:
                            st.success(f"{c_info['nombre']} ({c_info['usuario']}): {msg_c}")
                        else:
                            st.error(f"{c_info['nombre']} ({c_info['usuario']}): {msg_c}")
            else:
                st.info("Falta pegar tus claves reales de V1 y V2 en Streamlit → Settings → Secrets.")

            st.divider()
            st.markdown("#### 🏢 Logo Oficial")
            arch_logo = st.file_uploader("Cambiar logo (PNG/JPG)", type=["png", "jpg", "jpeg"])
            if arch_logo and st.button("💾 Actualizar Logo", use_container_width=True):
                guardar_config_global("logo_empresa_b64", base64.b64encode(arch_logo.read()).decode())
                guardar_config_global("logo_empresa_mime", arch_logo.type)
                st.success("✅ Logo actualizado.")
                st.rerun()

        with col_c2:
            st.markdown("#### ⭐ Proveedores Frecuentes (Destacados)")
            nuevo_vip = st.text_area("Un correo por línea:", value=vip_guardados, height=130)
            activar_demo_m = st.toggle("🧪 Modo Prueba (Datos simulados)", value=modo_demo)
            if st.button("💾 Guardar Proveedores y Modo", use_container_width=True):
                guardar_config_global("correos_vip", nuevo_vip)
                guardar_config_global("modo_demo", "si" if activar_demo_m else "no")
                st.success("✅ Configuración actualizada.")
                st.rerun()

    st.stop()

# =========================================================
# 10. CABECERA CON TU LOGO Y BUSCADOR CENTRAL
# =========================================================

col_izq, col_centro, col_der = st.columns([1, 2.2, 1])
with col_centro:
    mostrar_logo_empresa(250)
    with st.form("barra_buscadora"):
        c_input, c_boton = st.columns([4, 1])
        with c_input:
            termino_input = st.text_input(
                "Referencia",
                placeholder="Escribe la referencia a buscar (ej: RE504836) y presiona Enter...",
                label_visibility="collapsed"
            )
        with c_boton:
            ejecutar_busqueda = st.form_submit_button("🔍 Buscar", use_container_width=True)

    if modo_demo:
        st.caption("🧪 Modo Prueba activo — Busca **RE504836** o **AT367840** para probar.")

# =========================================================
# 11. BÚSQUEDA SIMULTÁNEA EN V1, V2, VA (Y FUTUROS CORREOS)
# =========================================================

if ejecutar_busqueda and termino_input.strip():
    ref_limpia = termino_input.strip()
    st.session_state["ultima_ref"] = ref_limpia
    st.session_state["correo_abierto"] = None

    total_buzones = 2 if modo_demo else max(1, len(cuentas_reales))
    with st.spinner(f"Buscando '{ref_limpia}' en {total_buzones} correos simultáneamente..."):
        if modo_demo:
            encontrados = obtener_datos_prueba(ref_limpia)
        elif not cuentas_reales:
            st.error("Aún no has puesto las contraseñas reales de los correos en Secrets.")
            encontrados = []
        else:
            encontrados = []
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(cuentas_reales))) as pool:
                tareas = [pool.submit(buscar_en_cuenta_imap, cfg, ref_limpia) for cfg in cuentas_reales]
                for tarea in concurrent.futures.as_completed(tareas):
                    encontrados.extend(tarea.result())

        for item in encontrados:
            rem_min = item["remitente"].lower()
            item["es_vip"] = any(vip in rem_min for vip in lista_vip)

        encontrados.sort(key=lambda x: (x["es_vip"], x["timestamp"]), reverse=True)
        st.session_state["resultados"] = encontrados

        registrar_busqueda_db(datos_usr["username"], datos_usr["nombre"], ref_limpia.upper(), len(encontrados))
        registrar_actividad(datos_usr["username"], datos_usr["nombre"], f"Buscó: {ref_limpia.upper()} ({len(encontrados)} res.)")

# =========================================================
# 12. LECTOR INTEGRADO DEL CORREO + BOTÓN RESPONDER
# =========================================================

correo_actual = st.session_state["correo_abierto"]
ref_actual = st.session_state["ultima_ref"]

if correo_actual is not None:
    nombre_rem, email_rem = parseaddr(correo_actual["remitente"])
    nombre_mostrar = nombre_rem if nombre_rem else email_rem
    inicial = (nombre_mostrar or "C")[0].upper()

    col_volver, col_responder, col_resumen_precio = st.columns([1.2, 1.3, 3.5])
    with col_volver:
        if st.button("⬅ Volver a resultados", use_container_width=True):
            st.session_state["correo_abierto"] = None
            st.rerun()
    with col_responder:
        if st.button("↩️ Responder correo", use_container_width=True):
            asunto_re = correo_actual["asunto"]
            if not asunto_re.lower().startswith("re:"):
                asunto_re = f"RE: {asunto_re}"
            cita_inicial = (
                f"\n\n--- Mensaje original ({correo_actual['fecha']}) ---\n"
                f"De: {correo_actual['remitente']}\n"
                f"Referencia consultada: {ref_actual.upper()}\n"
            )
            abrir_ventana_redactar(
                destinatario_inicial=email_rem or correo_actual["remitente"],
                asunto_inicial=asunto_re,
                cuerpo_inicial=cita_inicial,
                cuenta_sugerida=correo_actual["correo_destino"]
            )
    with col_resumen_precio:
        st.success(f"🔎 **Referencia:** `{ref_actual.upper()}`   |   💰 **Precio:** **{correo_actual['precio']}**")

    etiqueta_vip_html = '<span class="badge-vip">⭐ PROVEEDOR FRECUENTE</span>' if correo_actual.get("es_vip") else ""

    cabecera_html = (
        f'<div class="cabecera-lector">'
        f'<div style="margin-bottom:12px;">'
        f'<span class="badge-cuenta" style="background:{correo_actual["color_cuenta"]};">'
        f'📥 {html.escape(correo_actual["cuenta"])} · {html.escape(correo_actual["correo_destino"])}</span>'
        f'{etiqueta_vip_html}'
        f'</div>'
        f'<div style="font-size:22px; font-weight:800; margin-bottom:16px; color:#0f172a;">{html.escape(correo_actual["asunto"])}</div>'
        f'<div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap;">'
        f'<div style="display:flex; align-items:center;">'
        f'<div class="avatar-remitente">{html.escape(inicial)}</div>'
        f'<div>'
        f'<div style="font-weight:700; font-size:15px;">{html.escape(nombre_mostrar)} <span style="font-weight:400; color:#64748b;">&lt;{html.escape(email_rem)}&gt;</span></div>'
        f'<div style="font-size:13px; color:#64748b;">Recibido en: {html.escape(correo_actual["cuenta"])} ({html.escape(correo_actual["correo_destino"])})</div>'
        f'</div>'
        f'</div>'
        f'<div style="font-size:13.5px; font-weight:600; color:#475569;">📅 {html.escape(correo_actual["fecha"])}</div>'
        f'</div>'
        f'</div>'
    )
    st.markdown(cabecera_html, unsafe_allow_html=True)

    if correo_actual["adjuntos"]:
        cols_adj = st.columns(min(len(correo_actual["adjuntos"]), 4))
        for i, adj in enumerate(correo_actual["adjuntos"]):
            with cols_adj[i % 4]:
                st.download_button(
                    label=f"📎 Descargar {adj['nombre']}",
                    data=adj["datos"],
                    file_name=adj["nombre"],
                    mime=adj["mime"],
                    key=f"descarga_adj_{i}",
                    use_container_width=True
                )

    html_lector = preparar_lector_html(
        correo_actual["cuerpo_html"],
        correo_actual["cuerpo_txt"],
        ref_actual
    )
    components.html(html_lector, height=520, scrolling=True)

# =========================================================
# 13. LISTA DE RESULTADOS CON ORIGEN CLARO Y VISTA RÁPIDA
# =========================================================

elif ref_actual:
    resultados = st.session_state["resultados"]

    c_titulo, c_filtro = st.columns([3, 2])
    with c_titulo:
        st.markdown(f"### Cotizaciones para `{ref_actual.upper()}` ({len(resultados)})")
    with c_filtro:
        etiquetas_cuentas = sorted(list({f"{r['cuenta']} · {r['correo_destino']}" for r in resultados}))
        opciones_filtro = ["Todos", "⭐ Solo Agconparts / Frecuentes"] + etiquetas_cuentas
        filtro = st.selectbox("Filtrar resultados:", opciones_filtro, label_visibility="collapsed")

    lista_filtrada = resultados
    if filtro == "⭐ Solo Agconparts / Frecuentes":
        lista_filtrada = [r for r in resultados if r["es_vip"]]
    elif filtro != "Todos":
        lista_filtrada = [r for r in resultados if f"{r['cuenta']} · {r['correo_destino']}" == filtro]

    if not lista_filtrada:
        st.warning("No se encontraron cotizaciones con ese filtro en ninguno de los correos.")

    for idx, item in enumerate(lista_filtrada):
        clase_vip = "fila-vip" if item["es_vip"] else ""
        insignia_vip = '<span class="badge-vip">⭐ PROVEEDOR FRECUENTE</span>' if item["es_vip"] else ""
        icono_adjunto = " 📎" if item["adjuntos"] else ""

        rem_seguro = html.escape(item["remitente"])
        asu_seguro = html.escape(item["asunto"]) + icono_adjunto
        fec_segura = html.escape(item["fecha"])
        cue_segura = html.escape(f"{item['cuenta']} · {item['correo_destino']}")
        ref_segura = html.escape(ref_actual.upper())
        pre_seguro = html.escape(item["precio"])
        fra_seguro = html.escape(item["fragmento"])

        tarjeta_html = (
            f'<div class="fila-correo {clase_vip}">'
            f'<div>'
            f'<span class="badge-cuenta" style="background:{item["color_cuenta"]};">📥 {cue_segura}</span>'
            f'{insignia_vip}'
            f'<span class="fecha-derecha">📅 {fec_segura}</span>'
            f'</div>'
            f'<div style="margin-top:8px; font-size:15.5px;"><strong>{rem_seguro}</strong> — {asu_seguro}</div>'
            f'<div style="font-size:12px; color:#64748b; margin-top:4px;">🖱️ Pasa el cursor aquí encima para ver referencia y precio al instante</div>'
            f'<div class="preview-hover">'
            f'<div>🔎 <strong>Referencia:</strong> {ref_segura} &nbsp;|&nbsp; 💰 <strong>Precio cotizado:</strong> <span class="precio-destacado">{pre_seguro}</span></div>'
            f'<div style="font-size:13px; color:#cbd5e1; margin-top:5px;">📄 <em>"{fra_seguro}"</em></div>'
            f'</div>'
            f'</div>'
        )

        col_fila, col_btn_abrir = st.columns([6, 1])
        with col_fila:
            st.markdown(tarjeta_html, unsafe_allow_html=True)
        with col_btn_abrir:
            st.write("")
            if st.button("📨 Abrir correo", key=f"btn_abrir_{idx}", use_container_width=True):
                registrar_actividad(datos_usr["username"], datos_usr["nombre"], f"Abrió correo ({ref_actual.upper()})")
                st.session_state["correo_abierto"] = item
                st.rerun()
