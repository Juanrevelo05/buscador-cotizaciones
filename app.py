import streamlit as st
import streamlit.components.v1 as components
import imaplib
import email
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

# 1. CONFIGURACIÓN INICIAL
st.set_page_config(
    page_title="Buscador de Cotizaciones",
    page_icon="📩",
    layout="wide"
)

ZONA_COLOMBIA = timezone(timedelta(hours=-5))
DB_PATH = "sistema_cotizaciones.db"

PALETA_CORREOS = [
    "#2563eb", "#059669", "#7c3aed", "#ea580c",
    "#db2777", "#0891b2", "#4f46e5", "#b45309"
]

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
# 2. LECTURA SEGURA DE SECRETS Y BASE DE DATOS (USUARIOS/LOGS)
# =========================================================

def leer_secreto(clave, por_defecto=None):
    try:
        return st.secrets.get(clave, por_defecto)
    except Exception:
        return por_defecto

def hash_clave(clave):
    return hashlib.sha256(clave.encode("utf-8")).hexdigest()

def hora_actual_texto():
    return datetime.now(ZONA_COLOMBIA).strftime("%d/%m/%Y %I:%M:%S %p")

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
            CREATE TABLE IF NOT EXISTS config_global (
                clave TEXT PRIMARY KEY,
                valor TEXT
            )
        """)

        # Sincronizar Administrador principal desde Secrets (o crear admin de prueba inicial)
        admin_usr = str(leer_secreto("ADMIN_USER", "admin")).strip().lower()
        admin_pwd = str(leer_secreto("ADMIN_PASS", "admin123")).strip()
        admin_nom = str(leer_secreto("ADMIN_NOMBRE", "Administrador Principal")).strip()

        c.execute("SELECT username FROM usuarios WHERE username = ?", (admin_usr,))
        if c.fetchone():
            c.execute(
                "UPDATE usuarios SET password_hash = ?, rol = 'admin' WHERE username = ?",
                (hash_clave(admin_pwd), admin_usr)
            )
        else:
            c.execute(
                "INSERT INTO usuarios (username, password_hash, nombre, rol) VALUES (?, ?, ?, 'admin')",
                (admin_usr, hash_clave(admin_pwd), admin_nom)
            )

        # Sincronizar empleados fijos definidos en Secrets (si existen)
        empleados_secrets = leer_secreto("EMPLEADOS", None)
        if empleados_secrets and hasattr(empleados_secrets, "items"):
            for usr_emp, pwd_emp in empleados_secrets.items():
                u_limpio = str(usr_emp).strip().lower()
                p_limpio = str(pwd_emp).strip()
                c.execute("SELECT username FROM usuarios WHERE username = ?", (u_limpio,))
                if c.fetchone():
                    c.execute("UPDATE usuarios SET password_hash = ? WHERE username = ?", (hash_clave(p_limpio), u_limpio))
                else:
                    c.execute(
                        "INSERT INTO usuarios (username, password_hash, nombre, rol) VALUES (?, ?, ?, 'empleado')",
                        (u_limpio, hash_clave(p_limpio), u_limpio.capitalize())
                    )
        elif leer_secreto("ADMIN_USER", None) is None:
            # Si aún no hay Secrets configurados, crear 1 vendedor de ejemplo para probar
            c.execute("SELECT username FROM usuarios WHERE username = 'vendedor1'")
            if not c.fetchone():
                c.execute(
                    "INSERT INTO usuarios (username, password_hash, nombre, rol) VALUES (?, ?, ?, 'empleado')",
                    ("vendedor1", hash_clave("1234"), "Vendedor Ejemplo")
                )
        conn.commit()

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
# 3. DETECCIÓN AUTOMÁTICA DE N CORREOS (2 HOY, MÁS A FUTURO)
# =========================================================

def obtener_cuentas_configuradas():
    """Detecta automáticamente CORREO_1, CORREO_2, CORREO_3... hasta cuantos agregues en el futuro."""
    cuentas = []
    for idx in range(1, 25):
        usr = leer_secreto(f"CORREO_{idx}_USER", "")
        pwd = leer_secreto(f"CORREO_{idx}_PASS", "")
        if usr and pwd:
            nombre = leer_secreto(f"CORREO_{idx}_NOMBRE", f"Correo {idx}")
            servidor = leer_secreto(f"CORREO_{idx}_IMAP", "imap.gmail.com")
            color = leer_secreto(f"CORREO_{idx}_COLOR", PALETA_CORREOS[(idx - 1) % len(PALETA_CORREOS)])
            cuentas.append({
                "nombre": nombre,
                "servidor": servidor,
                "usuario": usr,
                "clave": pwd,
                "color": color
            })
    return cuentas

def mostrar_logo_empresa(ancho=230):
    logo_b64 = obtener_config_global("logo_empresa_b64", "")
    logo_mime = obtener_config_global("logo_empresa_mime", "image/png")
    if logo_b64:
        st.markdown(
            f'<div style="text-align:center; margin-bottom:10px;"><img src="data:{logo_mime};base64,{logo_b64}" width="{ancho}"></div>',
            unsafe_allow_html=True
        )
    elif os.path.exists("logo.png"):
        c1, c2, c3 = st.columns([1, 2, 1])
        with c2:
            st.image("logo.png", width=ancho)
    else:
        st.markdown("<h1 style='text-align:center; margin-bottom:6px;'>📩 Buscador de Cotizaciones</h1>", unsafe_allow_html=True)

# =========================================================
# 4. PANTALLA DE INICIO DE SESIÓN (SI NO HA ENTRADO)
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
    col_i, col_centro, col_d = st.columns([1.2, 1.6, 1.2])
    with col_centro:
      def mostrar_logo_empresa(ancho=250):
    logo_b64 = obtener_config_global("logo_empresa_b64", "")
    logo_mime = obtener_config_global("logo_empresa_mime", "image/png")

    if not logo_b64:
        for archivo in os.listdir("."):
            nombre_min = archivo.lower()
            if nombre_min.startswith("logo.") and nombre_min.endswith((".jpg", ".jpeg", ".png", ".webp")):
                with open(archivo, "rb") as f:
                    logo_b64 = base64.b64encode(f.read()).decode()
                logo_mime = "image/png" if nombre_min.endswith(".png") else "image/jpeg"
                break

    if logo_b64:
        st.markdown(
            f'<div style="text-align:center; margin-bottom:14px;">'
            f'<img src="data:{logo_mime};base64,{logo_b64}" style="max-width:{ancho}px; width:100%; height:auto; border-radius:10px;">'
            f'</div>',
            unsafe_allow_html=True
        )
    else:
        st.markdown("<h1 style='text-align:center; margin-bottom:6px;'>📩 Buscador de Cotizaciones</h1>", unsafe_allow_html=True)
        st.markdown("<h3 style='text-align:center;'>🔐 Acceso al Sistema</h3>", unsafe_allow_html=True)

        with st.form("form_login"):
            usr_in = st.text_input("Usuario").strip().lower()
            pwd_in = st.text_input("Contraseña", type="password").strip()
            entrar = st.form_submit_button("Ingresar", use_container_width=True)

            if entrar:
                with sqlite3.connect(DB_PATH, timeout=15) as conn:
                    fila = conn.execute(
                        "SELECT username, password_hash, nombre FROM usuarios WHERE username = ?",
                        (usr_in,)
                    ).fetchone()
                if fila and fila[1] == hash_clave(pwd_in):
                    st.session_state["usuario_actual"] = fila[0]
                    registrar_actividad(fila[0], fila[2], "Inició sesión")
                    st.rerun()
                else:
                    st.error("❌ Usuario o contraseña incorrectos.")

        if leer_secreto("ADMIN_USER", None) is None:
            st.info(
                "🧪 **Modo Inicial de Prueba:**\n"
                "- **Tu cuenta Administrador:** usuario `admin` | clave `admin123`\n"
                "- **Cuenta Empleado de prueba:** usuario `vendedor1` | clave `1234`\n"
                "*(Este aviso desaparece automáticamente cuando pongas tu clave real en Secrets)*."
            )
    st.stop()

# =========================================================
# 5. CARGAR PERFIL DEL USUARIO CONECTADO Y SU FONDO PROPIO
# =========================================================

datos_usr = obtener_datos_usuario(st.session_state["usuario_actual"])
if not datos_usr:
    st.session_state["usuario_actual"] = None
    st.rerun()

# Latido automático para saber que sigue en la página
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
    padding: 3px 10px;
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
.panel-blanco {{
    background: rgba(255,255,255,0.97);
    color: #0f172a;
    padding: 20px;
    border-radius: 14px;
    box-shadow: 0 6px 20px rgba(0,0,0,0.18);
}}
</style>
""", unsafe_allow_html=True)

# =========================================================
# 6. FUNCIONES DE PROCESAMIENTO DE CORREO Y LECTOR INTEGRADO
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
        r"(?:(?:USD|US\$|COP|\$)\s*\d[\d.,]*(?:\s*(?:\+\s*IVA|IVA\s*incluido|COP|USD|c/u))?|\d{1,3}(?:[.,]\d{3})+(?:[.,]\d{2})?\s*(?:pesos|COP|USD|\+\s*IVA))",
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
        mail = imaplib.IMAP4_SSL(cuenta_cfg["servidor"])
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
            "cuenta": "Correo Principal",
            "color_cuenta": "#2563eb",
            "correo_destino": "cotizaciones1@tuempresa.com",
            "remitente": "Repuestos Agrícolas del Valle <ventas@agricolasvalle.com>",
            "asunto": "RE: Cotización formal repuestos maquinaria #1084",
            "fecha": "04/12/2026 09:15 AM",
            "timestamp": 1796393700,
            "cuerpo_html": """
                <p>Buen día estimado cliente,</p>
                <p>Enviamos disponibilidad y precios actualizados para entrega inmediata:</p>
                <table>
                    <tr><th>Referencia</th><th>Descripción</th><th>Disponibilidad</th><th>Valor Unitario</th></tr>
                    <tr><td><strong>RE504836</strong></td><td>Filtro de Aceite Original</td><td>Inmediata (12 uds)</td><td><strong>$ 185.000 + IVA</strong></td></tr>
                    <tr><td><strong>AT367840</strong></td><td>Bomba Hidráulica Principal</td><td>Inmediata (2 uds)</td><td><strong>$ 2.450.000 + IVA</strong></td></tr>
                    <tr><td><strong>DZ101880</strong></td><td>Empaque de Culata</td><td>3 días hábiles</td><td><strong>$ 320.000 + IVA</strong></td></tr>
                </table>
                <p>Validez de la oferta: 10 días.<br>Cordialmente,<br><strong>Ventas - Agrícolas del Valle</strong></p>
            """,
            "cuerpo_txt": "",
            "adjuntos": [
                {
                    "nombre": "Cotizacion_1084.txt",
                    "datos": "COTIZACION #1084\nRE504836 - $ 185.000 + IVA\nAT367840 - $ 2.450.000 + IVA".encode("utf-8"),
                    "mime": "text/plain"
                }
            ]
        },
        {
            "cuenta": "Correo Bodega",
            "color_cuenta": "#059669",
            "correo_destino": "compras2@tuempresa.com",
            "remitente": "Importadora Mayorista S.A. <cotizaciones@importadoramayorista.co>",
            "asunto": "Respuesta solicitud precios referencias importadas",
            "fecha": "03/12/2026 04:40 PM",
            "timestamp": 1796334000,
            "cuerpo_html": """
                <p>Cordial saludo,</p>
                <p>Confirmamos precios especiales de distribuidor:</p>
                <ul>
                    <li>Referencia <strong>RE504836</strong> (Homologado Alemán): <strong>$ 142.500 + IVA</strong></li>
                    <li>Referencia <strong>AT367840</strong> (Importación directa): <strong>$ 2.190.000 + IVA</strong></li>
                </ul>
            """,
            "cuerpo_txt": "",
            "adjuntos": []
        },
        {
            "cuenta": "Correo Principal",
            "color_cuenta": "#2563eb",
            "correo_destino": "cotizaciones1@tuempresa.com",
            "remitente": "Suministros del Norte <info@suministrosnorte.com>",
            "asunto": "Cotización filtro solicitada",
            "fecha": "01/12/2026 11:20 AM",
            "timestamp": 1796142000,
            "cuerpo_html": "",
            "cuerpo_txt": "Hola buen día,\nTe confirmo disponibilidad de la referencia RE504836 para entrega hoy mismo en $ 198.000 IVA incluido.\nSaludos.",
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
# 7. BARRA SUPERIOR DE USUARIO, MI FONDO Y BOTÓN DE ADMIN
# =========================================================

es_admin = (datos_usr["rol"] == "admin")

col_usr, col_espacio, col_acciones = st.columns([2, 2, 2.5])

with col_usr:
    c_saludo, c_salir = st.columns([2, 1])
    with c_saludo:
        etiqueta_rol = "👑 Admin" if es_admin else "👤 Usuario"
        st.markdown(
            f"<div style='background:rgba(15,23,42,0.75); color:white; padding:8px 14px; border-radius:10px; font-size:14px;'>"
            f"<strong>{etiqueta_rol}:</strong> {html.escape(datos_usr['nombre'])}</div>",
            unsafe_allow_html=True
        )
    with c_salir:
        if st.button("🚪 Salir", use_container_width=True):
            registrar_actividad(datos_usr["username"], datos_usr["nombre"], "Cerró sesión")
            st.session_state["usuario_actual"] = None
            st.session_state["vista_admin"] = False
            st.session_state["correo_abierto"] = None
            st.rerun()

with col_acciones:
    if es_admin:
        c_fondo_btn, c_admin_btn = st.columns(2)
    else:
        c_fondo_btn = st.container()
        c_admin_btn = None

    with c_fondo_btn:
        with st.popover("🎨 Mi Fondo Favorito", use_container_width=True):
            st.markdown("#### 🖼️ Personalizar mi pantalla")
            st.caption("Este fondo se guarda únicamente en tu usuario.")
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
            nuevo_tipo = st.selectbox("Estilo de fondo:", opciones_f, index=idx_actual)
            nueva_opacidad = st.slider("Contraste de lectura", 0.35, 0.92, float(opacidad_velo))

            nuevo_valor = fondo_valor
            if nuevo_tipo == "Foto Propia":
                subida_f = st.file_uploader("Sube tu imagen (JPG/PNG)", type=["png", "jpg", "jpeg"])
                if subida_f:
                    b64_f = base64.b64encode(subida_f.read()).decode()
                    nuevo_valor = f"data:{subida_f.type};base64,{b64_f}"
            elif nuevo_tipo == "Link Imagen":
                nuevo_valor = st.text_input("Pega el link de la imagen:", value=fondo_valor if fondo_tipo == "Link Imagen" else "")

            if st.button("💾 Guardar mi fondo", use_container_width=True):
                with sqlite3.connect(DB_PATH, timeout=15) as conn:
                    conn.execute(
                        "UPDATE usuarios SET fondo_tipo = ?, fondo_valor = ?, opacidad = ? WHERE username = ?",
                        (nuevo_tipo, nuevo_valor, nueva_opacidad, datos_usr["username"])
                    )
                    conn.commit()
                st.rerun()

    if es_admin and c_admin_btn is not None:
        with c_admin_btn:
            texto_btn_adm = "⬅ Ir al Buscador" if st.session_state["vista_admin"] else "👑 Panel Administrador"
            if st.button(texto_btn_adm, use_container_width=True):
                st.session_state["vista_admin"] = not st.session_state["vista_admin"]
                st.session_state["correo_abierto"] = None
                st.rerun()

# =========================================================
# 8. PANEL EXCLUSIVO DEL ADMINISTRADOR (MONITOREO Y CONTROL)
# =========================================================

cuentas_reales = obtener_cuentas_configuradas()
vip_por_defecto = leer_secreto("CORREOS_VIP", "ventas@agricolasvalle.com\ncotizaciones@importadoramayorista.co")
vip_guardados = obtener_config_global("correos_vip", vip_por_defecto)
lista_vip = [c.strip().lower() for c in vip_guardados.splitlines() if c.strip()]

modo_demo_guardado = obtener_config_global("modo_demo", "auto")
if modo_demo_guardado == "auto":
    modo_demo = (len(cuentas_reales) == 0)
else:
    modo_demo = (modo_demo_guardado == "si")

if es_admin and st.session_state["vista_admin"]:
    st.markdown("## 👑 Panel de Control del Administrador")

    tab_vivo, tab_hist, tab_usrs, tab_cfg = st.tabs([
        "🟢 Quién está en la página",
        "📊 Historial de Búsquedas",
        "👥 Usuarios y Claves",
        "⚙️ Empresa y Correos"
    ])

    with tab_vivo:
        c_tit_v, c_ref_v = st.columns([4, 1])
        with c_tit_v:
            st.markdown("#### Seguimiento de usuarios en tiempo real")
        with c_ref_v:
            if st.button("🔄 Actualizar ahora", use_container_width=True):
                st.rerun()

        ahora_ts = datetime.now(ZONA_COLOMBIA).timestamp()
        with sqlite3.connect(DB_PATH, timeout=15) as conn:
            filas_p = conn.execute(
                "SELECT username, nombre, ultimo_latido, ultima_hora, ultima_accion FROM presencia ORDER BY ultimo_latido DESC"
            ).fetchall()

        tabla_presencia = []
        conectados_ahora = 0
        for u_p, nom_p, latido, hora_str, acc in filas_p:
            minutos = int((ahora_ts - latido) / 60)
            if minutos < 10 and acc != "Cerró sesión":
                estado_txt = "🟢 En línea ahora"
                conectados_ahora += 1
            else:
                estado_txt = f"⚪ Inactivo (hace {minutos} min)" if acc != "Cerró sesión" else "⚪ Sesión cerrada"
            tabla_presencia.append({
                "Estado": estado_txt,
                "Nombre": nom_p,
                "Usuario": u_p,
                "Última Actividad": acc,
                "Hora Exacta": hora_str
            })

        st.metric("Personas activas en este momento", conectados_ahora)
        st.dataframe(tabla_presencia, use_container_width=True, hide_index=True)

    with tab_hist:
        st.markdown("#### Registro completo de búsquedas realizadas")
        with sqlite3.connect(DB_PATH, timeout=15) as conn:
            filas_h = conn.execute(
                "SELECT fecha_hora, nombre, username, referencia, resultados_encontrados FROM historial_busquedas ORDER BY id DESC LIMIT 500"
            ).fetchall()

        usuarios_en_hist = ["Todos"] + sorted(list({f"{r[1]} ({r[2]})" for r in filas_h}))
        filtro_emp = st.selectbox("Filtrar por trabajador:", usuarios_en_hist)

        datos_hist = []
        for fh, nom, usr, ref, cant in filas_h:
            etiqueta_u = f"{nom} ({usr})"
            if filtro_emp == "Todos" or filtro_emp == etiqueta_u:
                datos_hist.append({
                    "Fecha y Hora": fh,
                    "Trabajador": nom,
                    "Usuario": usr,
                    "Referencia Buscada": ref,
                    "Resultados Encontrados": cant
                })

        c_desc, c_borr = st.columns([2, 1])
        with c_desc:
            buffer_csv = io.StringIO()
            escritor = csv.DictWriter(
                buffer_csv,
                fieldnames=["Fecha y Hora", "Trabajador", "Usuario", "Referencia Buscada", "Resultados Encontrados"]
            )
            escritor.writeheader()
            escritor.writerows(datos_hist)
            st.download_button(
                "📥 Descargar Historial para Excel (CSV)",
                data=buffer_csv.getvalue().encode("utf-8-sig"),
                file_name="historial_busquedas.csv",
                mime="text/csv",
                use_container_width=True
            )
        with c_borr:
            if st.button("🗑️ Limpiar historial", use_container_width=True):
                with sqlite3.connect(DB_PATH, timeout=15) as conn:
                    conn.execute("DELETE FROM historial_busquedas")
                    conn.commit()
                st.rerun()

        if datos_hist:
            st.dataframe(datos_hist, use_container_width=True, hide_index=True)
        else:
            st.info("Aún no se han registrado búsquedas.")

    with tab_usrs:
        c_crear, c_lista = st.columns([1.2, 1.8])
        with c_crear:
            st.markdown("#### ➕ Crear o actualizar usuario")
            with st.form("crear_usuario_form"):
                n_nombre = st.text_input("Nombre de la persona (ej: Carlos Pérez)").strip()
                n_user = st.text_input("Usuario para iniciar sesión (ej: carlos)").strip().lower()
                n_pass = st.text_input("Contraseña asignada").strip()
                n_rol = st.selectbox("Permisos:", ["empleado", "admin"])
                guardar_u = st.form_submit_button("Guardar Usuario", use_container_width=True)

                if guardar_u:
                    if n_nombre and n_user and n_pass:
                        with sqlite3.connect(DB_PATH, timeout=15) as conn:
                            conn.execute("""
                                INSERT INTO usuarios (username, password_hash, nombre, rol)
                                VALUES (?, ?, ?, ?)
                                ON CONFLICT(username) DO UPDATE SET
                                    password_hash = excluded.password_hash,
                                    nombre = excluded.nombre,
                                    rol = excluded.rol
                            """, (n_user, hash_clave(n_pass), n_nombre, n_rol))
                            conn.commit()
                        st.success(f"✅ Usuario '{n_user}' guardado correctamente.")
                        st.rerun()
                    else:
                        st.warning("Completa nombre, usuario y contraseña.")

        with c_lista:
            st.markdown("#### 👥 Usuarios registrados")
            with sqlite3.connect(DB_PATH, timeout=15) as conn:
                lista_u = conn.execute("SELECT username, nombre, rol, fondo_tipo FROM usuarios ORDER BY rol, username").fetchall()

            for u_id, u_nom, u_rol, u_fondo in lista_u:
                ca, cb = st.columns([4, 1])
                with ca:
                    insig = "👑 Admin" if u_rol == "admin" else "👤 Empleado"
                    st.markdown(
                        f"<div style='background:white; color:#0f172a; padding:10px 14px; border-radius:8px; margin-bottom:6px;'>"
                        f"<strong>{html.escape(u_nom)}</strong> (<code>{html.escape(u_id)}</code>) — {insig} | 🎨 Fondo: {html.escape(u_fondo)}</div>",
                        unsafe_allow_html=True
                    )
                with cb:
                    if u_id != datos_usr["username"]:
                        if st.button("Eliminar", key=f"del_{u_id}", use_container_width=True):
                            with sqlite3.connect(DB_PATH, timeout=15) as conn:
                                conn.execute("DELETE FROM usuarios WHERE username = ?", (u_id,))
                                conn.commit()
                            st.rerun()

    with tab_cfg:
        col_logo_adm, col_vip_adm = st.columns(2)
        with col_logo_adm:
            st.markdown("#### 🏢 Logo Oficial del Buscador")
            st.caption("El logo que subas aquí lo verán todos tus empleados y en la pantalla de inicio.")
            archivo_logo_global = st.file_uploader("Subir nuevo logo (PNG o JPG)", type=["png", "jpg", "jpeg"])
            if archivo_logo_global and st.button("💾 Aplicar Logo Oficial", use_container_width=True):
                b64_l = base64.b64encode(archivo_logo_global.read()).decode()
                guardar_config_global("logo_empresa_b64", b64_l)
                guardar_config_global("logo_empresa_mime", archivo_logo_global.type)
                st.success("✅ Logo actualizado para toda la empresa.")
                st.rerun()

            st.divider()
            st.markdown(f"#### 📧 Correos Conectados ({len(cuentas_reales)} detectados)")
            if cuentas_reales:
                for idx_c, c_info in enumerate(cuentas_reales, start=1):
                    st.markdown(
                        f"<span class='badge-cuenta' style='background:{c_info['color']};'>"
                        f"Correo {idx_c}: {html.escape(c_info['nombre'])} ({html.escape(c_info['usuario'])})</span>",
                        unsafe_allow_html=True
                    )
            else:
                st.info("Aún no has agregado correos en Secrets (usando datos de ejemplo). Puedes poner 2 hoy y agregar CORREO_3, CORREO_4... cuando quieras.")

        with col_vip_adm:
            st.markdown("#### ⭐ Proveedores Frecuentes (Resaltados para todos)")
            nuevo_vip_txt = st.text_area("Escribe un correo por línea:", value=vip_guardados, height=120)
            activar_demo_manual = st.toggle("🧪 Activar Modo Prueba (Datos de ejemplo)", value=modo_demo)
            if st.button("💾 Guardar Ajustes Globales", use_container_width=True):
                guardar_config_global("correos_vip", nuevo_vip_txt)
                guardar_config_global("modo_demo", "si" if activar_demo_manual else "no")
                st.success("✅ Ajustes guardados.")
                st.rerun()

    st.stop()

# =========================================================
# 9. CABECERA PRINCIPAL Y BARRA BUSCADORA
# =========================================================

col_izq, col_centro, col_der = st.columns([1, 2.2, 1])
with col_centro:
    mostrar_logo_empresa(230)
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
        st.caption("🧪 Modo Prueba activo — Prueba buscando: **RE504836** o **AT367840**")

# =========================================================
# 10. BÚSQUEDA SIMULTÁNEA EN TODOS LOS CORREOS CONFIGURADOS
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
            st.error("No hay correos configurados en Secrets todavía.")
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

        # Guardar registro para el Administrador
        registrar_busqueda_db(datos_usr["username"], datos_usr["nombre"], ref_limpia.upper(), len(encontrados))
        registrar_actividad(datos_usr["username"], datos_usr["nombre"], f"Buscó: {ref_limpia.upper()} ({len(encontrados)} res.)")

# =========================================================
# 11. LECTOR DE CORREO INTEGRADO (SIN SALIR DE LA PÁGINA)
# =========================================================

correo_actual = st.session_state["correo_abierto"]
ref_actual = st.session_state["ultima_ref"]

if correo_actual is not None:
    col_volver, col_resumen_precio = st.columns([1, 4])
    with col_volver:
        if st.button("⬅ Volver a los resultados", use_container_width=True):
            st.session_state["correo_abierto"] = None
            st.rerun()
    with col_resumen_precio:
        st.success(f"🔎 **Referencia:** `{ref_actual.upper()}`   |   💰 **Precio detectado:** **{correo_actual['precio']}**")

    nombre_rem, email_rem = parseaddr(correo_actual["remitente"])
    nombre_mostrar = nombre_rem if nombre_rem else email_rem
    inicial = (nombre_mostrar or "C")[0].upper()
    etiqueta_vip_html = '<span class="badge-vip">⭐ PROVEEDOR FRECUENTE</span>' if correo_actual.get("es_vip") else ""

    cabecera_html = (
        f'<div class="cabecera-lector">'
        f'<div style="margin-bottom:12px;">'
        f'<span class="badge-cuenta" style="background:{correo_actual["color_cuenta"]};">📥 Recibido en {html.escape(correo_actual["cuenta"])} ({html.escape(correo_actual["correo_destino"])})</span>'
        f'{etiqueta_vip_html}'
        f'</div>'
        f'<div style="font-size:22px; font-weight:800; margin-bottom:16px; color:#0f172a;">{html.escape(correo_actual["asunto"])}</div>'
        f'<div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap;">'
        f'<div style="display:flex; align-items:center;">'
        f'<div class="avatar-remitente">{html.escape(inicial)}</div>'
        f'<div>'
        f'<div style="font-weight:700; font-size:15px;">{html.escape(nombre_mostrar)} <span style="font-weight:400; color:#64748b;">&lt;{html.escape(email_rem)}&gt;</span></div>'
        f'<div style="font-size:13px; color:#64748b;">Para: {html.escape(correo_actual["correo_destino"])}</div>'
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
# 12. LISTA DE RESULTADOS CON RESALTADO VIP Y HOVER RÁPIDO
# =========================================================

elif ref_actual:
    resultados = st.session_state["resultados"]

    c_titulo, c_filtro = st.columns([3, 2])
    with c_titulo:
        st.markdown(f"### Cotizaciones para `{ref_actual.upper()}` ({len(resultados)})")
    with c_filtro:
        cuentas_disponibles = sorted(list({r["cuenta"] for r in resultados}))
        opciones_filtro = ["Todos", "⭐ Solo Frecuentes"] + cuentas_disponibles
        filtro = st.selectbox("Filtrar bandeja:", opciones_filtro, label_visibility="collapsed")

    lista_filtrada = resultados
    if filtro == "⭐ Solo Frecuentes":
        lista_filtrada = [r for r in resultados if r["es_vip"]]
    elif filtro != "Todos":
        lista_filtrada = [r for r in resultados if r["cuenta"] == filtro]

    if not lista_filtrada:
        st.warning("No se encontraron cotizaciones con ese criterio en los correos conectados.")

    for idx, item in enumerate(lista_filtrada):
        clase_vip = "fila-vip" if item["es_vip"] else ""
        insignia_vip = '<span class="badge-vip">⭐ PROVEEDOR FRECUENTE</span>' if item["es_vip"] else ""
        icono_adjunto = " 📎" if item["adjuntos"] else ""

        rem_seguro = html.escape(item["remitente"])
        asu_seguro = html.escape(item["asunto"]) + icono_adjunto
        fec_segura = html.escape(item["fecha"])
        cue_segura = html.escape(f"{item['cuenta']} ({item['correo_destino']})")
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
