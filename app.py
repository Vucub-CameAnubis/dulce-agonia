import csv
import io
import os
import sqlite3
from datetime import datetime
from functools import wraps
from flask import (
    Flask,
    Response,
    render_template,
    request,
    jsonify,
    session,
    redirect,
    url_for,
    flash,
)
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "dulce-agonia-clave-secreta-2026")
DB_PATH = os.environ.get("DB_PATH", "dulce_agonia.db")


def get_db():
    dirname = os.path.dirname(DB_PATH)
    if dirname:
        os.makedirs(dirname, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


@app.context_processor
def inject_global_data():
    notificaciones = []
    solicitudes_count = 0

    if "user_id" in session:
        try:
            conn = get_db()

            # 1. Alertas de insumos críticos
            insumos_bajos = conn.execute(
                "SELECT nombre, stock_actual, unidad_medida FROM insumos WHERE stock_actual <= stock_minimo"
            ).fetchall()
            for ins in insumos_bajos:
                notificaciones.append({
                    "tipo": "alerta",
                    "icono": "⚠️",
                    "titulo": f"Insumo bajo: {ins['nombre']}",
                    "detalle": f"Quedan solo {ins['stock_actual']} {ins['unidad_medida']}.",
                })

            # 2. Solicitudes de horas extra pendientes
            pendientes = conn.execute(
                "SELECT COUNT(*) FROM solicitudes_horas_extra WHERE estado = 'Pendiente'"
            ).fetchone()[0]
            solicitudes_count = pendientes
            if pendientes > 0:
                notificaciones.append({
                    "tipo": "info",
                    "icono": "🕒",
                    "titulo": f"{pendientes} solicitud(es) de horas extra",
                    "detalle": "Pendientes de revisión en Nómina.",
                })

            # 3. Última venta registrada
            ultima_venta = conn.execute(
                "SELECT id, total, strftime('%H:%M', datetime(creado_en, 'localtime')) AS hora FROM ventas ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if ultima_venta:
                notificaciones.append({
                    "tipo": "exito",
                    "icono": "🛒",
                    "titulo": f"Venta #{ultima_venta['id']:04d} cobrada",
                    "detalle": f"Cobro de ${ultima_venta['total']:.2f} a las {ultima_venta['hora']}.",
                })

            conn.close()
        except Exception:
            pass

    return {
        "solicitudes_pendientes_count": solicitudes_count,
        "notificaciones_lista": notificaciones,
        "notificaciones_count": len(notificaciones),
    }


def check_has_role(user_role, allowed_roles):
    if not user_role:
        return False
    u = user_role.strip().lower()
    allowed = [r.strip().lower() for r in allowed_roles]

    # Propietario / Admin tiene acceso administrativo general
    if u in ("propietario", "admin"):
        return True

    # Coincidencia directa
    if u in allowed:
        return True

    # Mapeo de equivalencias para roles oficiales y legados
    equivalencias = {
        "gerente de producción": ["gerente de producción", "gerente de produccion", "panadero", "produccion"],
        "encargado de sucursal": ["encargado de sucursal", "encargado", "cajero"],
        "cajero": ["cajero", "encargado de sucursal"],
        "administración/rh": ["administración/rh", "administracion/rh", "rh", "admin"],
        "panadero": ["panadero", "gerente de producción", "gerente de produccion"],
        "admin": ["admin", "propietario"],
    }

    for r in allowed:
        if u in equivalencias.get(r, []):
            return True
        if r in equivalencias.get(u, []):
            return True

    return False


def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if "user_id" not in session:
            return redirect(url_for("login", next=request.path))
        return f(*args, **kwargs)

    return decorated_function


def role_required(*roles):
    def decorator(f):
        @wraps(f)
        def decorated_function(*args, **kwargs):
            if "user_id" not in session:
                return redirect(url_for("login", next=request.path))
            user_rol = session.get("rol") or session.get("user_role")
            if not check_has_role(user_rol, roles):
                flash(f"Tu rol ('{user_rol}') no tiene autorización para acceder a este módulo.", "warning")
                rol_low = (user_rol or "").lower()
                if "producci" in rol_low or "panader" in rol_low:
                    return redirect(url_for("produccion"))
                elif "cajer" in rol_low:
                    return redirect(url_for("ventas_pos"))
                return redirect(url_for("resumen"))
            return f(*args, **kwargs)

        return decorated_function

    return decorator


def init_db():
    conn = get_db()
    sql_path = os.path.join(os.path.dirname(__file__), "database.sql")
    with open(sql_path, "r", encoding="utf-8") as f:
        conn.executescript(f.read())

    cur = conn.cursor()

    # --- MIGRACIONES Y ACTUALIZACIÓN A ESQUEMA OFICIAL ---
    # 1. Asegurar columnas faltantes en tablas existentes
    cols_ventas = [c[1] for c in cur.execute("PRAGMA table_info(ventas)").fetchall()]
    if "empleado_id" not in cols_ventas:
        cur.execute("ALTER TABLE ventas ADD COLUMN empleado_id INTEGER REFERENCES empleados(id)")

    cols_usuarios = [c[1] for c in cur.execute("PRAGMA table_info(usuarios)").fetchall()]
    if "empleado_id" not in cols_usuarios:
        cur.execute("ALTER TABLE usuarios ADD COLUMN empleado_id INTEGER REFERENCES empleados(id)")

    cols_asistencias = [c[1] for c in cur.execute("PRAGMA table_info(asistencias)").fetchall()]
    if "hora_salida" not in cols_asistencias:
        cur.execute("ALTER TABLE asistencias ADD COLUMN hora_salida TEXT")
    if "horas_extra" not in cols_asistencias:
        cur.execute("ALTER TABLE asistencias ADD COLUMN horas_extra REAL DEFAULT 0.0")

    cols_sucursales = [c[1] for c in cur.execute("PRAGMA table_info(sucursales)").fetchall()]
    if "latitud" not in cols_sucursales:
        cur.execute("ALTER TABLE sucursales ADD COLUMN latitud REAL")
    if "longitud" not in cols_sucursales:
        cur.execute("ALTER TABLE sucursales ADD COLUMN longitud REAL")

    # 2. Vistas oficiales para consultas según Diccionario y DER
    cur.execute(
        """
        CREATE VIEW IF NOT EXISTS ASISTENCIA AS
        SELECT id AS id_asistencia, empleado_id AS id_empleado, fecha, hora_entrada, hora_salida, estado, horas_extra
        FROM asistencias
        """
    )
    cur.execute(
        """
        CREATE VIEW IF NOT EXISTS VENTA AS
        SELECT id AS id_venta, sucursal_id AS id_sucursal, empleado_id AS id_empleado, total, piezas_totales, metodo_pago, creado_en AS fecha_hora
        FROM ventas
        """
    )
    cur.execute(
        """
        CREATE VIEW IF NOT EXISTS SOLICITUD_COMPRA AS
        SELECT id AS id_solicitud, insumo_id AS id_insumo, sucursal_id AS id_sucursal,
               empleado_id AS id_empleado, cantidad_solicitada, estado, creado_en AS fecha
        FROM solicitudes_compra
        """
    )

    # 3. NOMBRES OFICIALES DE LAS 4 SUCURSALES (DOCUMENTO CASO 3_MIMIKYU)
    # "Sucursal Centro-Oriente, Las Palmas, San Miguel y Villa Verde. Una quinta en una plaza comercial a 15 km"
    cur.execute("UPDATE sucursales SET nombre = 'Centro-Oriente', direccion = 'Av. Principal #124, Zona Centro-Oriente' WHERE nombre IN ('Centro', 'Sucursal Centro') OR id = 1")
    cur.execute("UPDATE sucursales SET nombre = 'Las Palmas', direccion = 'Calzada Oriente #1250, Col. Las Palmas' WHERE nombre IN ('Las Flores', 'Sucursal Las Flores') OR id = 2")
    cur.execute("UPDATE sucursales SET nombre = 'San Miguel', direccion = 'Blvd. Oriente #207, San Miguel' WHERE nombre IN ('San Miguel', 'Sucursal San Miguel') OR id = 3")
    cur.execute("UPDATE sucursales SET nombre = 'Villa Verde', direccion = 'Paseo del Lago #61, Villa Verde' WHERE nombre IN ('La Alameda', 'Sucursal La Alameda') OR id = 4")
    cur.execute("UPDATE sucursales SET nombre = 'Plaza Comercial (Proyectada)', direccion = 'Plaza Comercial Oriente km 15' WHERE nombre IN ('Sucursal Santa Fe') OR id = 5")

    # Sincronizar áreas de empleados a los nombres oficiales
    cur.execute("UPDATE empleados SET area = 'Centro-Oriente' WHERE area IN ('Centro', 'Sucursal Centro')")
    cur.execute("UPDATE empleados SET area = 'Las Palmas' WHERE area IN ('Las Flores', 'Sucursal Las Flores')")
    cur.execute("UPDATE empleados SET area = 'Villa Verde' WHERE area IN ('La Alameda', 'Sucursal La Alameda')")

    # Si la tabla sucursales está vacía, sembrar con los 4 nombres oficiales y su proyección
    if cur.execute("SELECT COUNT(*) FROM sucursales").fetchone()[0] == 0:
        cur.executemany(
            "INSERT INTO sucursales (nombre, direccion, piezas_semana, ventas_semana, crecimiento, meta_porcentaje, latitud, longitud) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                ("Centro-Oriente", "Av. Principal #124, Zona Centro-Oriente", 3820, 28460, 14.2, 94, 19.4326, -99.1332),
                ("Las Palmas", "Calzada Oriente #1250, Col. Las Palmas", 3510, 26180, 11.8, 87, 19.4204, -99.1018),
                ("San Miguel", "Blvd. Oriente #207, San Miguel", 3190, 23720, 9.4, 79, 19.3892, -99.1105),
                ("Villa Verde", "Paseo del Lago #61, Villa Verde", 2950, 21940, 7.1, 73, 19.4615, -99.1062),
                ("Plaza Comercial (Proyectada)", "Plaza Comercial Oriente km 15", 3200, 27500, 5.0, 85, 19.3847, -99.0825),
            ],
        )

    # Asegurar coordenadas por defecto en sucursales existentes sin geolocalización
    coordenadas_default = {
        1: (19.4326, -99.1332),
        2: (19.4204, -99.1018),
        3: (19.3892, -99.1105),
        4: (19.4615, -99.1062),
        5: (19.3847, -99.0825),
    }
    for suc_id, (lat, lng) in coordenadas_default.items():
        cur.execute(
            "UPDATE sucursales SET latitud = ?, longitud = ? WHERE id = ? AND (latitud IS NULL OR longitud IS NULL)",
            (lat, lng, suc_id),
        )

    # 4. Semilla de Productos oficiales
    if cur.execute("SELECT COUNT(*) FROM productos").fetchone()[0] == 0:
        cur.executemany(
            "INSERT INTO productos (nombre, categoria, precio, stock) VALUES (?, ?, ?, ?)",
            [
                ("Cuerno relleno de higo", "Pan dulce", 28.00, 45),
                ("Cuerno de chocolate", "Pan dulce", 26.00, 38),
                ("Concha tradicional", "Pan dulce", 16.00, 80),
                ("Bolillo artesanal", "Pan blanco", 6.50, 120),
                ("Telera rústica", "Pan blanco", 7.00, 95),
                ("Rebanada pastel tres leches", "Repostería", 48.00, 24),
                ("Rol de canela glaseado", "Pan dulce", 24.00, 30),
                ("Baguette masa madre", "Pan blanco", 32.00, 20),
            ],
        )

    # 5. Semilla de Insumos (Higo con stock mínimo para alerta al 33%)
    if cur.execute("SELECT COUNT(*) FROM insumos").fetchone()[0] == 0:
        cur.executemany(
            "INSERT INTO insumos (nombre, unidad_medida, stock_actual, stock_minimo, stock_maximo, costo_unitario) VALUES (?, ?, ?, ?, ?, ?)",
            [
                ("Harina de trigo", "kg", 148.0, 30.0, 200.0, 14.50),
                ("Mantequilla", "kg", 42.0, 15.0, 65.0, 95.00),
                ("Chocolate", "kg", 18.0, 10.0, 35.0, 140.00),
                ("Higo", "kg", 8.0, 5.0, 24.0, 110.00), # 8.0 / 24.0 = 33.3% crítico
                ("Levadura", "kg", 11.0, 4.0, 14.0, 45.00),
                ("Azúcar estándar", "kg", 65.0, 20.0, 100.0, 22.00),
                ("Huevo", "kg", 35.0, 15.0, 50.0, 38.00),
                ("Leche entera", "litros", 40.0, 15.0, 60.0, 24.00),
            ],
        )

    # 6. Semilla de Empleados con sucursales oficiales
    if cur.execute("SELECT COUNT(*) FROM empleados").fetchone()[0] == 0:
        cur.executemany(
            "INSERT INTO empleados (nombre, puesto, area, sucursal_id, salario_quincenal, tarifa_hora_extra, estado) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                ("Lucía Torres", "Encargada", "Centro-Oriente", 1, 7800.0, 130.0, "Activo"),
                ("Mario Reyes", "Cajero / Vendedor", "Las Palmas", 2, 5600.0, 110.0, "Activo"),
                ("Elena Cruz", "Panadera", "Producción", None, 8400.0, 130.0, "Activo"),
                ("Jorge Lara", "Repostero", "Producción", None, 8200.0, 130.0, "Activo"),
                ("Rosa Méndez", "Cajera", "San Miguel", 3, 5800.0, 110.0, "Activo"),
                ("Javier Soto", "Chofer / Repartidor", "Distribución", None, 6200.0, 120.0, "Activo"),
                ("Marta León", "Vendedora", "Las Palmas", 2, 5600.0, 110.0, "Activo"),
                ("Raúl Díaz", "Hornero", "Producción", None, 7900.0, 130.0, "Activo"),
                ("Pedro Morales", "Despachador", "Villa Verde", 4, 5500.0, 110.0, "Activo"),
                ("Carlos Gómez", "Cajero", "Centro-Oriente", 1, 5600.0, 110.0, "Activo"),
            ],
        )

    # 7. Semilla de Usuarios con los roles oficiales del documento
    # - Propietario / Dueña
    # - Gerente de producción
    # - Encargado de sucursal
    # - Cajero
    # - Administración/RH
    cuentas_oficiales = [
        ("Ana Martínez", "ana@dulceagonia.mx", generate_password_hash("Admin123!"), "Propietario", 1, None),
        ("Elena Cruz", "elena@dulceagonia.mx", generate_password_hash("Pan123!"), "Gerente de producción", None, 3),
        ("Lucía Torres", "lucia@dulceagonia.mx", generate_password_hash("Caja123!"), "Encargado de sucursal", 1, 1),
        ("Carlos Gómez", "carlos@dulceagonia.mx", generate_password_hash("Caja123!"), "Cajero", 1, 10),
        ("Administración y RH", "rh@dulceagonia.mx", generate_password_hash("Rh123!"), "Administración/RH", None, None),
    ]

    for nombre, email, pwhash, rol, sucursal_id, emp_id in cuentas_oficiales:
        existe = cur.execute("SELECT id FROM usuarios WHERE LOWER(email) = ?", (email.lower(),)).fetchone()
        if existe:
            cur.execute(
                "UPDATE usuarios SET nombre = ?, password_hash = ?, rol = ?, sucursal_id = ?, empleado_id = ? WHERE id = ?",
                (nombre, pwhash, rol, sucursal_id, emp_id, existe["id"]),
            )
        else:
            cur.execute(
                "INSERT INTO usuarios (nombre, email, password_hash, rol, sucursal_id, empleado_id) VALUES (?, ?, ?, ?, ?, ?)",
                (nombre, email, pwhash, rol, sucursal_id, emp_id),
            )

    # 8. Asignar empleado_id a ventas existentes que tengan NULL
    cur.execute("UPDATE ventas SET empleado_id = 1 WHERE empleado_id IS NULL")

    # 9. Semilla de Recetas oficiales si está vacía
    if cur.execute("SELECT COUNT(*) FROM recetas").fetchone()[0] == 0:
        cur.executemany(
            "INSERT INTO recetas (id, producto_id, nombre, categoria, rendimiento_piezas, costo_lote, estado) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (1, 1, "Cuerno relleno de higo", "Producto estrella", 24, 79.50, "Activa"),
                (2, 2, "Cuerno de chocolate", "Producto estrella", 24, 84.10, "Activa"),
                (3, 3, "Concha tradicional", "Pan dulce", 30, 42.50, "Activa"),
                (4, 4, "Bolillo artesanal", "Pan blanco", 40, 26.80, "Activa"),
                (5, 6, "Rebanada pastel tres leches", "Repostería", 12, 142.00, "Activa"),
            ],
        )
        cur.executemany(
            "INSERT INTO receta_ingredientes (receta_id, insumo_id, cantidad) VALUES (?, ?, ?)",
            [
                # Cuerno relleno de higo (estrella)
                (1, 1, 1.6),   # Harina
                (1, 2, 0.45),  # Mantequilla
                (1, 4, 0.35),  # Higo
                (1, 5, 0.05),  # Levadura
                (1, 6, 0.15),  # Azúcar
                # Cuerno de chocolate (estrella)
                (2, 1, 1.5),   # Harina
                (2, 2, 0.40),  # Mantequilla
                (2, 3, 0.35),  # Chocolate
                (2, 5, 0.05),  # Levadura
                # Concha tradicional
                (3, 1, 1.8),   # Harina
                (3, 2, 0.30),  # Mantequilla
                (3, 6, 0.40),  # Azúcar
                (3, 5, 0.06),  # Levadura
                # Bolillo artesanal
                (4, 1, 2.2),   # Harina
                (4, 5, 0.08),  # Levadura
                # Rebanada pastel tres leches
                (5, 1, 0.8),   # Harina
                (5, 6, 0.6),   # Azúcar
                (5, 7, 0.8),   # Huevo
                (5, 8, 1.2),   # Leche
            ],
        )

    # 10. Semilla de Órdenes de producción iniciales si está vacía
    if cur.execute("SELECT COUNT(*) FROM ordenes_produccion").fetchone()[0] == 0:
        cur.executemany(
            "INSERT INTO ordenes_produccion (receta_id, lotes, piezas_producidas, costo_total) VALUES (?, ?, ?, ?)",
            [
                (1, 1, 24, 79.50),
                (2, 1, 24, 84.10),
                (3, 2, 60, 85.00),
            ],
        )

    # 11. Semilla de Ventas iniciales con empleado_id si está vacía
    if cur.execute("SELECT COUNT(*) FROM ventas").fetchone()[0] == 0:
        cur.executemany(
            "INSERT INTO ventas (id, sucursal_id, empleado_id, metodo_pago, total, piezas_totales, creado_en) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (1, 1, 10, "Efectivo", 184.00, 8, "2026-11-28 09:15:00"),
                (2, 1, 10, "Tarjeta", 312.00, 12, "2026-11-28 10:30:00"),
                (3, 2, 2, "Efectivo", 96.00, 5, "2026-11-28 11:20:00"),
                (4, 1, 10, "Transferencia", 144.50, 6, "2026-11-28 12:10:00"),
                (5, 3, 5, "Efectivo", 128.00, 6, "2026-11-29 09:40:00"),
                (6, 4, 9, "Efectivo", 85.00, 4, "2026-11-29 10:15:00"),
                (7, 1, 10, "Efectivo", 56.00, 2, "2026-11-29 11:05:00"),
            ],
        )
        cur.executemany(
            "INSERT INTO detalle_ventas (venta_id, producto_id, cantidad, precio_unitario) VALUES (?, ?, ?, ?)",
            [
                (1, 1, 2, 28.00),
                (1, 3, 8, 16.00),
                (2, 2, 6, 26.00),
                (2, 1, 4, 28.00),
                (2, 4, 7, 6.50),
                (3, 3, 6, 16.00),
                (4, 1, 3, 28.00),
                (4, 4, 9, 6.50),
                (5, 2, 4, 26.00),
                (5, 4, 4, 6.50),
                (6, 1, 2, 28.00),
                (6, 5, 4, 7.00),
                (7, 1, 2, 28.00),
            ],
        )

    # 12. Semilla de Cortes de caja si está vacía
    if cur.execute("SELECT COUNT(*) FROM cortes_caja").fetchone()[0] == 0:
        cur.executemany(
            "INSERT INTO cortes_caja (sucursal_id, fondo_inicial, efectivo_esperado, efectivo_contado, diferencia) VALUES (?, ?, ?, ?, ?)",
            [
                (1, 1500.00, 1740.00, 1740.00, 0.00),
                (2, 1500.00, 1596.00, 1596.00, 0.00),
            ],
        )

    # 13. Semilla de asistencias si está vacía
    if cur.execute("SELECT COUNT(*) FROM asistencias").fetchone()[0] == 0:
        cur.executemany(
            "INSERT INTO asistencias (empleado_id, hora_entrada, estado) VALUES (?, ?, ?)",
            [
                (1, "08:01", "Presente"),
                (2, "08:12", "Retardo"),
                (3, "05:58", "Presente"),
                (4, "—", "Ausente"),
                (5, "07:55", "Presente"),
                (6, "07:30", "Presente"),
                (7, "08:00", "Presente"),
                (8, "06:05", "Presente"),
                (9, "07:45", "Presente"),
                (10, "08:00", "Presente"),
            ],
        )

    # 14. Semilla de solicitudes de horas extra si está vacía
    if cur.execute("SELECT COUNT(*) FROM solicitudes_horas_extra").fetchone()[0] == 0:
        cur.executemany(
            "INSERT INTO solicitudes_horas_extra (empleado_id, horas, monto, motivo, estado) VALUES (?, ?, ?, ?, ?)",
            [
                (3, 4.0, 520.0, "Horneado especial de roscas y piezas gourmet", "Pendiente"),
                (6, 3.5, 420.0, "Ruta adicional a sucursal Las Palmas", "Pendiente"),
                (7, 3.0, 360.0, "Cierre de inventario y mostrador en fin de semana", "Pendiente"),
                (8, 2.0, 260.0, "Mantenimiento preventivo y limpieza de hornos", "Pendiente"),
            ],
        )

    conn.commit()
    conn.close()


def get_sucursales_list(conn):
    rows = conn.execute("SELECT * FROM sucursales").fetchall()
    return [
        {
            "id": r["id"],
            "nombre": r["nombre"],
            "direccion": r["direccion"],
            "piezas": r["piezas_semana"],
            "ventas": int(r["ventas_semana"]),
            "crecimiento": r["crecimiento"],
            "meta": r["meta_porcentaje"],
            "latitud": r["latitud"],
            "longitud": r["longitud"],
        }
        for r in rows
    ]


@app.route("/")
def index():
    if "user_id" in session:
        rol = session.get("user_role")
        if rol == "panadero":
            return redirect(url_for("produccion"))
        elif rol == "cajero":
            return redirect(url_for("ventas_pos"))
        return redirect(url_for("resumen"))
    return redirect(url_for("login"))


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        if "user_id" in session:
            return redirect(url_for("index"))
        return render_template("login.html")

    email = request.form.get("email", "").strip().lower()
    password = request.form.get("password", "")

    conn = get_db()
    user = conn.execute(
        "SELECT * FROM usuarios WHERE LOWER(email) = ?", (email,)
    ).fetchone()
    conn.close()

    if not user or not check_password_hash(user["password_hash"], password):
        return (
            render_template(
                "login.html",
                error="Correo electrónico o contraseña incorrectos.",
                email=email,
            ),
            401,
        )

    # Iniciar sesión con datos y rol oficial
    session["user_id"] = user["id"]
    session["user_name"] = user["nombre"]
    session["user_email"] = user["email"]
    session["rol"] = user["rol"]              # Variable oficial solicitada
    session["user_role"] = user["rol"]         # Compatibilidad
    session["sucursal_id"] = user["sucursal_id"] or 1
    session["empleado_id"] = user["empleado_id"] if ("empleado_id" in user.keys() and user["empleado_id"]) else None

    partes = user["nombre"].split()
    initials = (partes[0][0] + (partes[1][0] if len(partes) > 1 else "")).upper()
    session["user_initials"] = initials

    role_labels = {
        "Propietario": "Propietario / Director General",
        "Gerente de producción": "Gerente de Producción",
        "Encargado de sucursal": "Encargado(a) de Sucursal",
        "Cajero": "Cajero(a) Mostrador",
        "Administración/RH": "Administración y RH",
        "admin": "Propietario / Director General",
        "panadero": "Gerente de Producción",
        "cajero": "Cajero(a) Mostrador",
    }
    session["user_role_label"] = role_labels.get(user["rol"], user["rol"])

    next_url = request.args.get("next")
    if next_url and next_url.startswith("/"):
        return redirect(next_url)

    rol = user["rol"]
    if rol in ("Gerente de producción", "panadero"):
        return redirect(url_for("produccion"))
    elif rol in ("Cajero", "cajero"):
        return redirect(url_for("ventas_pos"))

    return redirect(url_for("resumen"))


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/resumen")
@login_required
@role_required("Propietario", "Gerente de producción", "Encargado de sucursal", "Administración/RH", "admin")
def resumen():
    conn = get_db()
    sucursales = get_sucursales_list(conn)
    extra = conn.execute("SELECT COALESCE(SUM(total), 0) FROM ventas").fetchone()[0]
    conn.close()
    return render_template(
        "resumen.html",
        kpis={"ventas_totales": 100300 + extra},
        sucursales=sucursales,
    )


@app.route("/ventas")
@login_required
@role_required("Propietario", "Encargado de sucursal", "Cajero", "admin", "cajero")
def ventas_pos():
    sucursal_id = request.args.get("sucursal_id", 1, type=int)
    conn = get_db()

    # Catálogo de sucursales oficiales
    sucursales = conn.execute("SELECT id, nombre FROM sucursales ORDER BY id").fetchall()

    # Empleados activos para selector de cajero en POS
    cajeros = conn.execute(
        "SELECT id, nombre, puesto, area FROM empleados WHERE estado = 'Activo' ORDER BY nombre"
    ).fetchall()

    # Productos disponibles
    productos = conn.execute("SELECT * FROM productos ORDER BY categoria, nombre").fetchall()

    # Consultar último corte de caja de esta sucursal para delimitar el turno
    ultimo_corte = conn.execute(
        "SELECT creado_en, fondo_inicial FROM cortes_caja WHERE sucursal_id = ? ORDER BY id DESC LIMIT 1",
        (sucursal_id,),
    ).fetchone()

    if ultimo_corte:
        condicion_turno = "v.sucursal_id = ? AND v.creado_en > ?"
        params_turno = (sucursal_id, ultimo_corte["creado_en"])
        fondo_caja = float(ultimo_corte["fondo_inicial"])
    else:
        condicion_turno = "v.sucursal_id = ? AND date(v.creado_en, 'localtime') = date('now', 'localtime')"
        params_turno = (sucursal_id,)
        fondo_caja = 1500.00

    ventas_rows = conn.execute(
        """
        SELECT v.id, strftime('%H:%M', datetime(v.creado_en, 'localtime')) AS hora, s.nombre AS sucursal,
               v.metodo_pago, v.piezas_totales AS piezas, v.total,
               COALESCE(e.nombre, 'Cajero general') AS cajero
        FROM ventas v
        JOIN sucursales s ON s.id = v.sucursal_id
        LEFT JOIN empleados e ON e.id = v.empleado_id
        WHERE v.sucursal_id = ?
        ORDER BY v.id DESC LIMIT 15
        """,
        (sucursal_id,),
    ).fetchall()


    efectivo = conn.execute(
        f"SELECT COALESCE(SUM(total), 0) FROM ventas v WHERE {condicion_turno} AND v.metodo_pago = 'Efectivo'",
        params_turno,
    ).fetchone()[0]

    tarjeta = conn.execute(
        f"SELECT COALESCE(SUM(total), 0) FROM ventas v WHERE {condicion_turno} AND v.metodo_pago != 'Efectivo'",
        params_turno,
    ).fetchone()[0]

    tickets = conn.execute(
        f"SELECT COUNT(*) FROM ventas v WHERE {condicion_turno}",
        params_turno,
    ).fetchone()[0]

    conn.close()

    total_ventas = float(efectivo + tarjeta)
    turno = {
        "sucursal_id": sucursal_id,
        "total_ventas": total_ventas,
        "efectivo_caja": fondo_caja + float(efectivo),
        "tarjeta_caja": float(tarjeta),
        "num_tickets": tickets,
        "ticket_promedio": (total_ventas / tickets) if tickets else 0.0,
        "fondo_inicial": fondo_caja,
    }
    return render_template(
        "ventas_pos.html",
        sucursales=sucursales,
        sucursal_id=sucursal_id,
        cajeros=cajeros,
        productos=productos,
        ventas_recientes=ventas_rows,
        turno=turno,
    )


@app.route("/api/ventas", methods=["POST"])
@login_required
@role_required("Propietario", "Encargado de sucursal", "Cajero", "admin", "cajero")
def api_registrar_venta():
    data = request.get_json()
    if not data:
        return jsonify({"error": "Petición inválida o cuerpo vacío"}), 400

    items = data.get("items", [])
    if not items:
        return jsonify({"error": "El carrito está vacío"}), 400

    sucursal_id = data.get("sucursal_id")
    metodo_pago = data.get("metodo_pago", "Efectivo")
    # Regla RN02: Registrar el empleado que realizó la venta
    id_empleado = data.get("id_empleado") or data.get("empleado_id") or session.get("empleado_id")
    if id_empleado:
        try:
            id_empleado = int(id_empleado)
        except (ValueError, TypeError):
            id_empleado = None

    if not sucursal_id:
        return jsonify({"error": "Sucursal no especificada"}), 400

    conn = get_db()
    cur = conn.cursor()

    try:
        # Validación de existencia de sucursal
        sucursal = cur.execute(
            "SELECT id FROM sucursales WHERE id = ?", (sucursal_id,)
        ).fetchone()
        if not sucursal:
            conn.close()
            return jsonify({"error": "Sucursal no válida"}), 404

        total_calculado = 0.0
        piezas_totales = 0
        items_procesados = []

        # Validar productos y existencias desde la base de datos
        for item in items:
            prod_id = item.get("id")
            cant = int(item.get("cantidad", 0))

            if cant <= 0:
                conn.close()
                return jsonify({"error": f"Cantidad no válida para producto ID {prod_id}"}), 400

            prod = cur.execute(
                "SELECT id, nombre, precio, stock FROM productos WHERE id = ?",
                (prod_id,),
            ).fetchone()

            if not prod:
                conn.close()
                return jsonify({"error": f"El producto con ID {prod_id} no existe"}), 404

            if prod["stock"] < cant:
                conn.close()
                return jsonify({
                    "error": f"Stock insuficiente para '{prod['nombre']}'. Disponible: {prod['stock']}, Solicitado: {cant}"
                }), 400

            precio_unitario = float(prod["precio"])
            subtotal = precio_unitario * cant
            total_calculado += subtotal
            piezas_totales += cant

            items_procesados.append({
                "id": prod["id"],
                "precio": precio_unitario,
                "cantidad": cant,
            })

        # Insertar registro de venta con id_empleado (RN02)
        cur.execute(
            "INSERT INTO ventas (sucursal_id, empleado_id, metodo_pago, total, piezas_totales) VALUES (?, ?, ?, ?, ?)",
            (sucursal_id, id_empleado, metodo_pago, round(total_calculado, 2), piezas_totales),
        )
        venta_id = cur.lastrowid

        # Insertar detalle de venta y descontar stock
        for item in items_procesados:
            cur.execute(
                "INSERT INTO detalle_ventas (venta_id, producto_id, cantidad, precio_unitario) VALUES (?, ?, ?, ?)",
                (venta_id, item["id"], item["cantidad"], item["precio"]),
            )
            cur.execute(
                "UPDATE productos SET stock = stock - ? WHERE id = ?",
                (item["cantidad"], item["id"]),
            )

        conn.commit()
        conn.close()

        return jsonify({
            "ok": True,
            "venta_id": venta_id,
            "total": round(total_calculado, 2),
            "piezas": piezas_totales,
        })

    except Exception as e:
        conn.rollback()
        conn.close()
        return jsonify({"error": f"Error al procesar la venta: {str(e)}"}), 500


@app.route("/api/corte-caja", methods=["POST"])
@login_required
@role_required("admin", "cajero")
def api_corte_caja():
    data = request.get_json()
    if not data or "efectivo_contado" not in data or "sucursal_id" not in data:
        return jsonify({"error": "Datos incompletos para el corte de caja"}), 400

    try:
        contado = float(data["efectivo_contado"])
        sucursal_id = int(data["sucursal_id"])
    except (ValueError, TypeError):
        return jsonify({"error": "Formato numérico no válido"}), 400

    conn = get_db()
    try:
        ultimo_corte = conn.execute(
            "SELECT creado_en, fondo_inicial FROM cortes_caja WHERE sucursal_id = ? ORDER BY id DESC LIMIT 1",
            (sucursal_id,),
        ).fetchone()

        if ultimo_corte:
            efectivo_ventas = conn.execute(
                """
                SELECT COALESCE(SUM(total), 0) FROM ventas
                WHERE sucursal_id = ? AND creado_en > ? AND metodo_pago = 'Efectivo'
                """,
                (sucursal_id, ultimo_corte["creado_en"]),
            ).fetchone()[0]
            fondo_inicial = float(ultimo_corte["fondo_inicial"])
        else:
            efectivo_ventas = conn.execute(
                """
                SELECT COALESCE(SUM(total), 0) FROM ventas
                WHERE sucursal_id = ? AND date(creado_en, 'localtime') = date('now', 'localtime') AND metodo_pago = 'Efectivo'
                """,
                (sucursal_id,),
            ).fetchone()[0]
            fondo_inicial = 1500.00

        esperado = fondo_inicial + float(efectivo_ventas)
        diferencia = contado - esperado

        conn.execute(
            "INSERT INTO cortes_caja (sucursal_id, fondo_inicial, efectivo_esperado, efectivo_contado, diferencia) VALUES (?, ?, ?, ?, ?)",
            (sucursal_id, fondo_inicial, round(esperado, 2), round(contado, 2), round(diferencia, 2)),
        )
        conn.commit()
        conn.close()

        return jsonify({
            "ok": True,
            "esperado": round(esperado, 2),
            "contado": round(contado, 2),
            "diferencia": round(diferencia, 2),
        })
    except Exception as e:
        conn.rollback()
        conn.close()
        return jsonify({"error": f"Error al registrar corte de caja: {str(e)}"}), 500


@app.route("/sucursales")
@login_required
@role_required("Propietario", "Encargado de sucursal", "Administración/RH", "admin")
def sucursales():
    conn = get_db()
    data = get_sucursales_list(conn)
    conn.close()
    return render_template("sucursales.html", sucursales=data)


@app.route("/api/sucursales", methods=["POST"])
@login_required
@role_required("Propietario", "admin")
def api_crear_sucursal():
    data = request.get_json()
    if not data or not data.get("nombre") or not data.get("direccion"):
        return jsonify({"error": "Nombre y dirección son obligatorios"}), 400

    nombre = data["nombre"].strip()
    direccion = data["direccion"].strip()
    piezas = int(data.get("piezas_semana", 0))
    ventas = float(data.get("ventas_semana", 0.0))
    crecimiento = float(data.get("crecimiento", 5.0))
    meta = int(data.get("meta_porcentaje", 75))

    latitud = data.get("latitud")
    longitud = data.get("longitud")
    try:
        latitud = float(latitud) if latitud not in (None, "") else 19.4326
        longitud = float(longitud) if longitud not in (None, "") else -99.1332
    except (TypeError, ValueError):
        return jsonify({"error": "Coordenadas de latitud/longitud inválidas"}), 400

    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO sucursales (nombre, direccion, piezas_semana, ventas_semana, crecimiento, meta_porcentaje, latitud, longitud) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (nombre, direccion, piezas, ventas, crecimiento, meta, latitud, longitud),
    )
    sucursal_id = cur.lastrowid
    conn.commit()
    conn.close()

    return jsonify({
        "ok": True,
        "sucursal_id": sucursal_id,
        "nombre": nombre,
        "latitud": latitud,
        "longitud": longitud,
    })


@app.route("/reportes")
@login_required
@role_required("Propietario", "Administración/RH", "Encargado de sucursal", "admin")
def reportes():
    conn = get_db()
    sucursales = get_sucursales_list(conn)

    # 1. Datos para reporte de Ventas
    total_ventas_bd = conn.execute("SELECT COALESCE(SUM(total), 0) FROM ventas").fetchone()[0]
    tickets_bd = conn.execute("SELECT COUNT(*) FROM ventas").fetchone()[0]
    ticket_promedio = (total_ventas_bd / tickets_bd) if tickets_bd else 186.40

    # 2. Datos para reporte de Producción
    total_piezas_prod = conn.execute("SELECT COALESCE(SUM(piezas_producidas), 0) FROM ordenes_produccion").fetchone()[0]
    total_lotes_prod = conn.execute("SELECT COALESCE(SUM(lotes), 0) FROM ordenes_produccion").fetchone()[0]
    costo_produccion = conn.execute("SELECT COALESCE(SUM(costo_total), 0) FROM ordenes_produccion").fetchone()[0]
    top_recetas = conn.execute(
        """
        SELECT r.nombre, COUNT(op.id) AS lotes, COALESCE(SUM(op.piezas_producidas), 0) AS piezas
        FROM recetas r
        LEFT JOIN ordenes_produccion op ON op.receta_id = r.id
        GROUP BY r.id
        ORDER BY piezas DESC LIMIT 5
        """
    ).fetchall()

    # 3. Datos para reporte de Personal
    total_empleados = conn.execute("SELECT COUNT(*) FROM empleados WHERE estado = 'Activo'").fetchone()[0]
    total_nomina = conn.execute("SELECT COALESCE(SUM(salario_quincenal), 0) FROM empleados WHERE estado = 'Activo'").fetchone()[0]
    horas_extra = conn.execute(
        "SELECT COALESCE(SUM(horas), 0), COALESCE(SUM(monto), 0) FROM solicitudes_horas_extra WHERE estado = 'Aprobada'"
    ).fetchone()

    nomina_areas = conn.execute(
        """
        SELECT area, SUM(salario_quincenal) AS monto, COUNT(*) AS empleados
        FROM empleados
        WHERE estado = 'Activo'
        GROUP BY area
        """
    ).fetchall()

    conn.close()

    kpis_reporte = {
        "ventas": {
            "ingreso_total": int(418240 + total_ventas_bd),
            "ticket_promedio": round(ticket_promedio, 2),
            "merma": "3.8%",
            "horas_extra": f"{float(horas_extra[0]):.1f} h",
        },
        "produccion": {
            "piezas_horneadas": total_piezas_prod + 14800,
            "lotes_totales": total_lotes_prod + 86,
            "costo_materia_prima": int(costo_produccion + 46820),
            "eficiencia": "96.4%",
            "top_recetas": top_recetas,
        },
        "personal": {
            "total_colaboradores": total_empleados,
            "presupuesto_salarios": int(total_nomina),
            "horas_extra_monto": int(float(horas_extra[1])),
            "asistencia_promedio": "92.5%",
            "nomina_areas": nomina_areas,
        },
    }

    return render_template(
        "reportes.html",
        sucursales=sucursales,
        kpis=kpis_reporte,
    )


@app.route("/api/reportes/exportar")
@login_required
@role_required("Propietario", "Administración/RH", "Encargado de sucursal", "admin")
def api_exportar_reporte():
    conn = get_db()
    output = io.StringIO()
    writer = csv.writer(output)

    writer.writerow(["=== REPORTE GENERAL - DULCE AGONIA ==="])
    writer.writerow(["Fecha de emision", datetime.now().strftime("%Y-%m-%d %H:%M:%S")])
    writer.writerow([])

    # Red de sucursales
    writer.writerow(["--- RED DE SUCURSALES ---"])
    writer.writerow(["ID", "Nombre", "Direccion", "Ventas Semana ($)", "Piezas Semana", "Meta %"])
    for s in conn.execute("SELECT * FROM sucursales").fetchall():
        writer.writerow([s["id"], s["nombre"], s["direccion"], s["ventas_semana"], s["piezas_semana"], f"{s['meta_porcentaje']}%"])
    writer.writerow([])

    # Ventas recientes
    writer.writerow(["--- HISTORIAL DE VENTAS RECIENTES ---"])
    writer.writerow(["Folio", "Fecha / Hora", "Sucursal ID", "Metodo de Pago", "Piezas", "Total ($)"])
    for v in conn.execute("SELECT * FROM ventas ORDER BY id DESC LIMIT 50").fetchall():
        writer.writerow([v["id"], v["creado_en"], v["sucursal_id"], v["metodo_pago"], v["piezas_totales"], v["total"]])
    writer.writerow([])

    # Insumos y Materia Prima
    writer.writerow(["--- ALMACEN E INSUMOS ---"])
    writer.writerow(["ID", "Insumo", "Unidad", "Stock Actual", "Stock Minimo", "Costo Unitario ($)"])
    for i in conn.execute("SELECT * FROM insumos").fetchall():
        writer.writerow([i["id"], i["nombre"], i["unidad_medida"], i["stock_actual"], i["stock_minimo"], i["costo_unitario"]])
    writer.writerow([])

    # Personal y Nomina
    writer.writerow(["--- PLANTILLA DE PERSONAL ---"])
    writer.writerow(["ID", "Nombre", "Puesto", "Area", "Salario Quincenal ($)", "Tarifa Hora Extra ($)"])
    for e in conn.execute("SELECT * FROM empleados").fetchall():
        writer.writerow([e["id"], e["nombre"], e["puesto"], e["area"], e["salario_quincenal"], e["tarifa_hora_extra"]])

    conn.close()

    csv_data = output.getvalue()
    filename = f"reporte_dulce_agonia_{datetime.now().strftime('%Y%m%d_%H%M')}.csv"

    return Response(
        csv_data,
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@app.route("/recetas")
@login_required
@role_required("admin", "panadero")
def recetas():
    conn = get_db()
    rows = conn.execute(
        """
        SELECT r.id, r.nombre, r.categoria, r.rendimiento_piezas, r.costo_lote, r.estado,
               r.producto_id, p.nombre AS producto_vinculado,
               COUNT(ri.id) AS num_ingredientes
        FROM recetas r
        LEFT JOIN productos p ON p.id = r.producto_id
        LEFT JOIN receta_ingredientes ri ON ri.receta_id = r.id
        GROUP BY r.id
        ORDER BY r.id
        """
    ).fetchall()

    productos = conn.execute("SELECT id, nombre FROM productos ORDER BY nombre").fetchall()
    insumos_rows = conn.execute("SELECT id, nombre, unidad_medida, costo_unitario FROM insumos ORDER BY nombre").fetchall()
    conn.close()

    lista = [
        {
            "id": r["id"],
            "nombre": r["nombre"],
            "categoria": r["categoria"],
            "rendimiento": f"{r['rendimiento_piezas']} piezas",
            "rendimiento_piezas": r["rendimiento_piezas"],
            "costo_lote": float(r["costo_lote"] or 0.0),
            "estado": r["estado"],
            "producto_id": r["producto_id"],
            "producto_vinculado": r["producto_vinculado"],
            "num_ingredientes": r["num_ingredientes"],
        }
        for r in rows
    ]

    insumos = [
        {
            "id": i["id"],
            "nombre": i["nombre"],
            "unidad_medida": i["unidad_medida"],
            "costo_unitario": float(i["costo_unitario"] or 0.0),
        }
        for i in insumos_rows
    ]

    return render_template("recetas.html", recetas=lista, productos=productos, insumos=insumos)


@app.route("/api/recetas", methods=["POST"])
@login_required
def api_crear_receta():
    # Solo el Gerente de producción puede crear o modificar recetas
    rol = session.get("rol") or session.get("user_role")
    if rol != "Gerente de producción":
        return jsonify({
            "error": "Acceso denegado: Las recetas y fórmulas de producción solo pueden ser creadas por el Gerente de producción."
        }), 403

    data = request.get_json()
    if not data or not data.get("nombre") or not data.get("categoria"):
        return jsonify({"error": "Nombre y categoría son requeridos"}), 400

    nombre = data["nombre"].strip()
    categoria = data["categoria"].strip()
    rendimiento = int(data.get("rendimiento_piezas", 24))
    costo_lote = float(data.get("costo_lote", 0.0))
    estado = data.get("estado", "Activa")
    producto_id = data.get("producto_id") or None
    if producto_id in ("", "null", None):
        producto_id = None
    else:
        producto_id = int(producto_id)

    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO recetas (producto_id, nombre, categoria, rendimiento_piezas, costo_lote, estado) VALUES (?, ?, ?, ?, ?, ?)",
        (producto_id, nombre, categoria, rendimiento, costo_lote, estado),
    )
    receta_id = cur.lastrowid

    # Si se enviaron ingredientes iniciales
    if "ingredientes" in data and isinstance(data["ingredientes"], list):
        for ing in data["ingredientes"]:
            insumo_id = int(ing.get("insumo_id", 0))
            cantidad = float(ing.get("cantidad", 0.0))
            if insumo_id > 0 and cantidad > 0:
                cur.execute(
                    "INSERT INTO receta_ingredientes (receta_id, insumo_id, cantidad) VALUES (?, ?, ?)",
                    (receta_id, insumo_id, cantidad),
                )

    conn.commit()
    conn.close()

    return jsonify({"ok": True, "receta_id": receta_id}), 201


@app.route("/api/recetas/<int:id>", methods=["GET"])
@login_required
def api_obtener_receta(id):
    conn = get_db()
    receta = conn.execute(
        """
        SELECT r.id, r.nombre, r.categoria, r.rendimiento_piezas, r.costo_lote, r.estado,
               r.producto_id, p.nombre AS producto_vinculado
        FROM recetas r
        LEFT JOIN productos p ON p.id = r.producto_id
        WHERE r.id = ?
        """,
        (id,),
    ).fetchone()

    if not receta:
        conn.close()
        return jsonify({"error": "Receta no encontrada"}), 404

    ingredientes = conn.execute(
        """
        SELECT ri.id, ri.insumo_id, ri.cantidad, i.nombre, i.unidad_medida, i.costo_unitario
        FROM receta_ingredientes ri
        JOIN insumos i ON i.id = ri.insumo_id
        WHERE ri.receta_id = ?
        ORDER BY i.nombre
        """,
        (id,),
    ).fetchall()
    conn.close()

    return jsonify({
        "id": receta["id"],
        "nombre": receta["nombre"],
        "categoria": receta["categoria"],
        "rendimiento_piezas": receta["rendimiento_piezas"],
        "costo_lote": float(receta["costo_lote"] or 0.0),
        "estado": receta["estado"],
        "producto_id": receta["producto_id"],
        "producto_vinculado": receta["producto_vinculado"],
        "ingredientes": [
            {
                "id": ing["id"],
                "insumo_id": ing["insumo_id"],
                "nombre": ing["nombre"],
                "cantidad": float(ing["cantidad"]),
                "unidad": ing["unidad_medida"],
                "costo_unitario": float(ing["costo_unitario"] or 0.0),
            }
            for ing in ingredientes
        ],
    })


@app.route("/api/recetas/<int:id>", methods=["PUT", "POST"])
@login_required
def api_actualizar_receta(id):
    # Solo el Gerente de producción puede crear o modificar recetas
    rol = session.get("rol") or session.get("user_role")
    if rol != "Gerente de producción":
        return jsonify({
            "error": "Acceso denegado: Las recetas y fórmulas de producción solo pueden ser modificadas por el Gerente de producción."
        }), 403

    data = request.get_json()
    if not data or not data.get("nombre") or not data.get("categoria"):
        return jsonify({"error": "Nombre y categoría son requeridos"}), 400

    nombre = data["nombre"].strip()
    categoria = data["categoria"].strip()
    rendimiento = int(data.get("rendimiento_piezas", 24))
    costo_lote = float(data.get("costo_lote", 0.0))
    estado = data.get("estado", "Activa")
    producto_id = data.get("producto_id")
    if producto_id in ("", "null", None):
        producto_id = None
    else:
        producto_id = int(producto_id)

    conn = get_db()
    cur = conn.cursor()
    existe = cur.execute("SELECT id FROM recetas WHERE id = ?", (id,)).fetchone()
    if not existe:
        conn.close()
        return jsonify({"error": "Receta no encontrada"}), 404

    cur.execute(
        """
        UPDATE recetas
        SET nombre = ?, categoria = ?, rendimiento_piezas = ?, costo_lote = ?, estado = ?, producto_id = ?
        WHERE id = ?
        """,
        (nombre, categoria, rendimiento, costo_lote, estado, producto_id, id),
    )

    # Si se envían ingredientes, actualizar receta_ingredientes
    if "ingredientes" in data and isinstance(data["ingredientes"], list):
        cur.execute("DELETE FROM receta_ingredientes WHERE receta_id = ?", (id,))
        for ing in data["ingredientes"]:
            insumo_id = int(ing.get("insumo_id", 0))
            cantidad = float(ing.get("cantidad", 0.0))
            if insumo_id > 0 and cantidad > 0:
                cur.execute(
                    "INSERT INTO receta_ingredientes (receta_id, insumo_id, cantidad) VALUES (?, ?, ?)",
                    (id, insumo_id, cantidad),
                )

    conn.commit()
    conn.close()

    return jsonify({"ok": True, "mensaje": "Receta actualizada exitosamente"})


@app.route("/api/recetas/<int:id>", methods=["DELETE"])
@login_required
def api_eliminar_receta(id):
    rol = session.get("rol") or session.get("user_role")
    if rol != "Gerente de producción":
        return jsonify({
            "error": "Acceso denegado: Las recetas solo pueden ser eliminadas por el Gerente de producción."
        }), 403

    conn = get_db()
    cur = conn.cursor()
    cur.execute("DELETE FROM receta_ingredientes WHERE receta_id = ?", (id,))
    cur.execute("DELETE FROM recetas WHERE id = ?", (id,))
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "mensaje": "Receta eliminada correctamente"})


@app.route("/produccion")
@login_required
@role_required("Propietario", "Gerente de producción", "Encargado de sucursal", "admin", "panadero")
def produccion():
    conn = get_db()
    rows_insumos = conn.execute("SELECT * FROM insumos ORDER BY (stock_actual / stock_maximo) ASC").fetchall()

    insumos = []
    insumos_criticos = 0
    alerta_higo = None

    for r in rows_insumos:
        maximo = r["stock_maximo"] if r["stock_maximo"] > 0 else 100
        porcentaje = round((r["stock_actual"] / maximo) * 100)
        es_critico = r["stock_actual"] <= r["stock_minimo"] or porcentaje <= 35
        if es_critico:
            insumos_criticos += 1
        item = {
            "id": r["id"],
            "nombre": r["nombre"],
            "unidad": r["unidad_medida"],
            "actual": round(r["stock_actual"], 1),
            "minimo": round(r["stock_minimo"], 1),
            "maximo": round(r["stock_maximo"], 1),
            "porcentaje": min(100, max(0, porcentaje)),
            "es_critico": es_critico,
            "costo_unitario": r["costo_unitario"],
            "sugerido_compra": round(max(0, maximo - r["stock_actual"]), 1),
        }
        insumos.append(item)
        if "higo" in r["nombre"].lower() and item["es_critico"]:
            alerta_higo = item

    # Recetas activas que se pueden mandar a producir
    recetas_activas = conn.execute(
        "SELECT id, nombre, categoria, rendimiento_piezas, costo_lote FROM recetas WHERE estado = 'Activa' ORDER BY nombre"
    ).fetchall()

    # Historial de órdenes producidas
    ordenes_rows = conn.execute(
        """
        SELECT op.id, strftime('%H:%M', datetime(op.creado_en, 'localtime')) AS hora,
               strftime('%d/%m', datetime(op.creado_en, 'localtime')) AS fecha,
               r.nombre AS receta, op.lotes, op.piezas_producidas, op.costo_total
        FROM ordenes_produccion op
        JOIN recetas r ON r.id = op.receta_id
        ORDER BY op.id DESC LIMIT 10
        """
    ).fetchall()

    # Solicitudes de compra de insumos (RN05)
    solicitudes_compra_rows = conn.execute(
        """
        SELECT sc.id, sc.cantidad_solicitada, sc.unidad_medida, sc.motivo, sc.estado,
               strftime('%d/%m %H:%M', datetime(sc.creado_en, 'localtime')) AS fecha,
               i.nombre AS insumo_nombre,
               COALESCE(s.nombre, 'Planta') AS sucursal_nombre
        FROM solicitudes_compra sc
        JOIN insumos i ON i.id = sc.insumo_id
        LEFT JOIN sucursales s ON s.id = sc.sucursal_id
        ORDER BY sc.id DESC LIMIT 10
        """
    ).fetchall()

    total_piezas_prod = conn.execute("SELECT COALESCE(SUM(piezas_producidas), 0) FROM ordenes_produccion").fetchone()[0]
    total_lotes_prod = conn.execute("SELECT COALESCE(SUM(lotes), 0) FROM ordenes_produccion").fetchone()[0]
    costo_estimado = conn.execute("SELECT COALESCE(SUM(costo_total), 0) FROM ordenes_produccion").fetchone()[0]

    conn.close()

    kpis = {
        "piezas_producidas": total_piezas_prod,
        "lotes_programados": 86 + total_lotes_prod,
        "insumos_criticos": insumos_criticos,
        "costo_estimado": 46820 + costo_estimado,
    }

    return render_template(
        "produccion.html",
        insumos=insumos,
        recetas=recetas_activas,
        ordenes=ordenes_rows,
        solicitudes_compra=solicitudes_compra_rows,
        alerta_higo=alerta_higo,
        kpis=kpis,
    )


@app.route("/api/solicitudes-compra", methods=["GET", "POST"])
@login_required
def api_solicitudes_compra():
    conn = get_db()
    if request.method == "GET":
        rows = conn.execute(
            """
            SELECT sc.id, sc.insumo_id, sc.cantidad_solicitada, sc.unidad_medida, sc.motivo, sc.estado,
                   strftime('%d/%m/%Y %H:%M', datetime(sc.creado_en, 'localtime')) AS fecha,
                   i.nombre AS insumo_nombre, i.stock_actual, i.stock_minimo, i.stock_maximo,
                   COALESCE(s.nombre, 'Planta') AS sucursal_nombre,
                   COALESCE(e.nombre, 'Encargado') AS solicitante
            FROM solicitudes_compra sc
            JOIN insumos i ON i.id = sc.insumo_id
            LEFT JOIN sucursales s ON s.id = sc.sucursal_id
            LEFT JOIN empleados e ON e.id = sc.empleado_id
            ORDER BY sc.id DESC
            """
        ).fetchall()
        conn.close()
        return jsonify([dict(r) for r in rows])

    data = request.get_json() or {}
    insumo_id = data.get("insumo_id")
    cantidad = data.get("cantidad_solicitada") or data.get("cantidad")

    if not insumo_id or not cantidad:
        conn.close()
        return jsonify({"error": "Insumo y cantidad son requeridos"}), 400

    try:
        insumo_id = int(insumo_id)
        cantidad = float(cantidad)
        if cantidad <= 0:
            conn.close()
            return jsonify({"error": "La cantidad debe ser mayor a 0"}), 400
    except (ValueError, TypeError):
        conn.close()
        return jsonify({"error": "Formato de datos no válido"}), 400

    cur = conn.cursor()
    insumo = cur.execute("SELECT id, nombre, unidad_medida, stock_actual, stock_minimo FROM insumos WHERE id = ?", (insumo_id,)).fetchone()
    if not insumo:
        conn.close()
        return jsonify({"error": "Insumo no encontrado"}), 404

    motivo = data.get("motivo") or f"Alerta de stock crítico (existencia actual: {insumo['stock_actual']} {insumo['unidad_medida']})"
    sucursal_id = data.get("sucursal_id") or session.get("sucursal_id") or 1
    empleado_id = data.get("empleado_id") or session.get("empleado_id")

    cur.execute(
        """
        INSERT INTO solicitudes_compra (insumo_id, sucursal_id, empleado_id, cantidad_solicitada, unidad_medida, motivo, estado)
        VALUES (?, ?, ?, ?, ?, ?, 'Pendiente')
        """,
        (insumo_id, sucursal_id, empleado_id, cantidad, insumo["unidad_medida"], motivo),
    )
    solicitud_id = cur.lastrowid
    conn.commit()
    conn.close()

    return jsonify({
        "ok": True,
        "solicitud_id": solicitud_id,
        "mensaje": f"Orden de compra #{solicitud_id} generada con éxito para {cantidad} {insumo['unidad_medida']} de {insumo['nombre']}."
    })


@app.route("/api/solicitudes-compra/<int:id>/recibir", methods=["POST"])
@login_required
def api_recibir_solicitud_compra(id):
    conn = get_db()
    cur = conn.cursor()
    sol = cur.execute("SELECT * FROM solicitudes_compra WHERE id = ?", (id,)).fetchone()
    if not sol:
        conn.close()
        return jsonify({"error": "Solicitud no encontrada"}), 404

    if sol["estado"] == "Entregada":
        conn.close()
        return jsonify({"error": "Esta orden ya fue entregada y sumada al inventario."}), 400

    # Incrementar existencias en almacén
    cur.execute(
        "UPDATE insumos SET stock_actual = stock_actual + ? WHERE id = ?",
        (sol["cantidad_solicitada"], sol["insumo_id"]),
    )
    cur.execute("UPDATE solicitudes_compra SET estado = 'Entregada' WHERE id = ?", (id,))
    conn.commit()
    conn.close()

    return jsonify({"ok": True, "mensaje": "Insumos entregados y stock actualizado correctamente (Gerente de producción)."})



@app.route("/api/produccion", methods=["POST"])
@login_required
@role_required("admin", "panadero")
def api_elaborar_lote():
    data = request.get_json()
    if not data or "receta_id" not in data:
        return jsonify({"error": "Receta no especificada"}), 400

    try:
        receta_id = int(data["receta_id"])
        lotes = int(data.get("lotes", 1))
        if lotes <= 0:
            return jsonify({"error": "El número de lotes debe ser mayor a 0"}), 400
    except (ValueError, TypeError):
        return jsonify({"error": "Formato de datos no válido"}), 400

    conn = get_db()
    cur = conn.cursor()

    try:
        receta = cur.execute("SELECT * FROM recetas WHERE id = ?", (receta_id,)).fetchone()
        if not receta:
            conn.close()
            return jsonify({"error": "Receta no encontrada"}), 404

        # Consultar ingredientes de la receta
        ingredientes = cur.execute(
            """
            SELECT ri.cantidad, i.id AS insumo_id, i.nombre, i.stock_actual, i.unidad_medida, i.costo_unitario
            FROM receta_ingredientes ri
            JOIN insumos i ON i.id = ri.insumo_id
            WHERE ri.receta_id = ?
            """,
            (receta_id,),
        ).fetchall()

        if not ingredientes:
            conn.close()
            return jsonify({"error": "La receta seleccionada no tiene ingredientes configurados"}), 400

        # Validar existencias de todos los insumos necesarios
        costo_total = 0.0
        for ing in ingredientes:
            necesario = ing["cantidad"] * lotes
            if ing["stock_actual"] < necesario:
                conn.close()
                return jsonify({
                    "error": f"Insumo insuficiente para '{ing['nombre']}'. Se requieren {necesario:.2f} {ing['unidad_medida']}, disponible en almacén: {ing['stock_actual']:.2f} {ing['unidad_medida']}."
                }), 400
            costo_total += necesario * float(ing["costo_unitario"] or 0.0)

        # Descontar insumos
        for ing in ingredientes:
            necesario = ing["cantidad"] * lotes
            cur.execute(
                "UPDATE insumos SET stock_actual = stock_actual - ? WHERE id = ?",
                (necesario, ing["insumo_id"]),
            )

        piezas_producidas = receta["rendimiento_piezas"] * lotes

        # Incrementar producto terminado en mostrador si está enlazado a un producto
        if receta["producto_id"]:
            cur.execute(
                "UPDATE productos SET stock = stock + ? WHERE id = ?",
                (piezas_producidas, receta["producto_id"]),
            )

        # Registrar orden de producción
        cur.execute(
            "INSERT INTO ordenes_produccion (receta_id, lotes, piezas_producidas, costo_total) VALUES (?, ?, ?, ?)",
            (receta_id, lotes, piezas_producidas, round(costo_total, 2)),
        )
        orden_id = cur.lastrowid

        conn.commit()
        conn.close()

        return jsonify({
            "ok": True,
            "orden_id": orden_id,
            "receta": receta["nombre"],
            "lotes": lotes,
            "piezas": piezas_producidas,
            "costo": round(costo_total, 2),
        })

    except Exception as e:
        conn.rollback()
        conn.close()
        return jsonify({"error": f"Error al procesar la producción: {str(e)}"}), 500


@app.route("/api/insumos/reabastecer", methods=["POST"])
@login_required
@role_required("admin", "panadero")
def api_reabastecer_insumo():
    data = request.get_json()
    if not data or "insumo_id" not in data or "cantidad" not in data:
        return jsonify({"error": "Datos incompletos"}), 400

    try:
        insumo_id = int(data["insumo_id"])
        cantidad = float(data["cantidad"])
        if cantidad <= 0:
            return jsonify({"error": "La cantidad debe ser mayor a 0"}), 400
    except (ValueError, TypeError):
        return jsonify({"error": "Valores no válidos"}), 400

    conn = get_db()
    cur = conn.cursor()
    insumo = cur.execute("SELECT * FROM insumos WHERE id = ?", (insumo_id,)).fetchone()
    if not insumo:
        conn.close()
        return jsonify({"error": "Insumo no encontrado"}), 404

    nuevo_stock = min(insumo["stock_maximo"], insumo["stock_actual"] + cantidad)
    cur.execute("UPDATE insumos SET stock_actual = ? WHERE id = ?", (nuevo_stock, insumo_id))
    conn.commit()
    conn.close()

    return jsonify({"ok": True, "insumo": insumo["nombre"], "nuevo_stock": round(nuevo_stock, 1)})


@app.route("/personal")
@login_required
@role_required("Propietario", "Administración/RH", "Encargado de sucursal", "admin")
def personal():
    conn = get_db()
    rows = conn.execute(
        """
        SELECT e.id, e.nombre, e.puesto, e.area, e.salario_quincenal, e.tarifa_hora_extra, e.estado AS estado_empleado,
               COALESCE(a.hora_entrada, '—') AS entrada,
               COALESCE(a.estado, 'Sin registro') AS estado_asistencia
        FROM empleados e
        LEFT JOIN asistencias a ON a.empleado_id = e.id AND a.fecha = DATE('now', 'localtime')
        WHERE e.estado = 'Activo'
        ORDER BY e.area, e.nombre
        """
    ).fetchall()

    empleados = []
    presentes = 0
    retardos = 0
    ausentes = 0

    for r in rows:
        partes = r["nombre"].split()
        iniciales = (partes[0][0] + (partes[1][0] if len(partes) > 1 else "")).upper()
        estado_asis = r["estado_asistencia"]
        if estado_asis == "Presente":
            presentes += 1
        elif estado_asis == "Retardo":
            retardos += 1
        else:
            ausentes += 1

        empleados.append({
            "id": r["id"],
            "iniciales": iniciales,
            "nombre": r["nombre"],
            "puesto": r["puesto"],
            "area": r["area"],
            "salario": r["salario_quincenal"],
            "tarifa_extra": r["tarifa_hora_extra"],
            "entrada": r["entrada"],
            "estado": estado_asis,
        })

    total = len(empleados)
    pct_asistencia = round((presentes / total * 100), 1) if total else 0.0

    kpis = {
        "total_colaboradores": total,
        "activos_hoy": presentes + retardos,
        "porcentaje_asistencia": pct_asistencia,
        "retardos": retardos,
        "ausentes": ausentes,
        "vacantes": 3,
    }

    sucursales = conn.execute("SELECT id, nombre FROM sucursales ORDER BY id").fetchall()
    conn.close()

    return render_template(
        "personal.html",
        empleados=empleados,
        kpis=kpis,
        sucursales=sucursales,
    )


@app.route("/api/personal/empleados", methods=["POST"])
@login_required
@role_required("Propietario", "Administración/RH", "admin")
def api_agregar_empleado():
    data = request.get_json()
    if not data or not data.get("nombre") or not data.get("puesto") or not data.get("area"):
        return jsonify({"error": "Nombre, puesto y área son obligatorios"}), 400

    nombre = data["nombre"].strip()
    puesto = data["puesto"].strip()
    area = data["area"].strip()
    sucursal_id = data.get("sucursal_id") or None
    salario = float(data.get("salario_quincenal", 6000.0))
    tarifa_extra = float(data.get("tarifa_hora_extra", 120.0))

    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO empleados (nombre, puesto, area, sucursal_id, salario_quincenal, tarifa_hora_extra, estado) VALUES (?, ?, ?, ?, ?, ?, 'Activo')",
        (nombre, puesto, area, sucursal_id, salario, tarifa_extra),
    )
    empleado_id = cur.lastrowid

    hora_actual = datetime.now().strftime("%H:%M")
    cur.execute(
        "INSERT INTO asistencias (empleado_id, hora_entrada, estado) VALUES (?, ?, 'Presente')",
        (empleado_id, hora_actual),
    )
    conn.commit()
    conn.close()

    return jsonify({"ok": True, "empleado_id": empleado_id, "nombre": nombre})


@app.route("/api/asistencia", methods=["GET", "POST"])
@login_required
def api_asistencia():
    conn = get_db()
    cur = conn.cursor()

    if request.method == "GET":
        id_empleado = request.args.get("id_empleado") or request.args.get("empleado_id")
        if id_empleado:
            try:
                emp_id = int(id_empleado)
            except (ValueError, TypeError):
                conn.close()
                return jsonify({"ok": False, "error": "id_empleado no válido"}), 400

            registro = cur.execute(
                "SELECT * FROM ASISTENCIA WHERE id_empleado = ? AND (fecha = DATE('now') OR fecha = DATE('now', 'localtime'))",
                (emp_id,),
            ).fetchone()
            conn.close()
            if registro:
                return jsonify({"ok": True, "registrado": True, "asistencia": dict(registro)})
            return jsonify({"ok": True, "registrado": False, "asistencia": None})
        else:
            registros = cur.execute(
                """
                SELECT a.*, e.nombre, e.puesto, e.area
                FROM ASISTENCIA a
                JOIN empleados e ON a.id_empleado = e.id
                WHERE a.fecha = DATE('now') OR a.fecha = DATE('now', 'localtime')
                ORDER BY a.id_asistencia DESC
                """
            ).fetchall()
            conn.close()
            return jsonify({"ok": True, "asistencias": [dict(r) for r in registros]})

    # POST: Registrar asistencia con verificación estricta RN07
    data = request.get_json(silent=True) or request.form.to_dict()
    if not data:
        conn.close()
        return jsonify({"ok": False, "error": "Petición vacía"}), 400

    id_empleado = data.get("id_empleado") or data.get("empleado_id")
    if not id_empleado:
        conn.close()
        return jsonify({"ok": False, "error": "El campo id_empleado es obligatorio"}), 400

    try:
        id_empleado = int(id_empleado)
    except (ValueError, TypeError):
        conn.close()
        return jsonify({"ok": False, "error": "id_empleado inválido"}), 400

    # REGLA RN07: Un empleado solo puede registrar una entrada y una salida por turno (por día).
    # Consulta oficial exacta requerida:
    existente = cur.execute(
        "SELECT * FROM ASISTENCIA WHERE id_empleado = ? AND fecha = DATE('now')",
        (id_empleado,),
    ).fetchone()
    if not existente:
        existente = cur.execute(
            "SELECT * FROM ASISTENCIA WHERE id_empleado = ? AND fecha = DATE('now', 'localtime')",
            (id_empleado,),
        ).fetchone()

    tipo = str(data.get("tipo", "entrada")).lower()
    hora_actual = datetime.now().strftime("%H:%M")
    hora = data.get("hora", hora_actual)
    estado = data.get("estado", "Presente")

    if existente:
        if tipo in ("salida", "checkout") or data.get("hora_salida"):
            hora_salida = data.get("hora_salida", hora)
            cur.execute(
                "UPDATE asistencias SET hora_salida = ? WHERE id = ?",
                (hora_salida, existente["id_asistencia"]),
            )
            conn.commit()
            conn.close()
            return jsonify({
                "ok": True,
                "mensaje": "Hora de salida registrada correctamente.",
                "id_asistencia": existente["id_asistencia"],
                "hora_salida": hora_salida,
            })
        else:
            conn.close()
            return jsonify({
                "ok": False,
                "error": "El colaborador ya cuenta con registro de entrada el día de hoy.",
                "existente": dict(existente),
            }), 400

    cur.execute(
        """
        INSERT INTO asistencias (empleado_id, fecha, hora_entrada, estado, horas_extra)
        VALUES (?, DATE('now'), ?, ?, ?)
        """,
        (id_empleado, hora, estado, float(data.get("horas_extra", 0.0))),
    )
    nuevo_id = cur.lastrowid
    conn.commit()
    conn.close()

    return jsonify({
        "ok": True,
        "mensaje": "Asistencia registrada exitosamente.",
        "id_asistencia": nuevo_id,
        "id_empleado": id_empleado,
        "hora_entrada": hora,
        "estado": estado,
    }), 201


@app.route("/api/personal/asistencias", methods=["POST"])
@login_required
@role_required("Propietario", "Administración/RH", "Encargado de sucursal", "admin")
def api_actualizar_asistencia():
    data = request.get_json()
    if not data or "empleado_id" not in data or "estado" not in data:
        return jsonify({"error": "Datos incompletos"}), 400

    empleado_id = int(data["empleado_id"])
    nuevo_estado = data["estado"]
    hora_entrada = data.get("hora_entrada", datetime.now().strftime("%H:%M"))

    conn = get_db()
    cur = conn.cursor()
    existente = cur.execute(
        "SELECT id FROM asistencias WHERE empleado_id = ? AND fecha = DATE('now', 'localtime')",
        (empleado_id,),
    ).fetchone()

    if existente:
        cur.execute(
            "UPDATE asistencias SET estado = ?, hora_entrada = ? WHERE id = ?",
            (nuevo_estado, hora_entrada, existente["id"]),
        )
    else:
        cur.execute(
            "INSERT INTO asistencias (empleado_id, hora_entrada, estado) VALUES (?, ?, ?)",
            (empleado_id, hora_entrada, nuevo_estado),
        )

    conn.commit()
    conn.close()
    return jsonify({"ok": True, "estado": nuevo_estado})


@app.route("/nomina")
@login_required
@role_required("Propietario", "Administración/RH", "admin")
def nomina():
    conn = get_db()

    solicitudes_rows = conn.execute(
        """
        SELECT she.id, she.empleado_id, e.nombre, e.area, she.horas, she.monto, she.motivo, she.fecha
        FROM solicitudes_horas_extra she
        JOIN empleados e ON e.id = she.empleado_id
        WHERE she.estado = 'Pendiente'
        ORDER BY she.id DESC
        """
    ).fetchall()

    solicitudes = []
    for s in solicitudes_rows:
        partes = s["nombre"].split()
        iniciales = (partes[0][0] + (partes[1][0] if len(partes) > 1 else "")).upper()
        solicitudes.append({
            "id": s["id"],
            "iniciales": iniciales,
            "nombre": s["nombre"],
            "area": s["area"],
            "horas": s["horas"],
            "monto": int(s["monto"]),
            "motivo": s["motivo"] or "Horas extra operativas",
        })

    nomina_por_area_rows = conn.execute(
        """
        SELECT area, SUM(salario_quincenal) AS monto, COUNT(*) AS count
        FROM empleados
        WHERE estado = 'Activo'
        GROUP BY area
        ORDER BY monto DESC
        """
    ).fetchall()

    salarios_base_totales = sum(r["monto"] for r in nomina_por_area_rows) or 1.0

    areas = [
        {
            "area": r["area"],
            "monto": int(r["monto"]),
            "porcentaje": round((r["monto"] / salarios_base_totales) * 100),
            "empleados": r["count"],
        }
        for r in nomina_por_area_rows
    ]

    horas_extra_aprobadas = conn.execute(
        "SELECT COALESCE(SUM(horas), 0), COALESCE(SUM(monto), 0) FROM solicitudes_horas_extra WHERE estado = 'Aprobada'"
    ).fetchone()

    total_horas_aprobadas = float(horas_extra_aprobadas[0])
    total_monto_horas_extra = float(horas_extra_aprobadas[1])

    horas_pendientes = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(horas), 0) FROM solicitudes_horas_extra WHERE estado = 'Pendiente'"
    ).fetchone()

    num_solicitudes_pend = horas_pendientes[0]
    total_horas_pend = float(horas_pendientes[1])

    nomina_estimada = salarios_base_totales + total_monto_horas_extra

    # Periodo sugerido dinámico
    ahora = datetime.now()
    meses_es = [
        "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio",
        "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre"
    ]
    nombre_mes = meses_es[ahora.month - 1]
    if ahora.day <= 15:
        periodo_sugerido = f"1ra Quincena {nombre_mes} {ahora.year} (01–15 {nombre_mes})"
        periodo_resumido = f"01–15 {nombre_mes}"
    else:
        periodo_sugerido = f"2da Quincena {nombre_mes} {ahora.year} (16–fin {nombre_mes})"
        periodo_resumido = f"16–fin {nombre_mes}"

    kpis = {
        "nomina_estimada": int(nomina_estimada),
        "horas_extra_total": total_horas_aprobadas,
        "monto_horas_extra": int(total_monto_horas_extra),
        "solicitudes_pendientes": num_solicitudes_pend,
        "horas_pendientes": total_horas_pend,
        "periodo": periodo_resumido,
        "periodo_completo": periodo_sugerido,
    }

    empleados = conn.execute(
        "SELECT id, nombre, puesto, tarifa_hora_extra FROM empleados WHERE estado = 'Activo' ORDER BY nombre"
    ).fetchall()

    # Desglose completo de cada colaborador activo
    empleados_activos_rows = conn.execute(
        """
        SELECT e.id, e.nombre, e.puesto, e.area, e.sucursal_id, e.salario_quincenal, e.tarifa_hora_extra,
               s.nombre AS sucursal_nombre
        FROM empleados e
        LEFT JOIN sucursales s ON s.id = e.sucursal_id
        WHERE e.estado = 'Activo'
        ORDER BY e.area, e.nombre
        """
    ).fetchall()

    desglose_empleados = []
    totales_desglose = {
        "total_empleados": len(empleados_activos_rows),
        "salario_base": 0.0,
        "horas_extra": 0.0,
        "monto_horas_extra": 0.0,
        "total_neto": 0.0,
    }

    for emp in empleados_activos_rows:
        emp_id = emp["id"]
        salario_base = float(emp["salario_quincenal"] or 0.0)

        # Horas extra aprobadas pendientes para este empleado
        he_info = conn.execute(
            "SELECT COALESCE(SUM(horas), 0), COALESCE(SUM(monto), 0) FROM solicitudes_horas_extra WHERE empleado_id = ? AND estado = 'Aprobada'",
            (emp_id,),
        ).fetchone()
        h_extra = float(he_info[0])
        m_extra = float(he_info[1])
        total_emp = salario_base + m_extra

        totales_desglose["salario_base"] += salario_base
        totales_desglose["horas_extra"] += h_extra
        totales_desglose["monto_horas_extra"] += m_extra
        totales_desglose["total_neto"] += total_emp

        partes = emp["nombre"].split()
        iniciales = (partes[0][0] + (partes[1][0] if len(partes) > 1 else "")).upper()

        desglose_empleados.append({
            "id": emp_id,
            "nombre": emp["nombre"],
            "iniciales": iniciales,
            "puesto": emp["puesto"],
            "area": emp["area"],
            "sucursal": emp["sucursal_nombre"] or "Matriz",
            "salario_base": salario_base,
            "tarifa_hora_extra": float(emp["tarifa_hora_extra"] or 120.0),
            "horas_extra": h_extra,
            "monto_horas_extra": m_extra,
            "total_pagar": total_emp,
            "tiene_horas_extra": h_extra > 0,
        })

    # Historial de nóminas procesadas
    historial_rows = conn.execute(
        """
        SELECT id, periodo, strftime('%d/%m/%Y %H:%M', datetime(fecha_procesado, 'localtime')) AS fecha,
               total_salarios, total_horas_extra, total_neto, num_empleados, estado, notas
        FROM periodos_nomina
        ORDER BY id DESC
        """
    ).fetchall()
    historial_nominas = [dict(r) for r in historial_rows]

    conn.close()

    return render_template(
        "nomina.html",
        solicitudes=solicitudes,
        areas=areas,
        kpis=kpis,
        empleados=empleados,
        desglose_empleados=desglose_empleados,
        totales_desglose=totales_desglose,
        historial_nominas=historial_nominas,
        periodo_sugerido=periodo_sugerido,
    )


@app.route("/api/nomina/procesar", methods=["POST"])
@login_required
@role_required("Propietario", "Administración/RH", "admin")
def api_procesar_nomina():
    data = request.get_json() or {}
    periodo = data.get("periodo", "Quincena Actual").strip()
    notas = data.get("notas", "").strip()

    conn = get_db()
    cur = conn.cursor()

    # Empleados activos
    empleados_activos = cur.execute(
        "SELECT id, nombre, salario_quincenal FROM empleados WHERE estado = 'Activo'"
    ).fetchall()

    if not empleados_activos:
        conn.close()
        return jsonify({"error": "No hay colaboradores activos registrados para procesar la nómina"}), 400

    total_salarios = 0.0
    total_horas_extra = 0.0
    total_neto = 0.0
    desglose_insertar = []

    for emp in empleados_activos:
        emp_id = emp["id"]
        salario_base = float(emp["salario_quincenal"] or 0.0)

        # Horas extra aprobadas pendientes para este empleado
        he = cur.execute(
            "SELECT COALESCE(SUM(horas), 0), COALESCE(SUM(monto), 0) FROM solicitudes_horas_extra WHERE empleado_id = ? AND estado = 'Aprobada'",
            (emp_id,),
        ).fetchone()
        h_extra = float(he[0])
        m_extra = float(he[1])
        total_emp = salario_base + m_extra

        total_salarios += salario_base
        total_horas_extra += m_extra
        total_neto += total_emp

        desglose_insertar.append((emp_id, salario_base, h_extra, m_extra, total_emp))

    # Guardar cabecera del periodo procesado
    cur.execute(
        """
        INSERT INTO periodos_nomina (periodo, total_salarios, total_horas_extra, total_neto, num_empleados, estado, notas)
        VALUES (?, ?, ?, ?, ?, 'Procesada', ?)
        """,
        (periodo, total_salarios, total_horas_extra, total_neto, len(empleados_activos), notas),
    )
    periodo_id = cur.lastrowid

    # Guardar renglones detallados de cada empleado
    for d in desglose_insertar:
        cur.execute(
            """
            INSERT INTO detalle_nomina_empleados (periodo_id, empleado_id, salario_base, horas_extra, monto_horas_extra, total_pagar)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (periodo_id, d[0], d[1], d[2], d[3], d[4]),
        )

    # Marcar solicitudes de horas extra aprobadas como 'Pagada'
    cur.execute("UPDATE solicitudes_horas_extra SET estado = 'Pagada' WHERE estado = 'Aprobada'")

    conn.commit()
    conn.close()

    return jsonify({
        "ok": True,
        "periodo_id": periodo_id,
        "mensaje": f"Nómina de '{periodo}' procesada con éxito por un monto de ${total_neto:,.2f} MXN.",
        "total_neto": total_neto,
        "num_empleados": len(empleados_activos),
    })


@app.route("/api/nomina/periodos/<int:id>", methods=["GET"])
@login_required
@role_required("Propietario", "Administración/RH", "admin")
def api_detalle_periodo_nomina(id):
    conn = get_db()
    periodo = conn.execute("SELECT * FROM periodos_nomina WHERE id = ?", (id,)).fetchone()
    if not periodo:
        conn.close()
        return jsonify({"error": "Periodo no encontrado"}), 404

    detalles = conn.execute(
        """
        SELECT dne.*, e.nombre, e.puesto, e.area
        FROM detalle_nomina_empleados dne
        JOIN empleados e ON e.id = dne.empleado_id
        WHERE dne.periodo_id = ?
        ORDER BY e.area, e.nombre
        """,
        (id,),
    ).fetchall()
    conn.close()

    return jsonify({
        "periodo": {
            "id": periodo["id"],
            "periodo": periodo["periodo"],
            "fecha": periodo["fecha_procesado"],
            "total_salarios": float(periodo["total_salarios"]),
            "total_horas_extra": float(periodo["total_horas_extra"]),
            "total_neto": float(periodo["total_neto"]),
            "num_empleados": periodo["num_empleados"],
            "estado": periodo["estado"],
            "notas": periodo["notas"],
        },
        "detalles": [
            {
                "id": d["id"],
                "empleado_id": d["empleado_id"],
                "nombre": d["nombre"],
                "puesto": d["puesto"],
                "area": d["area"],
                "salario_base": float(d["salario_base"]),
                "horas_extra": float(d["horas_extra"]),
                "monto_horas_extra": float(d["monto_horas_extra"]),
                "total_pagar": float(d["total_pagar"]),
            }
            for d in detalles
        ],
    })


@app.route("/api/nomina/solicitudes/<int:id>/aprobar", methods=["POST"])
@login_required
@role_required("Propietario", "Administración/RH", "admin")
def api_aprobar_horas_extra(id):
    conn = get_db()
    cur = conn.cursor()
    cur.execute("UPDATE solicitudes_horas_extra SET estado = 'Aprobada' WHERE id = ?", (id,))
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "mensaje": "Solicitud aprobada correctamente"})


@app.route("/api/nomina/solicitudes/<int:id>/rechazar", methods=["POST"])
@login_required
@role_required("Propietario", "Administración/RH", "admin")
def api_rechazar_horas_extra(id):
    conn = get_db()
    cur = conn.cursor()
    cur.execute("UPDATE solicitudes_horas_extra SET estado = 'Rechazada' WHERE id = ?", (id,))
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "mensaje": "Solicitud rechazada"})


@app.route("/api/nomina/solicitudes", methods=["POST"])
@login_required
@role_required("Propietario", "Administración/RH", "Encargado de sucursal", "admin")
def api_crear_solicitud_horas_extra():
    data = request.get_json()
    if not data or "empleado_id" not in data or "horas" not in data:
        return jsonify({"error": "Empleado y horas son obligatorios"}), 400

    try:
        empleado_id = int(data["empleado_id"])
        horas = float(data["horas"])
        if horas <= 0:
            return jsonify({"error": "Las horas deben ser mayores a 0"}), 400
    except (ValueError, TypeError):
        return jsonify({"error": "Formato no válido"}), 400

    motivo = data.get("motivo", "Turno extendido").strip()

    conn = get_db()
    cur = conn.cursor()
    emp = cur.execute("SELECT id, tarifa_hora_extra FROM empleados WHERE id = ?", (empleado_id,)).fetchone()
    if not emp:
        conn.close()
        return jsonify({"error": "Empleado no encontrado"}), 404

    tarifa = float(emp["tarifa_hora_extra"] or 120.0)
    monto = round(horas * tarifa, 2)

    cur.execute(
        "INSERT INTO solicitudes_horas_extra (empleado_id, horas, monto, motivo, estado) VALUES (?, ?, ?, ?, 'Pendiente')",
        (empleado_id, horas, monto, motivo),
    )
    sol_id = cur.lastrowid
    conn.commit()
    conn.close()

    return jsonify({"ok": True, "solicitud_id": sol_id, "monto": monto})


with app.app_context():
    init_db()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)